"""Public code-execution API.

The API process must never execute candidate or model-generated reference code
directly. Every call is delegated to an isolated Docker container. When the
sandbox is not configured or unavailable, execution fails closed with
``CodeExecutionDisabled`` so callers can return a clear 503 instead of scoring
a candidate zero.

The actual executor lives in ``code_executor.py`` and is only imported by the
sandbox image entrypoint. It runs inside the container, where its child
processes are confined by the container's limits.
"""

from __future__ import annotations

import json
import logging
import os
import shlex
import shutil
import subprocess
import threading
import time
import uuid

from backend.core.config import get_settings
from backend.services.code_executor import (  # noqa: F401 - re-exported for callers/tests
    GCC_PATH,
    GPP_PATH,
    JAVA_PATH,
    JAVAC_PATH,
    NODE_PATH,
    PYTHON_PATH,
    SUPPORTED_LANGUAGES,
    TIMEOUT_SECONDS,
    _failed_results,
    _finalize_results,
    _signature_parts,
)

logger = logging.getLogger(__name__)


class CodeExecutionDisabled(RuntimeError):
    """Raised when no safe, configured runner is available."""


class _SandboxExecutionError(RuntimeError):
    """The sandbox was available but the submission could not be executed."""


_STATUS_LOCK = threading.Lock()
_STATUS_CACHE: dict[str, object] = {"key": None, "at": 0.0, "value": None}
_STATUS_TTL_SECONDS = 10.0
# A transient "unavailable" must not block every request for ten seconds.
_STATUS_FAILURE_TTL_SECONDS = 2.0


def _command_prefix(settings) -> list[str]:
    raw = str(getattr(settings, "sandbox_docker_command", "") or "").strip()
    if not raw:
        raise CodeExecutionDisabled(
            "Code execution is disabled because SANDBOX_DOCKER_COMMAND is empty."
        )
    return shlex.split(raw)


def _status_reason(settings, detail: str) -> dict:
    return {
        "available": False,
        "mode": str(getattr(settings, "code_execution_mode", "disabled") or "disabled"),
        "image": str(getattr(settings, "sandbox_image", "") or ""),
        "reason": detail,
    }


def code_execution_status(*, force: bool = False) -> dict:
    """Returns whether the isolated runner is ready.

    The check is cached briefly so status polling never starts a container. It
    only asks Docker for the image metadata.
    """
    settings = get_settings()
    if not settings.code_execution_enabled:
        return _status_reason(
            settings,
            "Code execution is disabled. Configure an isolated sandbox runner "
            "before serving coding questions.",
        )

    key = (
        str(getattr(settings, "code_execution_mode", "")),
        str(getattr(settings, "sandbox_docker_command", "")),
        str(getattr(settings, "sandbox_image", "")),
    )
    now = time.monotonic()
    with _STATUS_LOCK:
        cached = _STATUS_CACHE.get("value")
        cached_ttl = (
            _STATUS_TTL_SECONDS
            if isinstance(cached, dict) and cached.get("available")
            else _STATUS_FAILURE_TTL_SECONDS
        )
        if (
            not force
            and isinstance(cached, dict)
            and _STATUS_CACHE.get("key") == key
            and now - float(_STATUS_CACHE.get("at") or 0.0) < cached_ttl
        ):
            return dict(cached)

    try:
        prefix = _command_prefix(settings)
    except CodeExecutionDisabled as exc:
        result = _status_reason(settings, str(exc))
    else:
        executable = prefix[0]
        if not shutil.which(executable) and not os.path.isabs(executable):
            result = _status_reason(
                settings,
                f"Sandbox command '{executable}' was not found on PATH.",
            )
        else:
            image = str(getattr(settings, "sandbox_image", "") or "").strip()
            if not image:
                result = _status_reason(settings, "SANDBOX_IMAGE is empty.")
            else:
                try:
                    proc = subprocess.run(
                        [*prefix, "image", "inspect", image],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=20,
                    )
                except Exception as exc:  # noqa: BLE001 - surfaced to the caller
                    result = _status_reason(
                        settings, f"Could not reach the sandbox runtime: {exc}"
                    )
                else:
                    if proc.returncode == 0:
                        result = {
                            "available": True,
                            "mode": str(
                                getattr(settings, "code_execution_mode", "sandbox")
                            ),
                            "image": image,
                            "reason": "",
                        }
                    else:
                        detail = (proc.stderr or proc.stdout or "").strip()
                        detail = detail.splitlines()[-1][:300] if detail else ""
                        result = _status_reason(
                            settings,
                            f"Sandbox image '{image}' is not available"
                            + (f": {detail}" if detail else "."),
                        )

    with _STATUS_LOCK:
        _STATUS_CACHE["key"] = key
        _STATUS_CACHE["at"] = time.monotonic()
        _STATUS_CACHE["value"] = dict(result)
    return result


def ensure_code_execution_available() -> None:
    """Raises ``CodeExecutionDisabled`` with a user-safe reason."""
    status = code_execution_status()
    if not status.get("available"):
        raise CodeExecutionDisabled(str(status.get("reason") or "Sandbox unavailable."))


def _container_name() -> str:
    return f"hirelens-runner-{uuid.uuid4().hex[:12]}"


def _remove_container(prefix: list[str], name: str) -> None:
    try:
        subprocess.run(
            [*prefix, "rm", "-f", name],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
        )
    except Exception:  # noqa: BLE001 - best-effort cleanup
        pass


def _read_limited(stream, limit: int, state: dict) -> None:
    """Drains a pipe while retaining at most ``limit`` bytes."""
    chunks: list[bytes] = []
    total = 0
    try:
        while True:
            chunk = stream.read(4096)
            if not chunk:
                break
            if total < limit:
                chunks.append(chunk[: limit - total])
            total += len(chunk)
            if total > limit:
                state["overflow"] = True
    finally:
        state["data"] = b"".join(chunks)
        try:
            stream.close()
        except Exception:  # noqa: BLE001
            pass


def _run_container(payload: dict, settings) -> dict:
    """Runs one payload in a locked-down container and parses its JSON reply."""
    prefix = _command_prefix(settings)
    name = _container_name()
    timeout = max(
        5.0,
        float(getattr(settings, "sandbox_container_timeout_seconds", 30.0) or 30.0),
    )
    output_limit = max(1024, int(getattr(settings, "sandbox_output_kb", 64) or 64) * 1024)
    memory_mb = max(64, int(getattr(settings, "sandbox_memory_mb", 768) or 768))
    cpus = max(0.1, float(getattr(settings, "sandbox_cpus", 1.0) or 1.0))
    pids = max(16, int(getattr(settings, "sandbox_pids_limit", 128) or 128))
    image = str(getattr(settings, "sandbox_image", "") or "").strip()

    cmd = [
        *prefix,
        "run",
        "--rm",
        "--init",
        "-i",
        "--name",
        name,
        "--network",
        "none",
        "--read-only",
        "--tmpfs",
        # C, C++ and Java compile to a temporary executable, so /tmp must allow
        # exec. The root filesystem stays read-only and noexec.
        "/tmp:rw,nosuid,nodev,exec,size=64m",
        "--user",
        "65534:65534",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--pids-limit",
        str(pids),
        "--memory",
        f"{memory_mb}m",
        "--memory-swap",
        f"{memory_mb}m",
        "--cpus",
        str(cpus),
        "--ulimit",
        "nofile=64:64",
        "--ulimit",
        "fsize=1048576:1048576",
        "-e",
        "HOME=/tmp",
        "-e",
        "TMPDIR=/tmp",
        "-e",
        "PYTHONDONTWRITEBYTECODE=1",
        "-e",
        "PYTHONUNBUFFERED=1",
        image,
    ]

    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
    except OSError as exc:
        raise CodeExecutionDisabled(
            f"Could not start the sandbox runtime: {exc}"
        ) from exc
    stdout_state: dict = {"data": b"", "overflow": False}
    stderr_state: dict = {"data": b"", "overflow": False}
    stdout_thread = threading.Thread(
        target=_read_limited, args=(proc.stdout, output_limit, stdout_state), daemon=True
    )
    stderr_thread = threading.Thread(
        target=_read_limited, args=(proc.stderr, output_limit, stderr_state), daemon=True
    )
    stdout_thread.start()
    stderr_thread.start()

    timed_out = False
    try:
        try:
            proc.stdin.write(
                json.dumps(payload, ensure_ascii=False).encode("utf-8")
            )
            proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _remove_container(prefix, name)
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
            proc.wait(timeout=5)
    finally:
        stdout_thread.join(timeout=5)
        stderr_thread.join(timeout=5)
        if proc.poll() is None:
            _remove_container(prefix, name)
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
        _remove_container(prefix, name)

    stdout = stdout_state["data"].decode("utf-8", errors="replace")
    stderr = stderr_state["data"].decode("utf-8", errors="replace")

    if timed_out:
        raise CodeExecutionDisabled(
            f"Sandbox execution timed out after {int(timeout)}s."
        )
    if stdout_state["overflow"] or stderr_state["overflow"]:
        raise _SandboxExecutionError(
            f"Sandbox output exceeded the {output_limit // 1024} KB limit."
        )
    if proc.returncode != 0:
        detail = (stderr or stdout).strip().splitlines()
        reason = detail[-1][:300] if detail else "container exited with an error"
        combined = f"{stderr}\n{stdout}".lower()
        # Docker-level failures (daemon down, missing image, unwritable runtime)
        # mean no code ran. They must fail closed, not score the candidate zero.
        infra_markers = (
            "cannot connect to the docker daemon",
            "error during connect",
            "is the docker daemon running",
            "no such image",
            "pull access denied",
            "permission denied while trying to connect",
            "docker: command not found",
            "system cannot find the file",
            "wslregisterdistribution failed",
        )
        if proc.returncode in (125, 126, 127) or any(
            marker in combined for marker in infra_markers
        ):
            raise CodeExecutionDisabled(
                f"Sandbox runtime is unavailable (exit {proc.returncode}): {reason}"
            )
        raise _SandboxExecutionError(
            f"Sandbox execution failed (exit {proc.returncode}): {reason}"
        )

    lines = [line for line in stdout.splitlines() if line.strip()]
    if not lines:
        raise _SandboxExecutionError("Sandbox produced no result.")
    try:
        parsed = json.loads(lines[-1])
    except json.JSONDecodeError as exc:
        raise _SandboxExecutionError(
            f"Sandbox returned invalid JSON: {str(exc)[:200]}"
        ) from exc
    if not isinstance(parsed, dict):
        raise _SandboxExecutionError("Sandbox returned an invalid result object.")
    return parsed


def _sandbox_failure_result(
    language: str, test_cases: list[dict], signature: dict | None, error: str
) -> dict:
    _, _, _, order_matters = _signature_parts(signature)
    results = _finalize_results(
        _failed_results(test_cases, error), test_cases, order_matters
    )
    passed = sum(1 for item in results if item.get("passed"))
    return {
        "language": language,
        "passed_count": passed,
        "tests_passed": passed,
        "total_count": len(test_cases),
        "total_tests": len(test_cases),
        "all_passed": passed == len(test_cases) and len(test_cases) > 0,
        "results": results,
    }


def execute_code_submission(
    language: str,
    code: str,
    test_cases: list[dict],
    signature: dict | None = None,
) -> dict:
    """Executes candidate code inside the isolated sandbox only."""
    settings = get_settings()
    lang = (language or "javascript").lower().strip()
    if lang not in SUPPORTED_LANGUAGES:
        return _sandbox_failure_result(
            lang, test_cases, signature, f"{lang or 'unknown'} execution is not available."
        )

    ensure_code_execution_available()
    timeout = max(
        0.5, float(getattr(settings, "code_execution_timeout_seconds", 10.0) or 10.0)
    )
    payload = {
        "mode": "submission",
        "language": lang,
        "code": code,
        "test_cases": test_cases,
        "signature": signature,
        "timeout": timeout,
    }
    try:
        result = _run_container(payload, settings)
    except _SandboxExecutionError as exc:
        logger.warning("Sandbox submission failed for language %s: %s", lang, exc)
        return _sandbox_failure_result(lang, test_cases, signature, str(exc))

    if "results" not in result:
        return _sandbox_failure_result(
            lang, test_cases, signature, "Sandbox returned no test results."
        )
    return result


def run_reference_solution(
    code: str,
    inputs: list,
    declared_param_count: int = 1,
    function_name: str = "",
    timeout: float | None = None,
) -> dict:
    """Runs an untrusted reference solution inside the isolated sandbox."""
    settings = get_settings()
    ensure_code_execution_available()
    budget = max(
        0.5,
        float(
            timeout
            if timeout is not None
            else getattr(settings, "code_execution_timeout_seconds", 10.0)
        ),
    )
    payload = {
        "mode": "reference",
        "code": code,
        "inputs": list(inputs),
        "declared_param_count": int(declared_param_count or 1),
        "function_name": str(function_name or ""),
        "timeout": budget,
    }
    try:
        result = _run_container(payload, settings)
    except _SandboxExecutionError as exc:
        return {
            "ok": False,
            "has_callable": False,
            "num_params": 0,
            "results": [],
            "error": str(exc),
        }
    return result
