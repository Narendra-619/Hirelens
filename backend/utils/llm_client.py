from __future__ import annotations

import hashlib
import json
import logging
import random
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Generic, List, Optional, Type, TypeVar, Union

# pyrefly: ignore[missing-import]
from google import genai
# pyrefly: ignore[missing-import]
from google.genai import types
# pyrefly: ignore[missing-import]
from pydantic import BaseModel, ValidationError

from backend.core.config import PROJECT_ROOT, get_settings
from backend.core.logging import append_audit_log

logger = logging.getLogger(__name__)

LLM_LOG_PATH = PROJECT_ROOT / "backend" / "logs" / "llm_calls.jsonl"

T = TypeVar("T", bound=BaseModel)

# Gemini returns 503/429 in short spikes. A single attempt per model is often
# not enough, so every call gets up to 3 passes over the model chain.
MAX_RETRY_PASSES = 3
RETRY_BACKOFF_BASE_SECONDS = 2.0
RETRY_BACKOFF_CAP_SECONDS = 8.0

# Substrings that identify a *temporary* Gemini/transport failure worth
# retrying (as opposed to a permanent 400/401/404 that another attempt cannot
# fix). SSL handshake failures show up under load and are retryable too.
_TRANSIENT_ERROR_MARKERS = (
    "503",
    "429",
    "500",
    "502",
    "504",
    "UNAVAILABLE",
    "RESOURCE_EXHAUSTED",
    "INTERNAL",
    "DEADLINE_EXCEEDED",
    "overloaded",
    "timed out",
    "timeout",
    "handshake operation timed out",
    "connection reset",
    "connection aborted",
    "connection error",
    "RemoteDisconnected",
    "Server disconnected",
    "Temporary failure in name resolution",
)

# One client per API key: creating a fresh client for every call forced a new
# TLS handshake and was itself a source of "handshake operation timed out"
# errors when Call 1 and Call 2 ran in parallel.
_CLIENT_CACHE: dict[str, genai.Client] = {}
_CLIENT_CACHE_LOCK = threading.Lock()


def _is_transient_error(exc: Exception) -> bool:
    """True when the failure is a temporary Gemini/transport problem."""
    text = str(exc).lower()
    return any(marker.lower() in text for marker in _TRANSIENT_ERROR_MARKERS)


def _get_shared_client(api_key: str) -> genai.Client:
    """Returns a process-wide cached Gemini client so connections are reused."""
    with _CLIENT_CACHE_LOCK:
        client = _CLIENT_CACHE.get(api_key)
        if client is None:
            client = genai.Client(api_key=api_key)
            _CLIENT_CACHE[api_key] = client
        return client


# --------------------------------------------------------------------------
# Exceptions
# --------------------------------------------------------------------------

class LLMError(Exception):
    """Base exception for LLM operations."""
    pass


class LLMValidationError(LLMError):
    """Raised when the LLM response fails validation against the expected Pydantic schema."""
    def __init__(
        self,
        message: str,
        *,
        model: str,
        raw_output: str,
        validation_error: Optional[Exception] = None,
    ):
        super().__init__(message)
        self.model = model
        self.raw_output = raw_output
        self.validation_error = validation_error


class LLMExecutionError(LLMError):
    """Raised when the LLM API call fails due to transport or service errors across all models."""
    pass


# --------------------------------------------------------------------------
# Result Object
# --------------------------------------------------------------------------

@dataclass
class LLMResult(Generic[T]):
    parsed: T
    model_used: str
    prompt_version: str
    raw_text: str
    latency_ms: float
    attempt_count: int

    def to_dict(self) -> dict[str, Any]:
        """Returns the parsed output as a standard Python dictionary."""
        if hasattr(self.parsed, "model_dump"):
            return self.parsed.model_dump()
        return dict(self.parsed)


# --------------------------------------------------------------------------
# Helper Functions
# --------------------------------------------------------------------------

def _compute_input_hash(prompt: str, audio: Optional[Union[tuple, dict]] = None) -> str:
    """Computes SHA-256 hash of the input prompt and optional audio to prevent logging raw PII."""
    hasher = hashlib.sha256(prompt.encode("utf-8"))
    if audio:
        if isinstance(audio, tuple) and len(audio) >= 1 and isinstance(audio[0], (bytes, bytearray)):
            hasher.update(audio[0])
        elif isinstance(audio, dict):
            raw_bytes = audio.get("data") or audio.get("bytes")
            if isinstance(raw_bytes, (bytes, bytearray)):
                hasher.update(raw_bytes)
    return hasher.hexdigest()


def _redact_audit_error(error: Optional[str]) -> str:
    text = str(error or "").strip()
    if not text:
        return ""
    # Scrub common PII/secret shapes before storing a short diagnostic prefix.
    text = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[email]", text)
    text = re.sub(r"\b\d{3}-\d{2}-\d{4}\b", "[id]", text)
    text = re.sub(r"\b\d{7,}\b", "[number]", text)
    return text[:200]


def _log_llm_call(
    *,
    purpose: str,
    model_used: str,
    prompt_version: str,
    latency_ms: float,
    success: bool,
    raw_output: str,
    input_hash: str,
    attempt_count: int,
    error: Optional[str] = None,
) -> None:
    """Persists metadata-only audit record of the LLM call to backend/logs/llm_calls.jsonl."""
    try:
        LLM_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        raw_text = str(raw_output or "")
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "purpose": purpose,
            "model_used": model_used,
            "prompt_version": prompt_version,
            "latency": latency_ms,
            "latency_ms": latency_ms,
            "success": success,
            "raw_output_length": len(raw_text),
            "raw_output_sha256": hashlib.sha256(raw_text.encode("utf-8")).hexdigest() if raw_text else "",
            "input_hash": input_hash,
            "attempt_count": attempt_count,
        }
        if error:
            record["error"] = _redact_audit_error(error)

        append_audit_log(LLM_LOG_PATH, json.dumps(record) + "\n")
    except Exception as exc:
        logger.warning("Failed to write to LLM audit log: %s", exc)


def _clean_json_markdown(text: str) -> str:
    """Strips markdown code blocks (e.g. ```json ... ```) if present in model response."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].strip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    return cleaned


# --------------------------------------------------------------------------
# Main Shared Wrapper: call_llm
# --------------------------------------------------------------------------

def call_llm(
    prompt: str,
    *,
    response_model: Type[T],
    models: List[str],
    temperature: float = 0.0,
    audio: Optional[Union[tuple[bytes, str], dict[str, Any]]] = None,
    timeout: Optional[float] = None,
    per_attempt_timeout: Optional[float] = None,
    purpose: str,
    prompt_version: str = "unknown",
    api_key: Optional[str] = None,
    client: Optional[genai.Client] = None,
    max_retry_passes: int = MAX_RETRY_PASSES,
) -> LLMResult[T]:
    """
    Central wrapper for all Gemini LLM invocations across HireLens.

    - Uses structured outputs with response_mime_type="application/json" and response_schema.
    - Validates response with the given Pydantic response_model.
    - Retries transient failures (503/429/timeouts/SSL handshake) with one
      extra pass over the whole model chain before giving up.
    - On validation failure, moves to the next model in the list, then raises
      a typed LLMValidationError.
    - Reuses a process-wide client so TLS connections are not rebuilt per call.
    - Defaults temperature to 0.0 for deterministic extraction.
    - Records persistent audit logs to backend/logs/llm_calls.jsonl with SHA-256 input hash.
    - Never silently falls back without recording model_used.
    """
    settings = get_settings()
    resolved_api_key = api_key or settings.gemini_api_key
    if not resolved_api_key and client is None:
        raise LLMError(f"No Gemini API key available for LLM purpose '{purpose}'")

    if not models:
        raise LLMError(f"No models specified for LLM purpose '{purpose}'")

    input_hash = _compute_input_hash(prompt, audio)
    genai_client = client or _get_shared_client(resolved_api_key or "")

    # Build multimodal contents if audio is provided
    if audio:
        if isinstance(audio, tuple):
            audio_bytes, mime_type = audio[0], audio[1] if len(audio) > 1 else "audio/webm"
        elif isinstance(audio, dict):
            audio_bytes = audio.get("data") or audio.get("bytes") or b""
            mime_type = audio.get("mime_type") or "audio/webm"
        else:
            raise ValueError("Unsupported audio format passed to call_llm")

        audio_part = types.Part.from_bytes(data=audio_bytes, mime_type=mime_type or "audio/webm")
        contents: Any = [prompt, audio_part]
    else:
        contents = prompt

    config_kwargs: dict[str, Any] = {
        "response_mime_type": "application/json",
        "response_schema": response_model,
        "temperature": temperature,
    }
    total_timeout_sec: Optional[float] = None
    deadline: Optional[float] = None
    if timeout is not None:
        # Values < 1000 are seconds; larger values are legacy millisecond args.
        total_timeout_sec = max(
            0.25, float(timeout) if float(timeout) < 1000 else float(timeout) / 1000.0
        )
        deadline = time.monotonic() + total_timeout_sec

    attempt_count = 0
    last_validation_error: Optional[Exception] = None
    last_raw_text = ""
    last_model_used = ""
    execution_failures = 0

    model_chain = [m for m in models if m]

    for pass_index in range(max(1, max_retry_passes)):
        if deadline is not None and (deadline - time.monotonic()) <= 0.05:
            break
        if pass_index > 0:
            if not execution_failures:
                # Every failure was a schema/JSON problem; another pass over the
                # same models would repeat the same output.
                break
            delay = min(
                RETRY_BACKOFF_BASE_SECONDS * (2 ** (pass_index - 1)),
                RETRY_BACKOFF_CAP_SECONDS,
            )
            delay *= 0.75 + (random.random() * 0.5)
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0.1:
                    break
                delay = min(delay, max(0.0, remaining - 0.05))
            logger.info(
                "Retrying purpose '%s' after %.1fs (pass %d/%d across %d models)",
                purpose, delay, pass_index + 1, max_retry_passes, len(model_chain),
            )
            if delay > 0:
                time.sleep(delay)
            execution_failures = 0

        for model in model_chain:
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0.05:
                    break
                attempt_budget = remaining
                if per_attempt_timeout is not None and per_attempt_timeout > 0:
                    attempt_budget = min(attempt_budget, float(per_attempt_timeout))
                # Gemini rejects manually set deadlines under 10s with HTTP 400.
                # For real (>= 10s) budgets, stop cleanly instead of firing a
                # guaranteed 400; keep short synthetic test budgets (< 10s) working.
                if (
                    total_timeout_sec is not None
                    and total_timeout_sec >= 10.0
                    and attempt_budget < 10.0
                ):
                    logger.info(
                        "Stopping purpose '%s' retries: %.1fs remaining is below Gemini's 10s minimum deadline",
                        purpose,
                        attempt_budget,
                    )
                    break
                attempt_config_kwargs = dict(config_kwargs)
                attempt_config_kwargs["http_options"] = types.HttpOptions(
                    timeout=max(250, int(attempt_budget * 1000))
                )
                config = types.GenerateContentConfig(**attempt_config_kwargs)
            elif per_attempt_timeout is not None and per_attempt_timeout > 0:
                attempt_config_kwargs = dict(config_kwargs)
                attempt_config_kwargs["http_options"] = types.HttpOptions(
                    timeout=max(250, int(float(per_attempt_timeout) * 1000))
                )
                config = types.GenerateContentConfig(**attempt_config_kwargs)
            else:
                config = types.GenerateContentConfig(**config_kwargs)

            attempt_count += 1
            last_model_used = model
            start_time = time.perf_counter()

            try:
                logger.info("Calling Gemini (%s) for purpose '%s' [Attempt #%d]", model, purpose, attempt_count)
                response = genai_client.models.generate_content(
                    model=model,
                    contents=contents,
                    config=config,
                )
                raw_text = response.text or ""
                last_raw_text = raw_text
            except Exception as api_exc:
                execution_failures += 1
                latency_ms = round((time.perf_counter() - start_time) * 1000, 2)
                logger.warning(
                    "Gemini model '%s' call failed for purpose '%s' after %.1fms: %s",
                    model, purpose, latency_ms, api_exc
                )
                _log_llm_call(
                    purpose=purpose,
                    model_used=model,
                    prompt_version=prompt_version,
                    latency_ms=latency_ms,
                    success=False,
                    raw_output="",
                    input_hash=input_hash,
                    attempt_count=attempt_count,
                    error=(
                        f"API error ({'transient' if _is_transient_error(api_exc) else 'permanent'}): "
                        f"{api_exc}"
                    ),
                )
                if _is_transient_error(api_exc):
                    # Pause briefly (1.5-2.5s) on 503/429/timeout so Google's temporary demand spike clears,
                    # clamped strictly to any overall wall-clock deadline.
                    transient_sleep = 1.5 + (random.random() * 1.0)
                    if deadline is not None:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0.08:
                            break
                        transient_sleep = min(transient_sleep, max(0.0, remaining - 0.05))
                    if transient_sleep > 0:
                        time.sleep(transient_sleep)
                continue

            latency_ms = round((time.perf_counter() - start_time) * 1000, 2)

            # Validate with Pydantic model
            cleaned_text = _clean_json_markdown(raw_text)
            try:
                parsed = response_model.model_validate_json(cleaned_text)
                # Log successful execution
                _log_llm_call(
                    purpose=purpose,
                    model_used=model,
                    prompt_version=prompt_version,
                    latency_ms=latency_ms,
                    success=True,
                    raw_output=raw_text,
                    input_hash=input_hash,
                    attempt_count=attempt_count,
                )
                return LLMResult(
                    parsed=parsed,
                    model_used=model,
                    prompt_version=prompt_version,
                    raw_text=raw_text,
                    latency_ms=latency_ms,
                    attempt_count=attempt_count,
                )
            except (ValidationError, json.JSONDecodeError, ValueError) as val_exc:
                last_validation_error = val_exc
                logger.warning(
                    "Gemini model '%s' output failed validation for purpose '%s' on attempt #%d: %s",
                    model, purpose, attempt_count, val_exc
                )
                _log_llm_call(
                    purpose=purpose,
                    model_used=model,
                    prompt_version=prompt_version,
                    latency_ms=latency_ms,
                    success=False,
                    raw_output=raw_text,
                    input_hash=input_hash,
                    attempt_count=attempt_count,
                    error=f"Validation error: {val_exc}",
                )
                # A malformed answer will not improve on the same model; try
                # the next model in the chain instead of aborting the loop.
                continue

    # If execution reached here, either validation failed or all model invocations failed
    if last_validation_error is not None:
        raise LLMValidationError(
            f"LLM output failed Pydantic validation for purpose '{purpose}' across attempts: {last_validation_error}",
            model=last_model_used,
            raw_output=last_raw_text,
            validation_error=last_validation_error,
        )

    raise LLMExecutionError(
        f"All models {models} failed execution for purpose '{purpose}'."
    )

