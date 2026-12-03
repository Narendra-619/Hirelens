"""Test-suite configuration.

Signup OTPs are persisted to Supabase in production. The suite must not reach
the network for that, so it pins the in-memory store — the same fallback code
path used when ``signup_otps`` is not deployed. Tests that cover the database
store opt back in explicitly by patching the backend mode.
"""

import os

import pytest

os.environ.setdefault("OTP_STORE_BACKEND", "memory")


@pytest.fixture
def require_sandbox(monkeypatch):
    """Configures the Docker sandbox for tests that execute code.

    The suite must fail loudly when the sandbox is missing rather than falling
    back to host execution. Set ``SANDBOX_DOCKER_COMMAND`` to match the local
    daemon (for example ``wsl -d UbuntuTest -e docker`` on this workstation).
    """
    from backend.core.config import get_settings

    monkeypatch.setenv("CODE_EXECUTION_MODE", "sandbox")
    monkeypatch.setenv(
        "SANDBOX_DOCKER_COMMAND",
        os.environ.get("SANDBOX_DOCKER_COMMAND", "docker"),
    )
    monkeypatch.setenv(
        "SANDBOX_IMAGE",
        os.environ.get("SANDBOX_IMAGE", "hirelens-runner:latest"),
    )
    get_settings.cache_clear()
    try:
        import backend.services.code_runner as code_runner

        status = code_runner.code_execution_status(force=True)
    except Exception as exc:  # pragma: no cover - failure path is asserted below
        pytest.fail(f"Code sandbox is not configured: {exc}")
    if not status.get("available"):
        pytest.fail(f"Code sandbox is unavailable: {status.get('reason')}")
    yield
    get_settings.cache_clear()
