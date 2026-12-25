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

import importlib.util
import json
import logging
import os
import shlex
import shutil
import subprocess
import threading
import time
import uuid
from datetime import timedelta
from pathlib import Path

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
    _effective_case_params,
    _expected_value,
    _failed_results,
    _finalize_results,
    _signature_parts,
    _test_payload,
    _value_type_name,
)

logger = logging.getLogger(__name__)
_DOCKER_SEMAPHORE_LOCK = threading.Lock()
_DOCKER_SEMAPHORE: threading.BoundedSemaphore | None = None
_DOCKER_SEMAPHORE_SIZE: int | None = None


def _get_docker_semaphore(settings) -> threading.BoundedSemaphore:
    """Returns the process-wide semaphore bounding simultaneous Docker runs."""
    global _DOCKER_SEMAPHORE, _DOCKER_SEMAPHORE_SIZE
    limit = max(1, int(getattr(settings, "sandbox_max_concurrency", 4) or 4))
    with _DOCKER_SEMAPHORE_LOCK:
        if _DOCKER_SEMAPHORE is None or _DOCKER_SEMAPHORE_SIZE != limit:
            _DOCKER_SEMAPHORE = threading.BoundedSemaphore(limit)
            _DOCKER_SEMAPHORE_SIZE = limit
        return _DOCKER_SEMAPHORE


def _reset_docker_semaphore_for_tests() -> None:
    global _DOCKER_SEMAPHORE, _DOCKER_SEMAPHORE_SIZE
    with _DOCKER_SEMAPHORE_LOCK:
        _DOCKER_SEMAPHORE = None
        _DOCKER_SEMAPHORE_SIZE = None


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
    parts = shlex.split(raw, posix=(os.name != "nt"))
    if os.name == "nt":
        cleaned = []
        for token in parts:
            if len(token) >= 2 and token[0] == token[-1] and token[0] in {'"', "'"}:
                token = token[1:-1]
            cleaned.append(token)
        return cleaned
    return parts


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

    mode = str(getattr(settings, "code_execution_mode", "disabled") or "disabled").strip().lower()
    if mode == "vercel":
        has_sdk = importlib.util.find_spec("vercel.sandbox") is not None
        has_oidc = bool(os.environ.get("VERCEL_OIDC_TOKEN", "").strip())
        has_token_creds = bool(
            (getattr(settings, "vercel_token", "") or os.environ.get("VERCEL_TOKEN", "")).strip()
            and (getattr(settings, "vercel_team_id", "") or os.environ.get("VERCEL_TEAM_ID", "")).strip()
            and (getattr(settings, "vercel_project_id", "") or os.environ.get("VERCEL_PROJECT_ID", "")).strip()
        )
        if not has_sdk:
            result = _status_reason(
                settings,
                "vercel-sandbox package is not installed in this environment.",
            )
        elif not (has_oidc or has_token_creds):
            result = _status_reason(
                settings,
                "VERCEL_TOKEN, VERCEL_TEAM_ID, and VERCEL_PROJECT_ID must be configured for Vercel Sandbox.",
            )
        else:
            result = {
                "available": True,
                "mode": "vercel",
                "image": "vercel/sandbox/universal:latest",
                "reason": "",
            }
        with _STATUS_LOCK:
            _STATUS_CACHE["key"] = key
            _STATUS_CACHE["at"] = time.monotonic()
            _STATUS_CACHE["value"] = dict(result)
        return result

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

    semaphore = _get_docker_semaphore(settings)
    wait_budget = min(30.0, max(5.0, timeout))
    if not semaphore.acquire(timeout=wait_budget):
        raise CodeExecutionDisabled(
            "Code execution queue is busy. Please retry in a few seconds."
        )

    try:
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
    finally:
        semaphore.release()

    stdout = stdout_state["data"].decode("utf-8", errors="replace")
    stderr = stderr_state["data"].decode("utf-8", errors="replace")

    if timed_out:
        combined = f"{stderr}\n{stdout}".lower()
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
        if any(marker in combined for marker in infra_markers):
            raise CodeExecutionDisabled(
                f"Sandbox runtime is unavailable (timed out after {int(timeout)}s)."
            )
        raise _SandboxExecutionError(
            f"Time Limit Exceeded (sandbox execution timed out after {int(timeout)}s)."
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


_TYPE_ALIASES = {
    "int[]": "list[int]",
    "string[]": "list[str]",
    "bool[]": "list[bool]",
}


def _normalize_inferred_type(type_name: str) -> str:
    raw = str(type_name or "").strip()
    return _TYPE_ALIASES.get(raw.lower(), raw)


def _sandbox_signature_for_execution(
    signature: dict | None, test_cases: list[dict]
) -> dict | None:
    """Forwards parameter/return types to the container without leaking expected values."""
    _, existing_params, existing_ret, _ = _signature_parts(signature)
    inferred_params = _effective_case_params(existing_params, test_cases)
    normalized_params: list[dict] = []
    has_param_types = False
    for param in inferred_params:
        entry = dict(param) if isinstance(param, dict) else {}
        t_val = _normalize_inferred_type(entry.get("type") or "")
        if t_val:
            entry["type"] = t_val
            has_param_types = True
        normalized_params.append(entry)

    inferred_return = existing_ret
    if not inferred_return:
        saw_list = False
        for tc in test_cases:
            if not isinstance(tc, dict):
                continue
            expected = _expected_value(tc)
            if isinstance(expected, (list, tuple)):
                saw_list = True
            inferred = _normalize_inferred_type(_value_type_name(expected))
            if inferred:
                inferred_return = inferred
                break
        if not inferred_return and saw_list:
            inferred_return = "list[int]"

    if not inferred_return and not has_param_types:
        return signature

    merged = dict(signature or {})
    if has_param_types:
        merged["parameters"] = normalized_params
    if inferred_return:
        merged["return_type"] = inferred_return
    return merged


def _run_vercel_sandbox(payload: dict, settings) -> dict:
    """Runs one payload inside an isolated Vercel Sandbox Firecracker microVM."""
    try:
        from vercel.api import session as vercel_session
        from vercel.sandbox import NetworkPolicy, SnapshotSource, sync as vercel_sandbox
    except ImportError as exc:
        raise CodeExecutionDisabled(
            "vercel-sandbox package is not installed."
        ) from exc

    token = (getattr(settings, "vercel_token", "") or os.environ.get("VERCEL_TOKEN", "")).strip()
    team_id = (getattr(settings, "vercel_team_id", "") or os.environ.get("VERCEL_TEAM_ID", "")).strip()
    project_id = (getattr(settings, "vercel_project_id", "") or os.environ.get("VERCEL_PROJECT_ID", "")).strip()
    snapshot_id = (
        getattr(settings, "vercel_sandbox_snapshot_id", "")
        or os.environ.get("VERCEL_SANDBOX_SNAPSHOT_ID", "")
    ).strip()
    sandbox_image = (
        getattr(settings, "vercel_sandbox_image", "")
        or os.environ.get("VERCEL_SANDBOX_IMAGE", "")
    ).strip()
    if token:
        os.environ.setdefault("VERCEL_TOKEN", token)
    if team_id:
        os.environ.setdefault("VERCEL_TEAM_ID", team_id)
    if project_id:
        os.environ.setdefault("VERCEL_PROJECT_ID", project_id)

    create_kwargs: dict = {
        "network_policy": NetworkPolicy.deny_all(),
    }
    if snapshot_id:
        create_kwargs["source"] = SnapshotSource(snapshot_id=snapshot_id)
    elif sandbox_image:
        create_kwargs["image"] = sandbox_image

    root_dir = Path(__file__).resolve().parents[2]
    executor_src = (root_dir / "backend" / "services" / "code_executor.py").read_text(encoding="utf-8")
    entrypoint_src = (root_dir / "sandbox" / "entrypoint.py").read_text(encoding="utf-8")
    payload_json = json.dumps(payload, ensure_ascii=False)

    timeout = max(
        10.0,
        float(getattr(settings, "sandbox_container_timeout_seconds", 30.0) or 30.0),
    )
    output_limit = max(1024, int(getattr(settings, "sandbox_output_kb", 64) or 64) * 1024)
    create_kwargs["execution_time_limit"] = timedelta(seconds=max(60, int(timeout * 3)))

    semaphore = _get_docker_semaphore(settings)
    wait_budget = min(30.0, max(5.0, timeout))
    if not semaphore.acquire(timeout=wait_budget):
        raise CodeExecutionDisabled(
            "Code execution queue is busy. Please retry in a few seconds."
        )
    try:
        with vercel_session():
            with vercel_sandbox.create_sandbox(**create_kwargs) as box:
                box.fs.write_text("/tmp/runner/backend/__init__.py", "")
                box.fs.write_text("/tmp/runner/backend/services/__init__.py", "")
                box.fs.write_text("/tmp/runner/backend/services/code_executor.py", executor_src)
                box.fs.write_text("/tmp/runner/entrypoint.py", entrypoint_src)
                box.fs.write_text("/tmp/runner/payload.json", payload_json)

                proc = box.run_command(
                    "sh",
                    [
                        "-c",
                        "HIRELENS_SANDBOX_CONTAINER=1 PYTHONPATH=/tmp/runner HOME=/tmp TMPDIR=/tmp "
                        "PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 "
                        "python3 /tmp/runner/entrypoint.py < /tmp/runner/payload.json",
                    ],
                    capture_output=True,
                )
                stdout = proc.stdout.decode("utf-8", errors="replace") if isinstance(proc.stdout, (bytes, bytearray)) else str(proc.stdout or "")
                stderr = proc.stderr.decode("utf-8", errors="replace") if isinstance(proc.stderr, (bytes, bytearray)) else str(proc.stderr or "")
                exit_code = getattr(proc, "exit_code", getattr(proc, "returncode", 0))
    except CodeExecutionDisabled:
        raise
    except Exception as exc:  # noqa: BLE001
        raise CodeExecutionDisabled(f"Vercel Sandbox unavailable: {exc}") from exc
    finally:
        semaphore.release()

    if len(stdout.encode("utf-8")) > output_limit or len(stderr.encode("utf-8")) > output_limit:
        raise _SandboxExecutionError(
            f"Sandbox output exceeded the {output_limit // 1024} KB limit."
        )
    if exit_code not in (0, None):
        detail = (stderr or stdout).strip().splitlines()
        reason = detail[-1][:300] if detail else "sandbox exited with an error"
        raise _SandboxExecutionError(
            f"Vercel Sandbox execution failed (exit {exit_code}): {reason}"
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


def _run_sandbox(payload: dict, settings) -> dict:
    """Dispatches execution to the configured isolated sandbox backend."""
    mode = str(getattr(settings, "code_execution_mode", "disabled") or "disabled").strip().lower()
    if mode == "vercel":
        return _run_vercel_sandbox(payload, settings)
    return _run_container(payload, settings)


def execute_code_submission(
    language: str,
    code: str,
    test_cases: list[dict],
    signature: dict | None = None,
) -> dict:
    """Executes candidate code inside the isolated sandbox only.

    Expected outputs stay completely outside the sandbox; the container returns
    raw per-case actual outputs and host code compares them against expectations.
    """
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
    sanitized_cases = _test_payload(test_cases)
    sandbox_signature = _sandbox_signature_for_execution(signature, test_cases)
    payload = {
        "mode": "submission",
        "language": lang,
        "code": code,
        "test_cases": sanitized_cases,
        "signature": sandbox_signature,
        "timeout": timeout,
    }
    try:
        result = _run_sandbox(payload, settings)
    except _SandboxExecutionError as exc:
        logger.warning("Sandbox submission failed for language %s: %s", lang, exc)
        return _sandbox_failure_result(lang, test_cases, signature, str(exc))

    raw_results = result.get("results") if isinstance(result, dict) else None
    if not isinstance(raw_results, list):
        return _sandbox_failure_result(
            lang, test_cases, signature, "Sandbox returned no test results."
        )

    # Strip any verdict/expected fields an untrusted runner response might try
    # to inject and perform all grading in the backend process.
    untrusted_stripped = [
        {
            "id": item.get("id"),
            "actual": item.get("actual"),
            "error": item.get("error"),
            "execution_time_ms": item.get("execution_time_ms"),
        }
        for item in raw_results
        if isinstance(item, dict)
    ]
    _, _, _, order_matters = _signature_parts(signature)
    final_results = _finalize_results(untrusted_stripped, test_cases, order_matters)
    passed_count = sum(1 for item in final_results if item.get("passed"))
    total_count = len(test_cases)
    return {
        "language": lang,
        "passed_count": passed_count,
        "tests_passed": passed_count,
        "total_count": total_count,
        "total_tests": total_count,
        "all_passed": passed_count == total_count and total_count > 0,
        "results": final_results,
    }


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
        result = _run_sandbox(payload, settings)
    except _SandboxExecutionError as exc:
        return {
            "ok": False,
            "has_callable": False,
            "num_params": 0,
            "results": [],
            "error": str(exc),
        }
    return result
