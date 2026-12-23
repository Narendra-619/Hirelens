"""Dedicated speech-to-text provider for Round 3.

The HR interview pipeline used a general-purpose Gemini model for
transcription. On silent or noisy recordings that model sometimes returned a
fluent, plausible answer instead of an empty transcript, which was then scored
as if the candidate had said it. Transcription is therefore a separate,
provider-backed stage: Deepgram Nova-3 returns word-level confidence and an
empty result when the clip contains no speech.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import httpx

from backend.core.config import get_settings

logger = logging.getLogger(__name__)

DEEPGRAM_LISTEN_URL = "https://api.deepgram.com/v1/listen"

# Deepgram returns these for transient provider problems. Everything else
# (bad key, unsupported audio) is permanent and should not be retried.
_RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


class STTError(RuntimeError):
    """The speech-to-text provider could not produce a usable result."""


class STTRetryableError(STTError):
    """A temporary provider failure worth retrying."""


@dataclass
class STTResult:
    provider: str
    model: str
    transcript: str
    audible: bool
    language: str
    audio_quality: str
    confidence: float
    duration_sec: float
    word_count: int
    wpm: float
    unclear_ratio: float
    request_id: Optional[str] = None
    notes: str = ""
    words: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "transcript": self.transcript,
            "audible": self.audible,
            "language": self.language,
            "audio_quality": self.audio_quality,
            "confidence": round(self.confidence, 4),
            "duration_sec": round(self.duration_sec, 2),
            "word_count": self.word_count,
            "wpm": self.wpm,
            "unclear_ratio": round(self.unclear_ratio, 4),
            "request_id": self.request_id,
            "notes": self.notes,
        }


def _post_to_deepgram(
    audio_bytes: bytes,
    params: Dict[str, Any],
    headers: Dict[str, str],
    timeout: float,
) -> httpx.Response:
    """Small seam so tests can fake the provider without network access."""
    with httpx.Client(timeout=httpx.Timeout(timeout, connect=10.0)) as client:
        return client.post(
            DEEPGRAM_LISTEN_URL,
            params=params,
            headers=headers,
            content=audio_bytes,
        )


def _parse_response(payload: Dict[str, Any], model: str, language: str) -> STTResult:
    results = payload.get("results") or {}
    channels = results.get("channels") or []
    alternative = {}
    if channels:
        alternatives = channels[0].get("alternatives") or []
        if alternatives:
            alternative = alternatives[0] or {}

    transcript = str(alternative.get("transcript") or "").strip()
    words = alternative.get("words") or []
    if not isinstance(words, list):
        words = []
    confidence = float(alternative.get("confidence") or 0.0)

    metadata = payload.get("metadata") or {}
    duration_sec = float(metadata.get("duration") or 0.0)
    request_id = metadata.get("request_id")

    detected_lang = str(channels[0].get("detected_language") or "").strip() if channels else ""
    effective_language = detected_lang or language or "unknown"

    word_count = len([word for word in transcript.split() if word]) if transcript else 0
    low_confidence_threshold = float(get_settings().stt_low_word_confidence or 0.55)
    low_confidence_words = [
        word
        for word in words
        if float(word.get("confidence") or 0.0) < low_confidence_threshold
    ]
    unclear_ratio = (
        len(low_confidence_words) / len(words)
        if words
        else (1.0 if not transcript else 0.0)
    )
    # Prefer the spoken utterance span (first word start -> last word end) so
    # leading/trailing silence does not unfairly deflate speaking pace (R3-12).
    spoken_span_sec = 0.0
    if words:
        try:
            starts = [float(w["start"]) for w in words if w.get("start") is not None]
            ends = [float(w["end"]) for w in words if w.get("end") is not None]
            if starts and ends and max(ends) > min(starts):
                spoken_span_sec = max(ends) - min(starts)
        except (TypeError, ValueError):
            spoken_span_sec = 0.0
    pace_duration_sec = spoken_span_sec if spoken_span_sec > 0 else duration_sec
    wpm = round(word_count / (pace_duration_sec / 60.0), 1) if pace_duration_sec > 0 else 0.0
    audible = bool(transcript) and word_count > 0

    if not audible:
        audio_quality = "silent"
        notes = "No speech detected in the recording."
    elif confidence >= 0.85 and unclear_ratio <= 0.10:
        audio_quality = "good"
        notes = f"{len(low_confidence_words)} low-confidence word(s) of {len(words)}."
    elif confidence >= 0.60 and unclear_ratio <= 0.30:
        audio_quality = "low"
        notes = f"{len(low_confidence_words)} low-confidence word(s) of {len(words)}."
    else:
        audio_quality = "poor"
        notes = f"{len(low_confidence_words)} low-confidence word(s) of {len(words)}."

    return STTResult(
        provider="deepgram",
        model=model,
        transcript=transcript,
        audible=audible,
        language=effective_language,
        audio_quality=audio_quality,
        confidence=confidence,
        duration_sec=duration_sec,
        word_count=word_count,
        wpm=wpm,
        unclear_ratio=unclear_ratio,
        request_id=request_id,
        notes=notes,
        words=words,
    )


def transcribe_audio(
    audio_bytes: bytes,
    mime_type: str = "audio/webm",
    *,
    timeout: Optional[float] = None,
    max_attempts: Optional[int] = None,
) -> STTResult:
    """Transcribe one recorded answer with Deepgram Nova-3.

    Raises ``STTError`` when the provider is unavailable or returns an invalid
    response. A successful call with no words is *not* an error: it is the
    authoritative signal that the recording contains no speech.
    """
    settings = get_settings()
    api_key = (settings.deepgram_api_key or "").strip()
    model = (settings.stt_model or "nova-3").strip() or "nova-3"
    language = (settings.stt_language or "en").strip() or "en"

    if not api_key:
        raise STTError("DEEPGRAM_API_KEY is not configured on the server.")

    if not audio_bytes or len(audio_bytes) < 500:
        return STTResult(
            provider="deepgram",
            model=model,
            transcript="",
            audible=False,
            language=language,
            audio_quality="silent",
            confidence=0.0,
            duration_sec=0.0,
            word_count=0,
            wpm=0.0,
            unclear_ratio=1.0,
            notes="Audio clip was empty or too short.",
        )

    params = {
        "model": model,
        "punctuate": "true",
        "utterances": "true",
        "smart_format": "false",
    }
    if bool(getattr(settings, "stt_detect_language", False)):
        params["detect_language"] = "true"
    else:
        params["language"] = language
    if bool(getattr(settings, "stt_filler_words", False)):
        params["filler_words"] = "true"
    headers = {
        "Authorization": f"Token {api_key}",
        "Content-Type": mime_type or "audio/webm",
    }
    timeout_seconds = float(timeout or settings.stt_timeout_seconds or 60.0)
    attempts = max(1, int(max_attempts or settings.stt_max_attempts or 3))
    last_error: Optional[Exception] = None

    for attempt in range(1, attempts + 1):
        try:
            response = _post_to_deepgram(audio_bytes, params, headers, timeout_seconds)
            if response.status_code in _RETRYABLE_STATUS_CODES:
                raise STTRetryableError(
                    f"Deepgram temporary HTTP {response.status_code}"
                )
            if response.status_code != 200:
                raise STTError(
                    f"Deepgram HTTP {response.status_code}: {response.text[:300]}"
                )
            payload = response.json()
            if not isinstance(payload, dict):
                raise STTError("Deepgram returned a non-object JSON response.")
            return _parse_response(payload, model=model, language=language)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_error = exc
            if attempt >= attempts:
                break
        except STTRetryableError as exc:
            last_error = exc
            if attempt >= attempts:
                break
        except (ValueError, TypeError) as exc:
            raise STTError(f"Deepgram returned an invalid response: {exc}") from exc

        delay = min(8.0, 1.5 * (2 ** (attempt - 1)))
        logger.warning(
            "Deepgram attempt %d/%d failed (%s); retrying in %.1fs",
            attempt,
            attempts,
            last_error,
            delay,
        )
        time.sleep(delay)

    raise STTError(
        f"Deepgram transcription failed after {attempts} attempt(s): {last_error}"
    )
