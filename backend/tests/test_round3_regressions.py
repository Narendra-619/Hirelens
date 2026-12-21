"""Regressions for Round 3 recording, outage, reconduct and response fixes."""

from datetime import datetime, timedelta, timezone
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.routers import round3
from backend.services import round3_worker


class _Query:
    def __init__(self, client, table):
        self.client = client
        self.table = table
        self.operation = "select"
        self.payload = None

    def select(self, *args, **kwargs):
        self.operation = "select"
        return self

    def eq(self, *args, **kwargs):
        return self

    def limit(self, *args, **kwargs):
        return self

    def order(self, *args, **kwargs):
        return self

    def insert(self, payload):
        self.operation = "insert"
        self.payload = payload
        return self

    def update(self, payload):
        self.operation = "update"
        self.payload = payload
        return self

    def delete(self):
        self.operation = "delete"
        return self

    def upsert(self, payload, on_conflict=None):
        self.operation = "upsert"
        self.payload = payload
        return self

    def execute(self):
        self.client.ops.append((self.table, self.operation, self.payload))
        if self.table == "hr_answers" and self.operation == "select":
            return SimpleNamespace(data=list(self.client.hr_answer_rows))
        if self.table == "application_rounds" and self.operation == "select":
            return SimpleNamespace(data=list(self.client.round_rows))
        return SimpleNamespace(data=[])


class _FakeSupabase:
    def __init__(self, hr_answer_rows=None, round_rows=None):
        self.hr_answer_rows = list(hr_answer_rows or [])
        self.round_rows = list(round_rows or [])
        self.ops = []

    def table(self, name):
        return _Query(self, name)


def _audio():
    return SimpleNamespace(file=BytesIO(b"x" * 1000), content_type="audio/webm")


def _patch_submit(
    monkeypatch,
    *,
    is_practice=False,
    upload_error=False,
    settings=None,
    stt_result=None,
    eval_result=None,
):
    round3._ANSWER_RATE_LIMIT_STORE.clear()
    attempt = {"id": "att-1", "application_id": "app-1", "status": "in_progress"}
    monkeypatch.setattr(round3, "_require_attempt_access", lambda *a, **k: dict(attempt))
    client = _FakeSupabase()
    monkeypatch.setattr(round3, "get_supabase", lambda: client)
    category = "practice" if is_practice else "behavioral"
    monkeypatch.setattr(
        round3,
        "_resolve_round3_question_for_answer",
        lambda *a, **k: ("Question prompt", category, is_practice),
    )
    monkeypatch.setattr(round3, "_find_stored_answer", lambda *a, **k: None)

    def fake_upload(path, content, content_type="audio/webm", fast=False):
        if upload_error:
            raise RuntimeError("storage unavailable")
        return path

    monkeypatch.setattr(round3, "upload_audio", fake_upload)
    merged = {}

    def fake_merge(_supabase, _app_id, qid, record):
        merged[qid] = record
        return {"answers": dict(merged)}

    monkeypatch.setattr(round3, "_merge_answer_into_details", fake_merge)
    monkeypatch.setattr(round3, "_write_hr_answer_row", lambda *a, **k: None)
    monkeypatch.setattr(round3, "_apply_answer_side_effects", lambda *a, **k: None)
    monkeypatch.setattr(round3, "_cleanup_orphaned_audio", lambda *a, **k: None)
    monkeypatch.setattr(
        round3,
        "get_settings",
        lambda: settings
        or SimpleNamespace(round3_stt_timeout_seconds=12.0, round3_stt_max_attempts=2),
    )
    if stt_result is not None:
        monkeypatch.setattr(round3, "transcribe_spoken_audio", lambda *a, **k: dict(stt_result))
    if eval_result is not None:
        monkeypatch.setattr(round3, "_evaluate_answer_with_ai", lambda *a, **k: dict(eval_result))
    return client, merged


def test_round3_stt_budget_uses_settings_and_clamps_minimums():
    settings = SimpleNamespace(round3_stt_timeout_seconds=7.5, round3_stt_max_attempts=3)
    assert round3._round3_stt_budget(settings) == (7.5, 3)
    assert round3._round3_stt_budget(settings, max_attempts=1) == (7.5, 1)

    tiny = SimpleNamespace(round3_stt_timeout_seconds=0.01, round3_stt_max_attempts=0)
    assert round3._round3_stt_budget(tiny) == (0.25, 1)


def test_practice_stt_outage_stays_queued_as_processing_not_silence(monkeypatch):
    seen = {}
    settings = SimpleNamespace(
        round3_stt_timeout_seconds=7.5,
        round3_stt_max_attempts=3,
        round3_practice_check_timeout_seconds=8.0,
    )
    _client, merged = _patch_submit(
        monkeypatch,
        is_practice=True,
        settings=settings,
    )

    def capture_stt(*args, **kwargs):
        seen.update(kwargs)
        return {
            "status": "error",
            "reason_code": "stt_unavailable",
            "reason": "Speech provider timed out.",
            "audible": False,
            "word_count": 0,
            "transcript": "",
            "duration_sec": 1.0,
        }

    monkeypatch.setattr(round3, "transcribe_spoken_audio", capture_stt)

    result = round3.submit_hr_answer(
        "att-1",
        question_id="q0",
        duration_sec=30.0,
        audio=_audio(),
        user={"id": "candidate-1", "role": "candidate"},
    )

    # The practice check is a single bounded inline STT attempt. On an outage
    # the clip is already durable as "received" for the background worker and
    # the response presents it as processing so the candidate can continue.
    assert seen["timeout"] == 8.0
    assert seen["max_attempts"] == 1
    assert result["status"] == "accepted"
    evaluation = result["evaluation"]
    assert evaluation["evaluation_status"] == "processing"
    assert evaluation["is_practice"] is True
    assert evaluation["recording_saved"] is True
    # An outage is not a silent clip: the saved recording stays queued for the
    # worker and must not be treated as final or auto-re-recorded as silence.
    assert merged["q0"]["is_practice"] is True
    assert merged["q0"]["evaluation_status"] == "received"
    assert round3._stored_answer_is_final(merged["q0"], is_practice=True) is False


def test_practice_silence_is_no_speech_and_re_recordable(monkeypatch):
    _client, merged = _patch_submit(
        monkeypatch,
        is_practice=True,
        stt_result={
            "status": "ok",
            "audible": False,
            "word_count": 0,
            "transcript": "",
            "reason_code": "",
            "duration_sec": 1.0,
        },
    )

    result = round3.submit_hr_answer(
        "att-1",
        question_id="q0",
        duration_sec=30.0,
        audio=_audio(),
        user={"id": "candidate-1", "role": "candidate"},
    )

    assert result["evaluation"]["evaluation_status"] == "no_speech"
    assert result["evaluation"]["reason_code"] == "no_speech"
    assert result["evaluation"]["is_practice"] is True
    assert round3._stored_answer_is_final(merged["q0"], is_practice=True) is False


def test_scored_outage_with_saved_audio_becomes_manual_review(monkeypatch):
    client, merged = _patch_submit(
        monkeypatch,
        is_practice=False,
        eval_result={
            "transcript": "I described a production incident.",
            "audible": True,
            "evidence_quotes": [],
            "evidence_quotes_dropped": 0,
            "scores": {},
            "delivery_metrics": {},
            "ai_reasoning": "",
            "strengths": [],
            "improvements": [],
            "injection_attempt": False,
            "needs_human_review": False,
            "evaluation_status": "unavailable",
            "reason_code": "evaluator_unavailable",
            "retryable": True,
        },
    )

    result = round3.submit_hr_answer(
        "att-1",
        question_id="q1",
        duration_sec=30.0,
        audio=_audio(),
        user={"id": "candidate-1", "role": "candidate"},
    )

    # Ingest is fast and queues the clip for the background worker.
    assert result["status"] == "accepted"
    assert result["evaluation"]["evaluation_status"] == "received"
    assert result["evaluation"]["recording_saved"] is True
    assert merged["q1"]["evaluation_status"] == "received"
    assert round3._stored_answer_is_final(merged["q1"], is_practice=False) is False

    # The worker turns a persistent server-side failure on a saved recording
    # into a terminal manual-review answer instead of looping forever.
    monkeypatch.setattr(round3, "download_audio", lambda _path: b"x" * 1000)
    outcome, eval_result = round3_worker.evaluate_answer_record(client, merged["q1"])
    assert outcome == "done"
    assert eval_result["evaluation_status"] == "manual_review"
    assert eval_result["needs_human_review"] is True
    assert eval_result["retryable"] is False
    assert "evaluator_unavailable" in eval_result["review_reasons"]
    completed_record = round3._apply_eval_to_record(merged["q1"], eval_result)
    assert round3._answer_needs_manual_review(completed_record) is True
    # Best-effort browser retries must return the saved manual-review answer.
    assert round3._stored_answer_is_final(completed_record, is_practice=False) is True


def test_scored_outage_without_saved_audio_is_not_manual_review(monkeypatch):
    _client, merged = _patch_submit(
        monkeypatch,
        is_practice=False,
        upload_error=True,
    )

    # Storage failure now returns 503 instead of fabricating an emergency
    # record, so the browser's durable queue retries the exact same clip.
    with pytest.raises(HTTPException) as exc_info:
        round3.submit_hr_answer(
            "att-1",
            question_id="q1",
            duration_sec=30.0,
            audio=_audio(),
            user={"id": "candidate-1", "role": "candidate"},
        )

    assert exc_info.value.status_code == 503
    assert merged == {}


def test_load_attempt_answers_ignores_hr_rows_from_before_reconduct():
    reconducted_at = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    old_ts = (reconducted_at - timedelta(minutes=5)).isoformat()
    new_ts = (reconducted_at + timedelta(minutes=5)).isoformat()
    client = _FakeSupabase(
        hr_answer_rows=[
            {
                "attempt_id": "att-1",
                "question_id": "q1",
                "transcript": "old attempt answer",
                "scores": {"overall": 91.0},
                "submitted_at": old_ts,
                "audio_storage_path": "att-1/audio/q1.webm",
            },
            {
                "attempt_id": "att-1",
                "question_id": "q2",
                "transcript": "new attempt answer",
                "scores": {"overall": 80.0},
                "submitted_at": new_ts,
                "audio_storage_path": "att-1/audio/q2.webm",
            },
            {
                "attempt_id": "att-1",
                "question_id": "q_not_served",
                "transcript": "unrelated answer",
                "scores": {"overall": 70.0},
                "submitted_at": new_ts,
                "audio_storage_path": "att-1/audio/q_not_served.webm",
            },
        ]
    )
    details = {
        "reconducted_at": reconducted_at.isoformat(),
        "served_questions": [
            {"id": "q1", "category": "behavioral", "prompt": "Q1", "is_practice": False},
            {"id": "q2", "category": "behavioral", "prompt": "Q2", "is_practice": False},
        ],
        "answers": {},
    }

    _details, answers = round3._load_attempt_answers(
        client, "att-1", "app-1", details=details
    )

    assert "q1" not in answers
    assert "q_not_served" not in answers
    assert answers["q2"]["transcript"] == "new attempt answer"
    assert answers["q2"]["question_category"] == "behavioral"


def test_load_attempt_answers_returns_nothing_between_reconduct_and_new_start():
    reconducted_at = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    client = _FakeSupabase(
        hr_answer_rows=[
            {
                "attempt_id": "app-1",
                "question_id": "q0",
                "transcript": "archived practice answer",
                "scores": {},
                "submitted_at": (reconducted_at + timedelta(minutes=1)).isoformat(),
                "audio_storage_path": "app-1/audio/q0.webm",
            }
        ]
    )
    details = {
        "reconducted_at": reconducted_at.isoformat(),
        "answers": {},
    }

    _details, answers = round3._load_attempt_answers(
        client, "app-1", "app-1", details=details
    )

    assert answers == {}


def test_stored_answer_response_normalizes_legacy_practice_and_missing_score():
    practice = {
        "question_id": "q0",
        "question_prompt": "Practice",
        "transcript": "I am testing my microphone.",
        "audible": True,
        "scores": {},
        "audio_storage_path": "att-1/audio/q0.webm",
    }
    response = round3._stored_answer_response(practice)
    assert response["duplicate"] is True
    assert "audio_url" not in response
    assert response["evaluation"]["evaluation_status"] == "practice"
    assert response["evaluation"]["is_practice"] is True
    assert response["evaluation"]["recording_saved"] is True

    missing_score = {
        "question_id": "q1",
        "question_prompt": "Intro",
        "question_category": "intro",
        "transcript": "A saved answer without a score.",
        "audible": True,
        "evaluation_status": "completed",
        "scores": {},
        "audio_storage_path": "att-1/audio/q1.webm",
    }
    response = round3._stored_answer_response(missing_score)
    assert response["evaluation"]["evaluation_status"] == "manual_review"
    assert response["evaluation"]["recording_saved"] is True
    assert response["evaluation"]["needs_human_review"] is True


def test_get_attempt_answers_returns_normalized_legacy_rows(monkeypatch):
    submitted_at = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc).isoformat()
    client = _FakeSupabase(
        round_rows=[
            {
                "details": {
                    "served_questions": [
                        {"id": "q0", "category": "practice", "prompt": "Practice"},
                        {"id": "q1", "category": "intro", "prompt": "Intro"},
                    ],
                    "answers": {},
                }
            }
        ],
        hr_answer_rows=[
            {
                "attempt_id": "att-1",
                "question_id": "q0",
                "transcript": "I am ready for the interview.",
                "scores": {},
                "submitted_at": submitted_at,
                "audio_storage_path": "att-1/audio/q0.webm",
            },
            {
                "attempt_id": "att-1",
                "question_id": "q1",
                "transcript": "A saved answer without its score.",
                "scores": {},
                "evaluation_status": "completed",
                "submitted_at": submitted_at,
                "audio_storage_path": "att-1/audio/q1.webm",
            },
        ],
    )
    monkeypatch.setattr(round3, "get_supabase", lambda: client)
    monkeypatch.setattr(
        round3,
        "_require_attempt_access",
        lambda *a, **k: {
            "id": "att-1",
            "application_id": "app-1",
            "status": "in_progress",
        },
    )
    monkeypatch.setattr(round3, "_backfill_hr_answers", lambda *a, **k: None)
    monkeypatch.setattr(
        round3,
        "_reconcile_processing_answers",
        lambda _supabase, _attempt, _app, details, **kwargs: details,
    )
    monkeypatch.setattr(
        round3, "create_signed_audio_url", lambda path: f"https://signed/{path}"
    )

    rows = round3.get_attempt_answers(
        "att-1", user={"id": "candidate-1", "role": "candidate"}
    )
    by_id = {row["question_id"]: row for row in rows}

    assert by_id["q0"]["is_practice"] is True
    assert by_id["q0"]["question_category"] == "practice"
    assert by_id["q0"]["evaluation_status"] == "practice"
    assert by_id["q1"]["is_practice"] is False
    assert by_id["q1"]["evaluation_status"] == "manual_review"
    assert by_id["q1"]["needs_human_review"] is True
    assert by_id["q1"]["audio_url"] == "https://signed/att-1/audio/q1.webm"


class _ReconductQuery:
    def __init__(self, client, table):
        self.client = client
        self.table = table
        self.operation = "select"
        self.payload = None
        self.filters = {}

    def select(self, *args, **kwargs):
        self.operation = "select"
        return self

    def eq(self, column, value):
        self.filters[column] = value
        return self

    def update(self, payload):
        self.operation = "update"
        self.payload = payload
        return self

    def insert(self, payload):
        self.operation = "insert"
        self.payload = payload
        return self

    def delete(self):
        self.operation = "delete"
        return self

    def execute(self):
        self.client.ops.append(
            (self.operation, self.table, self.payload, dict(self.filters))
        )
        if self.operation == "select" and self.table == "application_rounds":
            return SimpleNamespace(data=list(self.client.round_rows))
        if self.operation == "select" and self.table == "hr_attempts":
            return SimpleNamespace(data=list(self.client.hr_attempt_rows))
        return SimpleNamespace(data=[])


class _ReconductSupabase:
    def __init__(self, round_rows, hr_attempt_rows=None):
        self.round_rows = list(round_rows)
        self.hr_attempt_rows = list(hr_attempt_rows or [])
        self.ops = []

    def table(self, name):
        return _ReconductQuery(self, name)


def test_reconduct_round3_cleans_up_hr_answers_for_archived_attempts(monkeypatch):
    from backend.services import applications as apps

    details = {
        "answers": {"q1": {"scores": {"overall": 70.0}}},
        "served_questions": [{"id": "q1", "category": "intro", "prompt": "Intro"}],
        "overall_score": 70.0,
        "reconduct_count": 0,
    }
    application = {
        "id": "app-1",
        "candidate_id": "cand-1",
        "job_role_id": "role-1",
        "decision_status": "Shortlisted",
        "current_stage": "Interview",
        "current_round_number": 3,
        "overall_score": 80.0,
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    client = _ReconductSupabase(
        round_rows=[{"score": 70.0, "details": details}],
        hr_attempt_rows=[{"id": "att-old-1"}, {"id": "att-old-2"}],
    )
    monkeypatch.setattr(apps, "fetch_application", lambda application_id: application)
    monkeypatch.setattr(apps, "get_supabase", lambda: client)
    monkeypatch.setattr(apps, "invalidate_application_list_cache", lambda: None)

    result = apps.reconduct_application_round(
        "app-1", 3, "Candidate microphone failed", {"user_id": "rec-1", "email": "rec@example.com"}
    )

    assert result["status"] == "success"
    deleted_attempts = {
        filters.get("attempt_id")
        for operation, table, _payload, filters in client.ops
        if operation == "delete" and table == "hr_answers"
    }
    assert deleted_attempts == {"app-1", "att-old-1", "att-old-2"}
    assert any(
        operation == "update"
        and table == "hr_attempts"
        and payload == {"status": "abandoned"}
        for operation, table, payload, _filters in client.ops
    )
    round_update = next(
        payload
        for operation, table, payload, _filters in client.ops
        if operation == "update" and table == "application_rounds"
    )
    assert round_update["details"]["answers"] == {}
    assert round_update["details"]["reconducted_at"]
