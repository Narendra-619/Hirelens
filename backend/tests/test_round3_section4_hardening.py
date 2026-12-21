"""Regressions for Round 3 Section 4 hardening fixes.

Covers:
- Live DB question edits and is_active checks taking precedence over the static bank
- Safari audio/mp4 extension preservation
- Orphaned audio cleanup on re-record/retry
- Answer upload rate limiting
- Stripping AI reasoning from candidate answer upload responses
- Durable processing-state reconciliation
- Authoritative Round 3 score precedence over stale hr_attempts.overall_score
"""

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
        self.filters = {}

    def select(self, *args, **kwargs):
        self.operation = "select"
        return self

    def eq(self, column, value):
        self.filters[column] = value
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

    def upsert(self, payload, on_conflict=None):
        self.operation = "upsert"
        self.payload = payload
        return self

    def execute(self):
        self.client.ops.append((self.table, self.operation, self.payload, dict(self.filters)))
        if self.table == "hr_questions":
            return SimpleNamespace(data=list(self.client.hr_question_rows))
        if self.table == "hr_answers":
            if self.operation == "select":
                return SimpleNamespace(data=list(self.client.hr_answer_rows))
            if self.operation in {"insert", "upsert"}:
                rows = self.payload if isinstance(self.payload, list) else [self.payload]
                self.client.saved_hr_rows.extend(rows)
                return SimpleNamespace(data=rows)
        if self.table == "application_rounds":
            if self.operation == "select":
                return SimpleNamespace(data=list(self.client.round_rows))
            return SimpleNamespace(data=[])
        return SimpleNamespace(data=[])


class _FakeSupabase:
    def __init__(self, *, hr_question_rows=None, round_rows=None, hr_answer_rows=None):
        self.ops = []
        self.hr_question_rows = hr_question_rows or []
        self.round_rows = round_rows or []
        self.hr_answer_rows = hr_answer_rows or []
        self.saved_hr_rows = []
        self.rpc_calls = []

    def table(self, table):
        return _Query(self, table)

    def rpc(self, name, params):
        self.rpc_calls.append((name, params))
        return SimpleNamespace(execute=lambda: SimpleNamespace(data={"answers": {params["p_question_id"]: params["p_answer"]}}))


def _eval_ok():
    return {
        "transcript": "I led the migration and cut latency by half.",
        "audible": True,
        "evidence_quotes": ["cut latency by half"],
        "evidence_quotes_dropped": 0,
        "scores": {"relevance": 85.0, "clarity": 85.0, "behavioral": 85.0, "overall": 85.0},
        "delivery_metrics": {"duration_sec": 30.0, "word_count": 9},
        "ai_reasoning": "Internal rubric notes for recruiter eyes only.",
        "strengths": ["Quantified impact"],
        "improvements": ["Mention team coordination"],
        "evaluation_status": "completed",
        "needs_human_review": False,
        "review_reasons": [],
        "reason_code": "",
        "retryable": False,
        "injection_attempt": False,
    }


def _patch_submit_env(monkeypatch, client, *, stored_answer=None):
    round3._ANSWER_RATE_LIMIT_STORE.clear()
    monkeypatch.setattr(
        round3,
        "_require_attempt_access",
        lambda *_args, **_kwargs: {
            "id": "att-1",
            "application_id": "app-1",
            "status": "in_progress",
        },
    )
    monkeypatch.setattr(round3, "get_supabase", lambda: client)
    monkeypatch.setattr(round3, "_find_stored_answer", lambda *_args, **_kwargs: stored_answer)
    uploaded = []

    def fake_upload(path, _bytes, content_type="audio/webm", fast=False):
        uploaded.append((path, content_type))
        return path

    monkeypatch.setattr(round3, "upload_audio", fake_upload)
    return uploaded


def test_db_question_edit_overrides_static_bank(monkeypatch):
    client = _FakeSupabase(
        hr_question_rows=[
            {
                "id": "q1_4",
                "prompt": "Edited prompt from database.",
                "category": "culture",
                "is_active": True,
            }
        ]
    )
    _patch_submit_env(monkeypatch, client)
    seen_eval = []

    def fake_eval(_bytes, _mime, prompt, category, _dur):
        seen_eval.append((prompt, category))
        return _eval_ok()

    monkeypatch.setattr(round3, "_evaluate_answer_with_ai", fake_eval)

    round3.submit_hr_answer(
        "att-1",
        question_id="q1_4",
        duration_sec=30.0,
        audio=SimpleNamespace(file=BytesIO(b"x" * 1000), content_type="audio/webm"),
        user={"id": "cand-1", "role": "candidate"},
    )

    # Ingest stores the live DB prompt/category on the queued record so the
    # background worker evaluates the edited question after the request ends.
    stored = client.rpc_calls[-1][1]["p_answer"]
    assert stored["question_prompt"] == "Edited prompt from database."
    assert stored["question_category"] == "culture"
    assert seen_eval == []

    monkeypatch.setattr(round3, "download_audio", lambda _path: b"x" * 2000)
    outcome, eval_result = round3_worker.evaluate_answer_record(client, stored)
    assert outcome == "done"
    assert eval_result["evaluation_status"] == "completed"
    assert seen_eval == [("Edited prompt from database.", "culture")]


def test_inactive_standard_question_in_db_is_rejected(monkeypatch):
    client = _FakeSupabase(
        hr_question_rows=[
            {
                "id": "q1_4",
                "prompt": "Deactivated standard question",
                "category": "intro",
                "is_active": False,
            }
        ]
    )
    _patch_submit_env(monkeypatch, client)

    with pytest.raises(HTTPException) as exc_info:
        round3.submit_hr_answer(
            "att-1",
            question_id="q1_4",
            duration_sec=30.0,
            audio=SimpleNamespace(file=BytesIO(b"x" * 1000), content_type="audio/webm"),
            user={"id": "cand-1", "role": "candidate"},
        )

    assert exc_info.value.status_code == 422


def test_answer_upload_uses_mp4_extension_for_safari_audio(monkeypatch):
    client = _FakeSupabase()
    uploaded = _patch_submit_env(monkeypatch, client)
    monkeypatch.setattr(round3, "_evaluate_answer_with_ai", lambda *_a, **_k: _eval_ok())

    round3.submit_hr_answer(
        "att-1",
        question_id="q1",
        duration_sec=30.0,
        audio=SimpleNamespace(file=BytesIO(b"x" * 1000), content_type="audio/mp4", filename="ans.mp4"),
        user={"id": "cand-1", "role": "candidate"},
    )

    assert uploaded
    assert uploaded[0][0].endswith(".mp4")
    assert uploaded[0][1] == "audio/mp4"


def test_answer_reupload_cleans_up_orphaned_audio(monkeypatch):
    prior = {
        "question_id": "q1",
        "evaluation_status": "no_speech",
        "audible": False,
        "transcript": "",
        "scores": {},
        "audio_storage_path": "att-1/audio/q1_old.webm",
    }
    client = _FakeSupabase()
    _patch_submit_env(monkeypatch, client, stored_answer=prior)
    monkeypatch.setattr(round3, "_evaluate_answer_with_ai", lambda *_a, **_k: _eval_ok())
    deleted = []
    monkeypatch.setattr(round3, "delete_media_file", lambda path: deleted.append(path) or True)

    round3.submit_hr_answer(
        "att-1",
        question_id="q1",
        duration_sec=30.0,
        audio=SimpleNamespace(file=BytesIO(b"x" * 1000), content_type="audio/webm"),
        user={"id": "cand-1", "role": "candidate"},
    )

    assert deleted == ["att-1/audio/q1_old.webm"]


def test_answer_upload_rate_limit_blocks_excessive_uploads(monkeypatch):
    client = _FakeSupabase()
    _patch_submit_env(monkeypatch, client)
    round3._ANSWER_RATE_LIMIT_STORE["att-rate"] = [round3.time.time()] * round3.MAX_ANSWER_UPLOADS_PER_MINUTE

    with pytest.raises(HTTPException) as exc_info:
        round3.submit_hr_answer(
            "att-rate",
            question_id="q1",
            duration_sec=30.0,
            audio=SimpleNamespace(file=BytesIO(b"x" * 1000), content_type="audio/webm"),
            user={"id": "cand-1", "role": "candidate"},
        )

    assert exc_info.value.status_code == 429


def test_answer_response_strips_ai_reasoning_while_persisting_it(monkeypatch):
    client = _FakeSupabase()
    _patch_submit_env(monkeypatch, client)
    monkeypatch.setattr(round3, "_evaluate_answer_with_ai", lambda *_a, **_k: _eval_ok())

    res = round3.submit_hr_answer(
        "att-1",
        question_id="q1",
        duration_sec=30.0,
        audio=SimpleNamespace(file=BytesIO(b"x" * 1000), content_type="audio/webm"),
        user={"id": "cand-1", "role": "candidate"},
    )

    ev = res["evaluation"]
    assert ev["evaluation_status"] == "received"
    assert ev["scores"] == {}
    assert ev["transcript"] == ""
    for hidden in ("ai_reasoning", "strengths", "improvements", "evidence_quotes"):
        assert hidden not in ev

    # Ingest does not wait for or persist evaluation output.
    stored = client.rpc_calls[-1][1]["p_answer"]
    assert stored["evaluation_status"] == "received"
    assert "ai_reasoning" not in stored

    # The worker evaluates the stored record and keeps the full recruiter
    # reasoning in the authoritative details record and hr_answers row.
    monkeypatch.setattr(round3, "download_audio", lambda _path: b"x" * 2000)
    outcome, eval_result = round3_worker.evaluate_answer_record(client, stored)
    assert outcome == "done"
    assert eval_result["ai_reasoning"] == "Internal rubric notes for recruiter eyes only."
    completed = round3._apply_eval_to_record(stored, eval_result)
    assert completed["ai_reasoning"] == "Internal rubric notes for recruiter eyes only."
    assert completed["scores"]["overall"] == 85.0
    hr_row = round3._hr_answer_row_from_record("att-1", "q1", completed)
    assert hr_row["ai_reasoning"] == "Internal rubric notes for recruiter eyes only."


def test_processing_answer_reconciliation_evaluates_from_stored_audio(monkeypatch):
    stale_time = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    details = {
        "answers": {
            "q2": {
                "question_id": "q2",
                "question_prompt": "Behavioral prompt",
                "question_category": "behavioral",
                "is_practice": False,
                "evaluation_status": "processing",
                "audio_storage_path": "att-1/audio/q2_123.mp4",
                "audio_duration_sec": 35.0,
                "processing_started_at": stale_time,
            }
        }
    }
    client = _FakeSupabase()
    monkeypatch.setattr(round3, "download_audio", lambda _path: b"x" * 2000)
    monkeypatch.setattr(round3, "_evaluate_answer_with_ai", lambda *_a, **_k: _eval_ok())

    updated = round3._reconcile_processing_answers(
        client, "att-1", "app-1", details, min_age_seconds=90.0
    )

    assert updated["answers"]["q2"]["evaluation_status"] == "completed"
    assert updated["answers"]["q2"]["scores"]["overall"] == 85.0
    assert client.saved_hr_rows
    assert client.rpc_calls


def test_merge_round3_state_prefers_authoritative_round_score():
    client = _FakeSupabase(
        round_rows=[
            {
                "completed_at": "2026-12-06T10:00:00+00:00",
                "round_status": "Under Review",
                "score": 88.5,
                "details": {},
            }
        ]
    )
    attempt = {"id": "att-1", "application_id": "app-1", "status": "in_progress", "overall_score": 70.0}

    merged = round3._merge_round3_state(client, attempt)

    assert merged["status"] == "completed"
    assert merged["overall_score"] == 88.5
