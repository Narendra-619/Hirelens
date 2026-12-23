"""Prompt 7 regression and 20-user load tests for rate limits and reliability.

Covers:
- CROSS-08: Per-user rate limits across /applications, /round-2/run-code,
  /round3/verify-audio-calibration, /round3/attempts/{id}/snapshots, and
  /auth/verify-otp, plus thread-safe locking on in-memory stores.
- CROSS-09: Blocking synchronous calls offloaded from FastAPI event loop so
  /health/live remains responsive during slow STT/upload requests.
- CROSS-10: Shared monotonic wall-clock deadline across models/retry passes in call_llm.
- CROSS-12: Docker BoundedSemaphore caps concurrent containers and embedded
  Round3Worker runs as a single coordinator instance.
- 20-user concurrent local load test with Gemini and Deepgram mocked.
"""

from __future__ import annotations

import asyncio
import io
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import httpx
import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from pydantic import BaseModel

from backend.core.config import get_settings
from backend.core.security import get_current_user, require_candidate
from backend.main import app
from backend.routers import applications as apps_router
from backend.routers import auth as auth_router
from backend.routers import round3 as round3_router
from backend.services import applications as app_service
from backend.services import code_runner
from backend.services import otp_service
from backend.services import quiz_service
from backend.services import round3_worker
from backend.utils import llm_client


class _DummyLLMOut(BaseModel):
    ok: bool


# ---------------------------------------------------------------------------
# CROSS-08: Rate limits & thread-safe in-memory stores
# ---------------------------------------------------------------------------


def test_cross_08_rate_limit_store_protected_by_lock():
    assert hasattr(round3_router, "_RATE_LIMIT_LOCK")
    assert hasattr(apps_router, "_APP_RATE_LIMIT_LOCK") or hasattr(round3_router, "_RATE_LIMIT_LOCK")

    # Concurrent hammer with aggressive pruning window should never raise RuntimeError
    errors: list[BaseException] = []

    def _hammer(worker_idx: int):
        try:
            for i in range(60):
                key = f"user-{worker_idx}-{i}"
                round3_router._check_sliding_rate_limit(
                    round3_router._RATE_LIMIT_STORE,
                    key,
                    100,
                    "test_rate",
                    "Too fast",
                )
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=12) as pool:
        futs = [pool.submit(_hammer, w) for w in range(12)]
        for f in futs:
            f.result()
    assert errors == []


def test_cross_08_verify_otp_and_expensive_endpoints_rate_limited(monkeypatch):
    otp_service._IP_RATE_STORE.clear()
    otp_service._IP_RATE_LAST_SWEEP = 0.0
    round3_router._CALIBRATION_RATE_LIMIT_STORE.clear()
    round3_router._SNAPSHOT_RATE_LIMIT_STORE.clear()
    apps_router._APP_RATE_LIMIT_STORE.clear()
    apps_router._CODE_RUN_RATE_LIMIT_STORE.clear()

    monkeypatch.setattr(
        auth_router,
        "verify_signup_otp",
        lambda **kwargs: {"success": True},
    )

    with TestClient(app) as client:
        # 1. /auth/verify-otp per-IP rate limit
        statuses = []
        for i in range(otp_service.IP_RATE_MAX_REQUESTS + 2):
            resp = client.post(
                "/auth/verify-otp",
                json={"email": f"u{i}@example.com", "otp": "123456"},
            )
            statuses.append(resp.status_code)
        assert 429 in statuses, f"Expected /auth/verify-otp to rate limit, got {statuses}"

        # 2. Per-user rate limits on /applications, /round-2/run-code, /verify-audio-calibration, /snapshots
        app.dependency_overrides[require_candidate] = lambda: {
            "user_id": "cand-rate-1",
            "email": "cand@example.com",
            "role": "candidate",
        }
        app.dependency_overrides[get_current_user] = lambda: {
            "id": "cand-rate-1",
            "user_id": "cand-rate-1",
            "email": "cand@example.com",
            "role": "candidate",
        }
        try:
            async def _fake_create_app(**kwargs):
                return {"id": "app-1", "decision_status": "Submitted", "current_stage": "ATS", "overall_score": 70}

            monkeypatch.setattr(apps_router, "validate_resume_upload", lambda fn, b: ("txt", "text/plain"))
            monkeypatch.setattr(apps_router, "create_application", _fake_create_app)
            monkeypatch.setattr(
                apps_router,
                "run_code_for_question",
                lambda **kwargs: {"all_passed": True, "passed_count": 1, "total_count": 1, "results": []},
            )
            monkeypatch.setattr(
                round3_router,
                "transcribe_spoken_audio",
                lambda *a, **k: {"status": "ok", "transcript": "I am ready", "audio_quality": "clear", "audible": True, "confidence": 0.9},
            )
            monkeypatch.setattr(
                round3_router,
                "_require_attempt_access",
                lambda *a, **k: {"id": "att-1", "application_id": "app-1", "status": "in_progress"},
            )
            monkeypatch.setattr(round3_router, "upload_snapshot", lambda p, c, content_type="image/jpeg": p)
            monkeypatch.setattr(round3_router, "get_supabase", lambda: SimpleNamespace(
                table=lambda name: SimpleNamespace(
                    insert=lambda payload: SimpleNamespace(execute=lambda: SimpleNamespace(data=[{}]))
                )
            ))

            app_statuses = [
                client.post(
                    "/applications",
                    data={"role_id": "role-1"},
                    files={"file": ("resume.txt", b"Python FastAPI Docker AWS experience " * 3, "text/plain")},
                ).status_code
                for _ in range(15)
            ]
            assert 429 in app_statuses, f"Expected /applications 429, got {app_statuses}"

            code_statuses = [
                client.post(
                    "/applications/app-1/round-2/run-code",
                    json={"question_id": "q1", "language": "python", "code": "def f(): return 1"},
                ).status_code
                for _ in range(25)
            ]
            assert 429 in code_statuses, f"Expected /round-2/run-code 429, got {code_statuses}"

            cal_statuses = [
                client.post(
                    "/round3/verify-audio-calibration",
                    data={"expected_sentence": "I am ready"},
                    files={"audio_file": ("cal.webm", b"\x11\x22" * 1000, "audio/webm")},
                ).status_code
                for _ in range(18)
            ]
            assert 429 in cal_statuses, f"Expected /verify-audio-calibration 429, got {cal_statuses}"

            snap_statuses = [
                client.post(
                    "/round3/attempts/att-1/snapshots",
                    files={"file": ("frame.jpg", b"\xff\xd8\xff\xe0" * 50, "image/jpeg")},
                ).status_code
                for _ in range(45)
            ]
            assert 429 in snap_statuses, f"Expected /snapshots 429, got {snap_statuses}"
        finally:
            app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# CROSS-09: Slow blocking calls stay off the FastAPI asyncio event loop
# ---------------------------------------------------------------------------


def test_cross_09_slow_sync_stt_does_not_block_health_live_on_event_loop(monkeypatch):
    round3_router._CALIBRATION_RATE_LIMIT_STORE.clear()
    stt_started = threading.Event()

    def _slow_stt(*args, **kwargs):
        stt_started.set()
        time.sleep(0.35)
        return {
            "status": "ok",
            "transcript": "I am ready to begin my interview",
            "audio_quality": "clear",
            "audible": True,
            "confidence": 0.95,
        }

    monkeypatch.setattr(round3_router, "transcribe_spoken_audio", _slow_stt)
    app.dependency_overrides[get_current_user] = lambda: {
        "id": "cand-evt",
        "user_id": "cand-evt",
        "email": "evt@example.com",
        "role": "candidate",
    }

    async def _run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            cal_tasks = [
                asyncio.create_task(
                    ac.post(
                        "/round3/verify-audio-calibration",
                        data={"expected_sentence": "I am ready"},
                        files={"audio_file": ("cal.webm", b"\x11\x22" * 1000, "audio/webm")},
                    )
                )
                for _ in range(4)
            ]
            # Wait until a worker thread is actively inside blocking sync STT
            for _ in range(40):
                if stt_started.is_set():
                    break
                await asyncio.sleep(0.01)
            assert stt_started.is_set()
            t0 = time.perf_counter()
            health_resp = await ac.get("/health/live")
            health_elapsed = time.perf_counter() - t0
            responses = await asyncio.gather(*cal_tasks)
            return health_resp, health_elapsed, responses

    try:
        health_resp, health_elapsed, responses = asyncio.run(_run())
        assert health_resp.status_code == 200
        # 4 * 0.35s = 1.4s if blocking the event loop; must respond fast in a thread!
        assert health_elapsed < 0.25, f"/health/live stalled {health_elapsed:.3f}s on event loop"
        assert all(r.status_code == 200 for r in responses)
    finally:
        app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# CROSS-10: Shared monotonic deadline bounds call_llm across retries & models
# ---------------------------------------------------------------------------


def test_cross_10_call_llm_enforces_single_overall_deadline(monkeypatch):
    monkeypatch.setattr(llm_client, "_log_llm_call", lambda **kwargs: None)
    observed_timeouts: list[int] = []

    class _SlowFailingModels:
        def generate_content(self, *, model, contents, config):
            http_opts = getattr(config, "http_options", None)
            if http_opts and getattr(http_opts, "timeout", None) is not None:
                observed_timeouts.append(int(http_opts.timeout))
            time.sleep(0.22)
            raise RuntimeError("503 Service Unavailable")

    fake_client = SimpleNamespace(models=_SlowFailingModels())

    t0 = time.perf_counter()
    with pytest.raises(llm_client.LLMExecutionError):
        llm_client.call_llm(
            "test prompt",
            response_model=_DummyLLMOut,
            models=["m1", "m2", "m3"],
            timeout=0.55,
            purpose="cross_10_deadline_test",
            client=fake_client,
            max_retry_passes=3,
        )
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.0, f"call_llm overran overall deadline: elapsed={elapsed:.2f}s"
    assert len(observed_timeouts) < 5
    if len(observed_timeouts) >= 2:
        assert observed_timeouts[-1] < observed_timeouts[0]


def test_call_llm_caps_individual_attempt_with_per_attempt_timeout(monkeypatch):
    monkeypatch.setattr(llm_client, "_log_llm_call", lambda **kwargs: None)
    observed_timeouts: list[int] = []

    class _FakeModels:
        def generate_content(self, *, model, contents, config):
            http_opts = getattr(config, "http_options", None)
            if http_opts and getattr(http_opts, "timeout", None) is not None:
                observed_timeouts.append(int(http_opts.timeout))
            if model == "m1":
                raise RuntimeError("503 Service Unavailable")
            return SimpleNamespace(text='{"ok": true}')

    res = llm_client.call_llm(
        "test prompt",
        response_model=_DummyLLMOut,
        models=["m1", "m2"],
        timeout=180.0,
        per_attempt_timeout=45.0,
        purpose="per_attempt_cap_test",
        client=SimpleNamespace(models=_FakeModels()),
        max_retry_passes=1,
    )
    assert res.model_used == "m2"
    assert observed_timeouts
    assert all(t <= 45000 for t in observed_timeouts)


def test_call_llm_stops_cleanly_below_gemini_10s_minimum_deadline(monkeypatch):
    monkeypatch.setattr(llm_client, "_log_llm_call", lambda **kwargs: None)
    calls = {"count": 0}
    fake_now = {"t": 100.0}

    def _monotonic():
        return fake_now["t"]

    class _FailingModels:
        def generate_content(self, *, model, contents, config):
            calls["count"] += 1
            # Jump past the threshold so only 7s remain on a 12s budget.
            fake_now["t"] = 105.0
            raise RuntimeError("503 Service Unavailable")

    monkeypatch.setattr(llm_client.time, "monotonic", _monotonic)
    with pytest.raises(llm_client.LLMExecutionError):
        llm_client.call_llm(
            "test prompt",
            response_model=_DummyLLMOut,
            models=["m1", "m2", "m3"],
            timeout=12.0,
            purpose="min_deadline_guard_test",
            client=SimpleNamespace(models=_FailingModels()),
            max_retry_passes=2,
        )
    # Only the first model ran; once remaining dropped to 7s (< 10s), it stopped
    # instead of sending guaranteed HTTP 400 deadlines to m2 and m3.
    assert calls["count"] == 1


# ---------------------------------------------------------------------------
# CROSS-12: Bounded Docker concurrency & single Round3Worker
# ---------------------------------------------------------------------------


def test_cross_12_docker_semaphore_caps_concurrent_containers(monkeypatch):
    monkeypatch.setenv("CODE_EXECUTION_MODE", "sandbox")
    monkeypatch.setenv("SANDBOX_MAX_CONCURRENCY", "2")
    get_settings.cache_clear()
    # Reset cached semaphore so test env value takes effect
    if hasattr(code_runner, "_reset_docker_semaphore_for_tests"):
        code_runner._reset_docker_semaphore_for_tests()

    active = 0
    peak = 0
    guard = threading.Lock()

    class _ConcurrentPopen:
        def __init__(self, *args, **kwargs):
            nonlocal active, peak
            with guard:
                active += 1
                peak = max(peak, active)
            self.returncode = 0
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(
                b'{"language":"python","results":[{"id":1,"actual":[0,1],"error":null}]}\n'
            )
            self.stderr = io.BytesIO()

        def poll(self):
            return 0

        def kill(self):
            pass

        def wait(self, timeout=None):
            nonlocal active
            time.sleep(0.06)
            with guard:
                active -= 1
            return 0

    try:
        monkeypatch.setattr(code_runner, "ensure_code_execution_available", lambda: {"available": True})
        monkeypatch.setattr(code_runner, "_remove_container", lambda *a, **k: None)
        monkeypatch.setattr(code_runner.subprocess, "Popen", lambda *a, **k: _ConcurrentPopen())

        with ThreadPoolExecutor(max_workers=8) as pool:
            futs = [
                pool.submit(
                    code_runner.execute_code_submission,
                    "python",
                    "def twoSum(n, t): return [0, 1]",
                    [{"id": 1, "input": [[2, 7], 9], "expected": [0, 1]}],
                )
                for _ in range(8)
            ]
            results = [f.result() for f in futs]

        assert all(r["all_passed"] is True for r in results)
        assert peak <= 2, f"Expected max 2 concurrent containers, observed {peak}"
    finally:
        if hasattr(code_runner, "_reset_docker_semaphore_for_tests"):
            code_runner._reset_docker_semaphore_for_tests()
        get_settings.cache_clear()


def test_cross_12_single_embedded_round3_worker_singleton(monkeypatch):
    round3_worker.stop_embedded_worker()
    monkeypatch.setattr(round3_worker.Round3Worker, "poll_once", lambda self: 0)

    w1 = round3_worker.start_embedded_worker()
    w2 = round3_worker.start_embedded_worker()
    try:
        assert w1 is w2
        assert w1._thread is not None and w1._thread.is_alive()
    finally:
        round3_worker.stop_embedded_worker()


# ---------------------------------------------------------------------------
# 20-user local load test (Gemini & Deepgram mocked)
# ---------------------------------------------------------------------------


def test_prompt7_20_user_concurrent_load_test(monkeypatch):
    round3_router._RATE_LIMIT_STORE.clear()
    round3_router._ANSWER_RATE_LIMIT_STORE.clear()
    if hasattr(round3_router, "_CALIBRATION_RATE_LIMIT_STORE"):
        round3_router._CALIBRATION_RATE_LIMIT_STORE.clear()
    if hasattr(apps_router, "_APP_RATE_LIMIT_STORE"):
        apps_router._APP_RATE_LIMIT_STORE.clear()

    # Bound Docker to 3 concurrent executions under 20-user burst
    monkeypatch.setenv("SANDBOX_MAX_CONCURRENCY", "3")
    get_settings.cache_clear()
    if hasattr(code_runner, "_reset_docker_semaphore_for_tests"):
        code_runner._reset_docker_semaphore_for_tests()

    docker_active = 0
    docker_peak = 0
    docker_lock = threading.Lock()

    def _mock_exec_code(language, code, cases, signature=None):
        nonlocal docker_active, docker_peak
        sem = code_runner._get_docker_semaphore(get_settings())
        with sem:
            with docker_lock:
                docker_active += 1
                docker_peak = max(docker_peak, docker_active)
            time.sleep(0.03)
            with docker_lock:
                docker_active -= 1
        return {"language": language, "all_passed": True, "passed_count": 1, "total_count": 1, "results": []}

    monkeypatch.setattr(apps_router, "validate_resume_upload", lambda fn, b: ("txt", "text/plain"))

    async def _mock_create_app(**kwargs):
        await asyncio.sleep(0.02)
        return {
            "id": f"app-{kwargs['candidate']['user_id']}",
            "decision_status": "Submitted",
            "current_stage": "ATS",
            "overall_score": 78.0,
        }

    monkeypatch.setattr(apps_router, "create_application", _mock_create_app)
    monkeypatch.setattr(
        apps_router,
        "run_code_for_question",
        lambda **kwargs: _mock_exec_code(kwargs["language"], kwargs["code"], []),
    )
    monkeypatch.setattr(
        round3_router,
        "transcribe_spoken_audio",
        lambda *a, **k: (time.sleep(0.02) or {
            "status": "ok",
            "transcript": "I am ready to begin my interview",
            "audio_quality": "clear",
            "audible": True,
            "confidence": 0.92,
        }),
    )

    async def _dep_user(request: Request):
        uid = request.headers.get("x-load-user", "u-default")
        return {"id": uid, "user_id": uid, "email": f"{uid}@example.com", "role": "candidate"}

    app.dependency_overrides[require_candidate] = _dep_user
    app.dependency_overrides[get_current_user] = _dep_user

    async def _run_20_users():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            async def _simulate_user(idx: int):
                headers = {"x-load-user": f"load-user-{idx}"}
                r1 = await ac.post(
                    "/applications",
                    headers=headers,
                    data={"role_id": "role-1"},
                    files={"file": ("cv.txt", b"Python Docker Kubernetes experience " * 3, "text/plain")},
                )
                r2 = await ac.post(
                    f"/applications/app-load-user-{idx}/round-2/run-code",
                    headers=headers,
                    json={"question_id": "q1", "language": "python", "code": "def s(): return 1"},
                )
                r3 = await ac.post(
                    "/round3/verify-audio-calibration",
                    headers=headers,
                    data={"expected_sentence": "I am ready"},
                    files={"audio_file": ("cal.webm", b"\x22\x33" * 800, "audio/webm")},
                )
                rh = await ac.get("/health/live")
                return [r1.status_code, r2.status_code, r3.status_code, rh.status_code]

            return await asyncio.gather(*[_simulate_user(i) for i in range(20)])

    try:
        all_statuses = asyncio.run(_run_20_users())
        assert len(all_statuses) == 20
        for row in all_statuses:
            assert row == [200, 200, 200, 200], f"Unexpected load status row: {row}"
        assert 1 <= docker_peak <= 3
    finally:
        app.dependency_overrides.clear()
        if hasattr(code_runner, "_reset_docker_semaphore_for_tests"):
            code_runner._reset_docker_semaphore_for_tests()
        get_settings.cache_clear()
