"""Regression tests for bugs found during the full-application audit.

Each test pins one concrete defect that previously raised an unhandled 500,
mutated state on a rejected request, or leaked a secret.
"""

import logging
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

import backend.routers.round3 as round3
import backend.services.applications as applications
import backend.services.otp_service as otp_service
import backend.services.quiz_generator as quiz_generator
import backend.services.quiz_service as quiz_service
from backend.services.code_runner import run_reference_solution


# ---------------------------------------------------------------------------
# Round 2 submission: client-controlled payloads
# ---------------------------------------------------------------------------


class _FakeQuery:
    def __init__(self, client, table_name):
        self.client = client
        self.table_name = table_name

    def select(self, *_args, **_kwargs):
        return self

    def eq(self, *_args, **_kwargs):
        return self

    def is_(self, *_args, **_kwargs):
        return self

    def neq(self, *_args, **_kwargs):
        return self

    def in_(self, *_args, **_kwargs):
        return self

    def order(self, *_args, **_kwargs):
        return self

    def limit(self, *_args, **_kwargs):
        return self

    def update(self, payload):
        self.client.writes.append((self.table_name, "update", payload))
        return self

    def insert(self, payload):
        self.client.writes.append((self.table_name, "insert", payload))
        return self

    def upsert(self, payload, **_kwargs):
        self.client.writes.append((self.table_name, "upsert", payload))
        return self

    def delete(self):
        return self

    def execute(self):
        return SimpleNamespace(data=[])


class _FakeSupabase:
    def __init__(self):
        self.writes = []

    def table(self, name):
        return _FakeQuery(self, name)


def _patch_quiz_submission(monkeypatch):
    client = _FakeSupabase()
    monkeypatch.setattr(quiz_service, "get_supabase", lambda: client)
    monkeypatch.setattr(
        quiz_service,
        "fetch_application",
        lambda application_id: {
            "id": application_id,
            "candidate_id": "cand-1",
            "decision_status": "Shortlisted",
            "job_role_id": "role-1",
            "overall_score": 90,
        },
    )
    monkeypatch.setattr(quiz_service, "fetch_role", lambda role_id: {"title": "Engineer"})
    started_at = datetime.now(timezone.utc).isoformat()
    expires_at = (
        datetime.now(timezone.utc) + timedelta(minutes=quiz_service.TIME_LIMIT_MINUTES)
    ).isoformat()
    monkeypatch.setattr(
        quiz_service,
        "_build_or_load_assessment_package",
        lambda application, role: {
            "questions": [
                {
                    "id": "m1",
                    "type": "mcq",
                    "points": 2,
                    "options": ["right", "wrong"],
                    "difficulty": "easy",
                    "index": 1,
                }
            ],
            "solutions": {"m1": {"correct_index": 0}},
            "round": {
                "details": {
                    "assessment_started_at": started_at,
                    "assessment_expires_at": expires_at,
                },
                "round_status": "In Progress",
            },
        },
    )
    monkeypatch.setattr(applications, "_fetch_profile", lambda user_id: None)
    return client


def test_quiz_submit_tolerates_non_numeric_proctoring_counters(monkeypatch):
    client = _patch_quiz_submission(monkeypatch)

    result = quiz_service.submit_quiz_for_application(
        application_id="app-1",
        candidate_user={"user_id": "cand-1"},
        answers={"mcq": {"m1": 0}},
        proctoring_log={
            "tab_switches": None,
            "paste_events": "not-a-number",
            "phone_detected_count": -3,
            "multiple_persons_count": 1e9,
            "face_missing_count": float("nan"),
            "webcam_proctored": "yes",
        },
    )

    assert result["score"] == 100.0
    proctoring = next(
        payload["details"]["proctoring"]
        for table, action, payload in client.writes
        if table == "application_rounds"
        and action == "upsert"
        and "proctoring" in (payload.get("details") or {})
    )
    assert proctoring["tab_switches"] == 0
    assert proctoring["paste_events"] == 0
    assert proctoring["phone_detected_count"] == 0
    assert proctoring["multiple_persons_count"] == 10_000  # clamped ceiling
    assert proctoring["face_missing_count"] == 0
    assert proctoring["webcam_proctored"] is True


def test_quiz_submit_tolerates_malformed_answer_sections(monkeypatch):
    _patch_quiz_submission(monkeypatch)

    # "mcq" is not a mapping and "coding" is a list: both must be ignored
    # rather than raising AttributeError on .get().
    result = quiz_service.submit_quiz_for_application(
        application_id="app-1",
        candidate_user={"user_id": "cand-1"},
        answers={"mcq": ["m1"], "coding": [1, 2, 3]},
        proctoring_log=["not", "a", "dict"],
    )

    assert result["score"] == 0.0
    assert result["passed"] is False


def test_safe_int_bounds_and_defaults():
    assert quiz_service._safe_int(None) == 0
    assert quiz_service._safe_int("abc") == 0
    assert quiz_service._safe_int(-5) == 0
    assert quiz_service._safe_int("7") == 7
    assert quiz_service._safe_int(4.9) == 4
    assert quiz_service._safe_int(True) == 1
    assert quiz_service._safe_int(10**9) == 10_000


# ---------------------------------------------------------------------------
# Round 3 promotion: validate before writing
# ---------------------------------------------------------------------------


class _RecordingSupabase:
    def __init__(self, round_three_row):
        self.round_three_row = round_three_row
        self.writes = []

    def table(self, name):
        return _RecordingQuery(self, name)


class _RecordingQuery(_FakeQuery):
    def execute(self):
        if self.table_name == "application_rounds":
            return SimpleNamespace(data=[dict(self.client.round_three_row)])
        return SimpleNamespace(data=[])


def test_promotion_to_round_3_does_not_write_when_interview_already_finished(monkeypatch):
    client = _RecordingSupabase(
        {"round_status": "Under Review", "score": 71.5, "completed_at": "2026-11-01T10:00:00+00:00"}
    )
    monkeypatch.setattr(applications, "get_supabase", lambda: client)
    monkeypatch.setattr(
        applications,
        "fetch_application",
        lambda application_id: {
            "id": application_id,
            "candidate_id": "cand-1",
            "decision_status": "Shortlisted",
            "current_stage": "Technical Quiz",
        },
    )

    with pytest.raises(HTTPException) as exc:
        applications.promote_candidate_to_round_3(
            application_id="app-1",
            recruiter={"user_id": "rec-1", "email": "rec@example.com"},
        )

    assert exc.value.status_code == 409
    assert client.writes == [], "a rejected promotion must not mutate the application or Round 2"


# ---------------------------------------------------------------------------
# OTP: throttling, pruning, lookup and log hygiene
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clear_otp_store():
    otp_service._OTP_STORE.clear()
    yield
    otp_service._OTP_STORE.clear()


def test_otp_resend_is_throttled():
    with patch("backend.services.otp_service.dispatch_otp_email"):
        otp_service.send_signup_otp(email="resend@example.com", full_name="R")

        with pytest.raises(HTTPException) as exc:
            otp_service.send_signup_otp(email="resend@example.com", full_name="R")

    assert exc.value.status_code == 429
    assert exc.value.headers["Retry-After"].isdigit()


def test_otp_store_drops_expired_entries():
    now = datetime.now(timezone.utc)
    otp_service._OTP_STORE["stale@example.com"] = {
        "code": "111111",
        "created_at": now - timedelta(minutes=30),
        "expires_at": now - timedelta(minutes=20),
        "attempts": 0,
        "full_name": "",
    }

    with patch("backend.services.otp_service.dispatch_otp_email"):
        otp_service.send_signup_otp(email="fresh@example.com", full_name="F")

    assert "stale@example.com" not in otp_service._OTP_STORE
    assert "fresh@example.com" in otp_service._OTP_STORE


def test_otp_code_never_reaches_the_log(caplog):
    with caplog.at_level(logging.INFO, logger="backend.services.otp_service"):
        with patch("backend.services.otp_service.dispatch_otp_email"):
            code = otp_service.send_signup_otp(email="logs@example.com", full_name="L")

    assert code not in caplog.text
    assert "logs@example.com" in caplog.text


def test_user_lookup_pages_past_the_first_admin_page():
    client = MagicMock()
    client.table.side_effect = RuntimeError("profiles table unavailable")
    first_page = [{"id": f"user-{index}", "email": f"user{index}@example.com"} for index in range(200)]
    second_page = [{"id": "late-user-id", "email": "late@example.com"}]
    client.auth.admin.list_users.side_effect = (
        lambda page=1, per_page=200: first_page if page == 1 else second_page
    )

    assert otp_service._find_user_id_by_email(client, "late@example.com") == "late-user-id"


def test_user_lookup_prefers_the_profiles_table():
    client = MagicMock()
    client.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value = (
        SimpleNamespace(data=[{"id": "profile-id", "email": "known@example.com"}])
    )

    assert otp_service._find_user_id_by_email(client, "known@example.com") == "profile-id"
    client.auth.admin.list_users.assert_not_called()


# ---------------------------------------------------------------------------
# Round 3 answers: one graded attempt per question
# ---------------------------------------------------------------------------


def test_answer_is_final_only_after_a_successful_transcription():
    assert round3._answer_is_final({"transcript": "I led the migration.", "evaluation_status": "completed"})
    assert not round3._answer_is_final({"transcript": "", "evaluation_status": "unavailable"})
    assert not round3._answer_is_final({"transcript": "  ", "evaluation_status": "completed"})
    assert not round3._answer_is_final({})


def test_stored_answer_response_marks_duplicates():
    response = round3._stored_answer_response(
        {
            "question_id": "q1",
            "audio_storage_path": "local:attempt-1/audio/q1.webm",
            "transcript": "I owned it.",
            "evaluation_status": "completed",
            "scores": {"overall": 82.0},
        }
    )

    assert response["duplicate"] is True
    assert response["question_id"] == "q1"
    # Signed URLs belong to the recruiter report, not the answer response.
    assert "audio_url" not in response
    assert response["evaluation"]["scores"] == {"overall": 82.0}


class _AnswersFallbackClient:
    """hr_answers is missing; application_rounds still holds the answer."""

    def table(self, name):
        if name == "hr_answers":
            raise RuntimeError("hr_answers table missing")
        return _DetailsQuery(self, name)


class _DetailsQuery(_FakeQuery):
    def execute(self):
        return SimpleNamespace(
            data=[
                {
                    "details": {
                        "answers": {
                            "q1": {
                                "audio_storage_path": "attempt-1/audio/q1.webm",
                                "transcript": "Already answered.",
                                "evaluation_status": "completed",
                            }
                        }
                    }
                }
            ]
        )


def test_stored_answer_falls_back_to_round_details():
    answer = round3._find_stored_answer(_AnswersFallbackClient(), "attempt-1", "app-1", "q1")

    assert answer is not None
    assert answer["transcript"] == "Already answered."


# ---------------------------------------------------------------------------
# Reference-solution execution: untrusted LLM output
# ---------------------------------------------------------------------------


def _coding_problem(reference_solution: str):
    return {
        "id": "code_1",
        "difficulty": "easy",
        "points": 12,
        "title": "Sum Array",
        "description": "Sum all numbers.",
        "signature": {
            "function_name": "sumArray",
            "parameters": [{"name": "nums", "type": "list[int]"}],
            "return_type": "int",
            "order_matters": True,
        },
        "reference_solution": reference_solution,
        "base_test_cases": [{"input": [[1, 2, 3]]}, {"input": [[0, 0]]}],
    }


def test_reference_solution_cannot_import_os_or_subprocess():
    for source in (
        "import os\ndef sumArray(nums):\n    os.system('echo pwned')\n    return 0",
        "import subprocess\ndef sumArray(nums):\n    return 0",
        "from os import system\ndef sumArray(nums):\n    return 0",
    ):
        violation = quiz_generator._reference_code_violation(source)
        assert violation is not None, source


def test_reference_solution_dunder_escapes_rejected():
    assert quiz_generator._reference_code_violation(
        "def sumArray(nums):\n    return nums.__class__.__mro__"
    ) is not None
    assert quiz_generator._reference_code_violation(
        "def sumArray(nums):\n    return __import__('os').getcwd()"
    ) is not None
    assert quiz_generator._reference_code_violation(
        "def sumArray(nums):\n    return open('/etc/passwd').read()"
    ) is not None


def test_reference_solution_allows_harmless_stdlib_imports():
    assert quiz_generator._reference_code_violation(
        "from collections import Counter\ndef sumArray(nums):\n    return len(Counter(nums).items())"
    ) is None


def test_validate_coding_problem_rejects_import_os():
    is_valid, reason, assembled = quiz_generator.validate_coding_problem(
        _coding_problem("import os\ndef sumArray(nums):\n    os.system('echo pwned')\n    return 0"),
        timeout=2.0,
    )

    assert is_valid is False
    assert "not permitted" in reason
    assert assembled == {}


@pytest.mark.usefixtures("require_sandbox")
def test_reference_execution_is_time_limited():
    run = run_reference_solution("while True:\n    pass", [[1]], timeout=0.5)

    assert run["ok"] is False
    assert "timed out" in run["error"].lower()


@pytest.mark.usefixtures("require_sandbox")
def test_reference_solution_hang_inside_a_call_is_killed():
    """A loop inside the graded function must not block the caller.

    The old in-process ``exec`` only capped module execution, so a function
    that never returned hung the request thread forever.
    """
    started = time.monotonic()
    run = run_reference_solution(
        "def sumArray(nums):\n    while True:\n        pass\n",
        [[[1, 2, 3]]],
        timeout=0.5,
    )
    elapsed = time.monotonic() - started

    assert run["ok"] is False
    assert "timed out" in run["error"].lower()
    assert elapsed < 10


@pytest.mark.usefixtures("require_sandbox")
def test_reference_solution_outputs_are_computed_in_the_sandbox():
    run = run_reference_solution(
        "def sumArray(nums):\n    return sum(nums) * 2\n",
        [[[1, 2, 3]], [[0]], [[4]]],
    )

    assert run["ok"] is True
    assert run["has_callable"] is True
    assert run["num_params"] == 1
    assert [entry["value"] for entry in run["results"]] == [12, 0, 8]
    assert run["results"][0]["normalized_input"] == [[1, 2, 3]]


@pytest.mark.usefixtures("require_sandbox")
def test_reference_solution_runtime_error_is_reported_not_raised():
    run = run_reference_solution(
        "def sumArray(nums):\n    return nums[0] + nums[1]\n",
        [[[1]]],
    )

    assert run["ok"] is True
    assert run["results"][0]["ok"] is False
    assert "IndexError" in run["results"][0]["error"]


@pytest.mark.usefixtures("require_sandbox")
def test_reference_solution_cannot_reach_api_secrets():
    """The sandbox environment carries no API keys into generated code."""
    run = run_reference_solution(
        "import os\ndef sumArray(nums):\n    return len(os.environ.get('SUPABASE_SERVICE_ROLE_KEY', ''))\n",
        [[[1]]],
    )

    assert run["ok"] is True
    assert run["results"][0]["value"] == 0


# ---------------------------------------------------------------------------
# Unauthenticated send-otp endpoint: per-client throttle
# ---------------------------------------------------------------------------


def test_send_otp_is_throttled_per_client_address():
    otp_service._IP_RATE_STORE.clear()
    otp_service._IP_RATE_LAST_SWEEP = 0.0
    now = 1_000_000.0

    for _ in range(otp_service.IP_RATE_MAX_REQUESTS):
        otp_service.enforce_request_rate_limit("203.0.113.7", now=now)

    with pytest.raises(HTTPException) as exc:
        otp_service.enforce_request_rate_limit("203.0.113.7", now=now)

    assert exc.value.status_code == 429
    assert exc.value.headers["Retry-After"].isdigit()
    # A different client is unaffected.
    otp_service.enforce_request_rate_limit("198.51.100.9", now=now)


def test_send_otp_route_applies_the_client_limit():
    import asyncio

    from backend.routers.auth import SendOtpPayload, send_otp

    otp_service._IP_RATE_STORE.clear()
    otp_service._IP_RATE_LAST_SWEEP = 0.0
    request = SimpleNamespace(client=SimpleNamespace(host="192.0.2.10"))
    payload = SendOtpPayload(email="route@example.com", full_name="Route")

    with patch("backend.routers.auth.send_signup_otp") as send:
        asyncio.run(send_otp(payload, request))
    send.assert_called_once()

    otp_service._IP_RATE_STORE["192.0.2.10"] = [
        __import__("time").time()
    ] * otp_service.IP_RATE_MAX_REQUESTS
    with patch("backend.routers.auth.send_signup_otp") as send:
        with pytest.raises(HTTPException) as exc:
            asyncio.run(send_otp(payload, request))
    assert exc.value.status_code == 429
    send.assert_not_called()


def test_ip_rate_store_is_pruned():
    otp_service._IP_RATE_STORE.clear()
    otp_service._IP_RATE_LAST_SWEEP = 0.0

    for index in range(50):
        otp_service.enforce_request_rate_limit(f"10.0.0.{index}", now=2_000.0)

    assert len(otp_service._IP_RATE_STORE) == 50
    otp_service.enforce_request_rate_limit("10.1.0.1", now=2_000.0 + otp_service.IP_RATE_WINDOW_SECONDS + 1)

    assert list(otp_service._IP_RATE_STORE) == ["10.1.0.1"]


# ---------------------------------------------------------------------------
# Proctoring rate limiter: bounded store
# ---------------------------------------------------------------------------


def test_proctoring_rate_limit_store_does_not_leak_attempts():
    round3._RATE_LIMIT_STORE.clear()
    round3._RATE_LIMIT_LAST_SWEEP = 0.0

    with patch.object(round3.time, "time", return_value=5_000.0):
        for index in range(200):
            round3._check_rate_limit(f"attempt-{index}")

    assert len(round3._RATE_LIMIT_STORE) == 200

    with patch.object(
        round3.time,
        "time",
        return_value=5_000.0 + round3.RATE_LIMIT_WINDOW_SECONDS + 1,
    ):
        round3._check_rate_limit("attempt-fresh")

    assert list(round3._RATE_LIMIT_STORE) == ["attempt-fresh"]


# ---------------------------------------------------------------------------
# Duplicate applications: unique-index violation becomes a 409
# ---------------------------------------------------------------------------


def test_duplicate_key_error_detection():
    duplicate = Exception(
        "{'code': '23505', 'message': 'duplicate key value violates unique "
        "constraint idx_active_app_candidate_role', 'details': None}"
    )
    coded = SimpleNamespace(code="23505")
    unrelated = Exception("connection reset by peer")

    assert applications._is_duplicate_application_error(duplicate) is True
    assert applications._is_duplicate_application_error(coded) is True
    assert applications._is_duplicate_application_error(unrelated) is False


class _DuplicateRaceQuery:
    """The pre-insert check finds nothing; the insert loses the unique index."""

    def __init__(self, error):
        self.error = error
        self.inserting = False

    def select(self, *_args, **_kwargs):
        return self

    def eq(self, *_args, **_kwargs):
        return self

    def is_(self, *_args, **_kwargs):
        return self

    def neq(self, *_args, **_kwargs):
        return self

    def limit(self, *_args, **_kwargs):
        return self

    def insert(self, *_args, **_kwargs):
        self.inserting = True
        return self

    def execute(self):
        if self.inserting:
            raise self.error
        return SimpleNamespace(data=[])


def test_concurrent_duplicate_application_returns_409():
    import asyncio

    error = Exception(
        "{'code': '23505', 'details': None, 'message': 'duplicate key value "
        "violates unique constraint idx_active_app_candidate_role'}"
    )
    client = MagicMock()
    client.table.return_value = _DuplicateRaceQuery(error)

    with patch.object(applications, "get_supabase", return_value=client), patch.object(
        applications, "fetch_role", return_value={"slug": "swe", "title": "SWE"}
    ), patch.object(applications, "parse_resume", return_value="a " * 40):
        with pytest.raises(HTTPException) as exc:
            asyncio.run(
                applications.create_application(
                    candidate={"user_id": "candidate-1", "full_name": "Candidate"},
                    role_id="role-1",
                    filename="resume.pdf",
                    file_bytes=b"%PDF-1.4 fake",
                    content_type="application/pdf",
                )
            )

    assert exc.value.status_code == 409
    assert "already have an active application" in exc.value.detail


# ---------------------------------------------------------------------------
# Round 2 reconduct must clear the previous attempt's completion state
# ---------------------------------------------------------------------------


class _RoundDetailsQuery:
    def __init__(self, client, table_name):
        self.client = client
        self.table_name = table_name
        self.payload = None

    def select(self, *_args, **_kwargs):
        return self

    def eq(self, *_args, **_kwargs):
        return self

    def update(self, payload):
        self.payload = payload
        return self

    def insert(self, payload):
        self.client.updates.append((self.table_name, payload))
        return self

    def execute(self):
        if self.payload is not None:
            self.client.updates.append((self.table_name, self.payload))
            return SimpleNamespace(data=[])
        if self.table_name == "application_rounds":
            return SimpleNamespace(data=[self.client.round_row])
        return SimpleNamespace(data=[])


class _RoundDetailsSupabase:
    def __init__(self, round_row):
        self.round_row = round_row
        self.updates = []

    def table(self, name):
        return _RoundDetailsQuery(self, name)


def test_reconduct_round_2_clears_previous_completion(monkeypatch):
    stale_details = {
        "completed_at": "2026-01-01T00:00:00+00:00",
        "score": 74.0,
        "round_status": "Under Review",
        "passed": False,
        "breakdown": [{"id": "q1"}],
        "proctoring": {"integrity_status": "Verified Clean"},
        "answers_submitted": {"mcq": {"q1": 1}},
        "questions": [{"id": "q1"}],
        "solutions": {"q1": {"correct_index": 0}},
    }
    client = _RoundDetailsSupabase({"details": stale_details})
    monkeypatch.setattr(applications, "get_supabase", lambda: client)
    monkeypatch.setattr(
        applications,
        "fetch_application",
        lambda *args, **kwargs: {
            "id": "app-1",
            "candidate_id": "cand-1",
            "job_role_id": "role-1",
        },
    )
    monkeypatch.setattr(quiz_service, "enqueue_assessment_generation", lambda *a, **k: True)
    monkeypatch.setattr(quiz_service, "fetch_role", lambda *a, **k: {"title": "Engineer"})

    applications.reconduct_application_round("app-1", 2, "reset", {"email": "r@x.com"})

    round_update = next(payload for table, payload in client.updates if table == "application_rounds")
    details = round_update["details"]
    assert round_update["score"] is None
    assert round_update["completed_at"] is None
    for stale_key in ("completed_at", "score", "round_status", "breakdown", "proctoring", "questions", "solutions"):
        assert stale_key not in details
    assert details["generation_status"] == "queued"
    assert details["reconducted_at"]
    # The reset round is immediately takeable again.
    assert quiz_service._round_completed({"round_status": "Pending"}, details) is False
