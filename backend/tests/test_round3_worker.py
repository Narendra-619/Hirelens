"""Background worker and durable answer queue regressions for Round 3.

Ingest stores the clip once and returns ``202 Accepted`` with the answer record
queued as ``received``. The worker owns leases, retries, terminal review states
and final submission once every queued answer finishes. These tests lock that
contract: idempotent retries, supersede safety, lease expiry, retry caps,
practice silence flagging, and processing-state reads.
"""

import asyncio
import copy
from datetime import datetime, timedelta, timezone
from io import BytesIO
from types import SimpleNamespace

import pytest

from backend.routers import round3
from backend.routers.round3 import AttemptSubmitPayload, submit_hr_answer, submit_hr_attempt
from backend.services import round3_worker

ATTEMPT_ID = "att-1"
APPLICATION_ID = "app-1"
SCORED_CATEGORIES = ("intro", "behavioral", "situational", "culture", "goals")


def _settings(**overrides):
    values = {
        "round3_eval_lease_seconds": 180.0,
        "round3_eval_max_attempts": 3,
        "round3_worker_batch_size": 10,
        "round3_worker_concurrency": 2,
        "round3_worker_poll_seconds": 0.25,
        "round3_stt_timeout_seconds": 2.0,
        "round3_stt_max_attempts": 1,
        "round3_practice_check_timeout_seconds": 8.0,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _served_questions():
    questions = [
        {
            "id": "q0",
            "category": "practice",
            "prompt": "Practice question",
            "default_duration_sec": 60,
            "order_index": 0,
            "is_practice": True,
        }
    ]
    for index, category in enumerate(SCORED_CATEGORIES, start=1):
        questions.append(
            {
                "id": f"q{index}",
                "category": category,
                "prompt": f"{category} question",
                "default_duration_sec": 90,
                "order_index": index,
                "is_practice": False,
            }
        )
    return questions


def _scored_answer(qid, *, category="behavioral", status="completed", score=80.0):
    answer = {
        "attempt_id": ATTEMPT_ID,
        "question_id": qid,
        "question_prompt": f"{category} question",
        "question_category": category,
        "is_practice": False,
        "evaluation_status": status,
        "audio_storage_path": f"{ATTEMPT_ID}/audio/{qid}_1.webm",
        "audio_duration_sec": 40.0,
        "client_answer_id": f"cap-{qid}",
        "submitted_at": "2026-12-21T10:00:00+00:00",
        "evaluation_attempts": 0,
    }
    if status == "completed":
        answer.update(
            {
                "transcript": f"I answered {qid} with evidence.",
                "audible": True,
                "scores": {"overall": score},
                "delivery_metrics": {"word_count": 12},
            }
        )
    return answer


def _practice_answer(*, status="received"):
    return {
        "attempt_id": ATTEMPT_ID,
        "question_id": "q0",
        "question_prompt": "Practice question",
        "question_category": "practice",
        "is_practice": True,
        "evaluation_status": status,
        "audio_storage_path": f"{ATTEMPT_ID}/audio/q0_1.webm",
        "audio_duration_sec": 20.0,
        "client_answer_id": "cap-q0",
        "submitted_at": "2026-12-21T10:00:00+00:00",
        "evaluation_attempts": 0,
    }


def _full_answers(**overrides):
    answers = {
        "q0": _practice_answer(status="practice"),
    }
    for index, category in enumerate(SCORED_CATEGORIES, start=1):
        qid = f"q{index}"
        answers[qid] = _scored_answer(qid, category=category)
    answers.update(overrides)
    return answers


class _FakeQuery:
    def __init__(self, client, table):
        self.client = client
        self.table = table
        self.operation = "select"
        self.payload = None
        self.on_conflict = None
        self.filters = []
        self.limit_n = None

    def select(self, *args, **kwargs):
        self.operation = "select"
        return self

    def eq(self, column, value):
        self.filters.append((column, value))
        return self

    def limit(self, value):
        self.limit_n = value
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
        self.on_conflict = on_conflict
        return self

    def _matching(self):
        rows = self.client.tables.setdefault(self.table, [])
        return [
            row
            for row in rows
            if all(row.get(column) == value for column, value in self.filters)
        ]

    def execute(self):
        rows = self.client.tables.setdefault(self.table, [])
        if self.operation == "select":
            matched = self._matching()
            if self.limit_n is not None:
                matched = matched[: self.limit_n]
            return SimpleNamespace(data=copy.deepcopy(matched))
        if self.operation == "update":
            matched = self._matching()
            for row in matched:
                row.update(copy.deepcopy(self.payload))
            return SimpleNamespace(data=copy.deepcopy(matched))
        if self.operation == "insert":
            items = (
                self.payload if isinstance(self.payload, list) else [self.payload]
            )
            for item in items:
                rows.append(copy.deepcopy(item))
            return SimpleNamespace(data=copy.deepcopy(items))
        if self.operation == "upsert":
            items = (
                self.payload if isinstance(self.payload, list) else [self.payload]
            )
            saved = []
            for item in items:
                existing = None
                if self.on_conflict:
                    keys = [
                        key.strip() for key in self.on_conflict.split(",") if key.strip()
                    ]
                    existing = next(
                        (
                            row
                            for row in rows
                            if all(row.get(key) == item.get(key) for key in keys)
                        ),
                        None,
                    )
                if existing is not None:
                    existing.update(copy.deepcopy(item))
                    saved.append(existing)
                else:
                    copied = copy.deepcopy(item)
                    rows.append(copied)
                    saved.append(copied)
            return SimpleNamespace(data=copy.deepcopy(saved))
        return SimpleNamespace(data=[])


class _FakeStorage:
    def from_(self, bucket):
        return SimpleNamespace(list=lambda *a, **k: [])


class FakeWorkerSupabase:
    def __init__(
        self,
        *,
        details=None,
        round_status="Under Review",
        score=None,
        completed_at="2026-12-21T10:05:00+00:00",
        attempts=None,
        hr_rows=None,
        rpc_unavailable=False,
    ):
        if details is None:
            details = {
                "answers": _full_answers(),
                "served_questions": _served_questions(),
                "evaluation_status": "completed",
                "completed_at": completed_at,
            }
        self.tables = {
            "application_rounds": [
                {
                    "application_id": APPLICATION_ID,
                    "round_number": 3,
                    "round_type": "HR Interview",
                    "round_status": round_status,
                    "score": score,
                    "completed_at": completed_at,
                    "details": details,
                }
            ],
            "hr_attempts": list(
                attempts
                if attempts is not None
                else [
                    {
                        "id": ATTEMPT_ID,
                        "application_id": APPLICATION_ID,
                        "status": "completed",
                        "completed_at": completed_at,
                        "overall_score": score,
                        "ai_recommendation": "Hold",
                    }
                ]
            ),
            "hr_answers": list(hr_rows or []),
            "applications": [
                {"id": APPLICATION_ID, "current_stage": "Interview"}
            ],
            "proctor_events": [],
            "media": [],
        }
        self.rpc_calls = []
        self.rpc_unavailable = rpc_unavailable
        self.storage = _FakeStorage()

    def table(self, name):
        return _FakeQuery(self, name)

    def round_row(self):
        return self.tables["application_rounds"][0]

    def details(self):
        return self.round_row()["details"]

    def answer(self, qid):
        return self.details()["answers"][qid]

    def attempt_row(self):
        return self.tables["hr_attempts"][0]

    def rpc(self, name, params):
        if self.rpc_unavailable:
            raise RuntimeError(
                "PGRST202 Could not find the function public.round3_merge_answer"
            )
        assert name == "round3_merge_answer"
        self.rpc_calls.append((name, copy.deepcopy(params)))
        row = self.round_row()
        details = row.get("details") or {}
        answers = details.get("answers")
        if not isinstance(answers, dict):
            answers = {}
        answers[params["p_question_id"]] = copy.deepcopy(params["p_answer"])
        details["answers"] = answers
        row["details"] = details
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=copy.deepcopy(details)))


def _audio():
    return SimpleNamespace(file=BytesIO(b"x" * 1000), content_type="audio/webm")


def _eval_result(overall=90.0):
    return {
        "transcript": "A structured answer with evidence.",
        "audible": True,
        "evidence_quotes": [],
        "evidence_quotes_dropped": 0,
        "scores": {"overall": overall},
        "delivery_metrics": {"duration_sec": 40.0, "word_count": 7},
        "ai_reasoning": "Clear and relevant.",
        "strengths": ["Structured response"],
        "improvements": [],
        "evaluation_status": "completed",
        "needs_human_review": False,
        "review_reasons": [],
        "reason_code": "",
        "retryable": False,
        "injection_attempt": False,
    }


def _stt_no_speech():
    return {
        "status": "ok",
        "audible": False,
        "word_count": 0,
        "transcript": "",
        "reason_code": "no_speech",
        "reason": "No speech was detected in this recording.",
        "duration_sec": 20.0,
    }


def _stt_unavailable():
    return {
        "status": "unavailable",
        "audible": False,
        "word_count": 0,
        "transcript": "",
        "reason_code": "stt_unavailable",
        "reason": "Speech provider unavailable.",
        "duration_sec": 20.0,
    }


def _patch_ingest(monkeypatch, client):
    round3._ANSWER_RATE_LIMIT_STORE.clear()
    uploads = []

    def fake_upload(path, content, content_type="audio/webm", fast=False):
        assert fast is True
        uploads.append(path)
        return path

    monkeypatch.setattr(
        round3,
        "_require_attempt_access",
        lambda *a, **k: {
            "id": ATTEMPT_ID,
            "application_id": APPLICATION_ID,
            "status": "in_progress",
        },
    )
    monkeypatch.setattr(round3, "get_supabase", lambda: client)
    monkeypatch.setattr(
        round3,
        "_resolve_round3_question_for_answer",
        lambda _supabase, qid: (
            ("Practice question", "practice", True)
            if qid == "q0"
            else (f"Prompt for {qid}", "behavioral", False)
        ),
    )
    monkeypatch.setattr(round3, "upload_audio", fake_upload)
    monkeypatch.setattr(round3, "delete_media_file", lambda *a, **k: None)
    return uploads


def _run_submit(monkeypatch, client):
    monkeypatch.setattr(
        round3,
        "_require_attempt_access",
        lambda *a, **k: {
            "id": ATTEMPT_ID,
            "application_id": APPLICATION_ID,
            "status": "in_progress",
        },
    )
    monkeypatch.setattr(round3, "get_supabase", lambda: client)
    monkeypatch.setattr(round3, "_load_proctor_events", lambda *a, **k: [])
    return asyncio.run(
        submit_hr_attempt(
            ATTEMPT_ID,
            AttemptSubmitPayload(),
            {"id": "candidate-1", "role": "candidate"},
        )
    )


def _run_report(monkeypatch, client):
    monkeypatch.setattr(
        round3,
        "_require_application_access",
        lambda *a, **k: {"id": APPLICATION_ID, "job_roles": [{"title": "Engineer"}]},
    )
    monkeypatch.setattr(round3, "get_supabase", lambda: client)
    monkeypatch.setattr(round3, "create_signed_audio_urls", lambda *a, **k: {})
    monkeypatch.setattr(round3, "create_signed_snapshot_urls", lambda *a, **k: {})
    monkeypatch.setattr(round3, "create_signed_audio_url", lambda *a, **k: "")
    return round3.get_hr_application_report(
        APPLICATION_ID, {"id": "recruiter-1", "role": "recruiter"}
    )


# ---------------------------------------------------------------------------
# Ingest idempotency and supersede
# ---------------------------------------------------------------------------


def test_same_client_answer_id_returns_stored_state_without_reupload(monkeypatch):
    client = FakeWorkerSupabase(details={"answers": {}, "served_questions": []})
    uploads = _patch_ingest(monkeypatch, client)
    user = {"id": "candidate-1", "role": "candidate"}

    first = submit_hr_answer(
        ATTEMPT_ID,
        question_id="q1",
        duration_sec=30.0,
        client_answer_id="cap-1",
        audio=_audio(),
        user=user,
    )
    assert first["status"] == "accepted"
    assert first["client_answer_id"] == "cap-1"
    assert first["duplicate"] is False
    assert first["evaluation"]["evaluation_status"] == "received"
    assert len(uploads) == 1
    stored_path = client.answer("q1")["audio_storage_path"]

    retry = submit_hr_answer(
        ATTEMPT_ID,
        question_id="q1",
        duration_sec=30.0,
        client_answer_id="cap-1",
        audio=_audio(),
        user=user,
    )
    assert retry["status"] == "ok"
    assert retry["duplicate"] is True
    assert retry["client_answer_id"] == "cap-1"
    assert retry["evaluation"]["evaluation_status"] == "received"
    assert len(uploads) == 1
    assert client.answer("q1")["audio_storage_path"] == stored_path

    # A re-record sends a new client_answer_id and supersedes the queued clip.
    rerecord = submit_hr_answer(
        ATTEMPT_ID,
        question_id="q1",
        duration_sec=30.0,
        client_answer_id="cap-2",
        audio=_audio(),
        user=user,
    )
    assert rerecord["status"] == "accepted"
    assert rerecord["evaluation"]["evaluation_status"] == "received"
    assert len(uploads) == 2
    superseded = client.answer("q1")
    assert superseded["client_answer_id"] == "cap-2"
    assert superseded["audio_storage_path"] != stored_path
    assert superseded["evaluation_attempts"] == 0


def test_ingest_does_not_run_stt_or_llm_inline(monkeypatch):
    client = FakeWorkerSupabase(details={"answers": {}, "served_questions": []})
    _patch_ingest(monkeypatch, client)
    monkeypatch.setattr(
        round3,
        "_evaluate_answer_with_ai",
        lambda *a, **k: pytest.fail("ingest must not evaluate inline"),
    )
    monkeypatch.setattr(
        round3,
        "transcribe_spoken_audio",
        lambda *a, **k: pytest.fail("ingest must not transcribe scored answers"),
    )

    result = submit_hr_answer(
        ATTEMPT_ID,
        question_id="q1",
        duration_sec=30.0,
        client_answer_id="cap-1",
        audio=_audio(),
        user={"id": "candidate-1", "role": "candidate"},
    )

    assert result["status"] == "accepted"
    assert result["evaluation"]["evaluation_status"] == "received"
    assert client.answer("q1")["evaluation_status"] == "received"


# ---------------------------------------------------------------------------
# Processing submit and worker finalization
# ---------------------------------------------------------------------------


def test_submit_with_queued_answer_returns_processing_then_worker_finalizes(
    monkeypatch,
):
    answers = _full_answers(q5=_scored_answer("q5", category="goals", status="received"))
    answers["q5"]["evaluation_attempts"] = 0
    details = {
        "answers": answers,
        "served_questions": _served_questions(),
        "started_at": "2026-12-21T10:00:00+00:00",
        "consent_at": "2026-12-21T10:00:00+00:00",
    }
    client = FakeWorkerSupabase(
        details=details,
        round_status="In Progress",
        score=None,
        completed_at=None,
        attempts=[
            {
                "id": ATTEMPT_ID,
                "application_id": APPLICATION_ID,
                "status": "in_progress",
                "completed_at": None,
                "overall_score": None,
            }
        ],
    )

    result = _run_submit(monkeypatch, client)

    assert result["status"] == "processing"
    assert result["evaluation_status"] == "processing"
    assert result["overall_score"] is None
    assert result["ai_recommendation"] == "Hold"
    assert client.attempt_row()["status"] == "completed"
    assert client.attempt_row()["overall_score"] is None
    assert client.round_row()["round_status"] == "Under Review"
    assert client.round_row()["score"] is None
    assert client.details()["evaluation_status"] == "processing"
    assert client.details()["pending_evaluation_questions"] == ["q5"]
    assert client.answer("q5")["evaluation_status"] == "received"

    report = _run_report(monkeypatch, client)
    assert report["evaluating"] is True
    assert report["evaluation_status"] == "processing"
    assert report["ai_recommendation"] == "Pending"
    assert report["review_required"] is False

    monkeypatch.setattr(round3, "download_audio", lambda _path: b"x" * 2000)
    monkeypatch.setattr(
        round3, "_evaluate_answer_with_ai", lambda *a, **k: _eval_result(overall=90.0)
    )

    outcome = round3_worker.process_candidate(
        client,
        APPLICATION_ID,
        "q5",
        worker_id="worker-1",
        settings=_settings(),
    )

    assert outcome == "evaluated"
    assert client.answer("q5")["evaluation_status"] == "completed"
    assert client.answer("q5")["scores"]["overall"] == 90.0
    assert "evaluation_claimed_by" not in client.answer("q5")
    assert client.details()["evaluation_status"] == "completed"
    assert client.details()["overall_score"] == 82.0
    assert "pending_evaluation_questions" not in client.details()
    assert client.round_row()["round_status"] == "Under Review"
    assert client.round_row()["score"] == 82.0
    assert client.attempt_row()["status"] == "completed"
    assert client.attempt_row()["overall_score"] == 82.0
    assert client.attempt_row()["ai_recommendation"] == "Advance"
    hr_q5 = next(
        row for row in client.tables["hr_answers"] if row["question_id"] == "q5"
    )
    assert hr_q5["transcript"] == "A structured answer with evidence."
    assert hr_q5["scores"]["overall"] == 90.0

    report = _run_report(monkeypatch, client)
    assert report["evaluating"] is False
    assert report["evaluation_status"] == "completed"
    assert report["overall_score"] == 82.0
    assert report["ai_recommendation"] == "Advance"


def test_get_answers_returns_stored_pending_state_without_running_stt(monkeypatch):
    answers = _full_answers(
        q2=_scored_answer("q2", category="behavioral", status="received")
    )
    client = FakeWorkerSupabase(
        details={"answers": answers, "served_questions": _served_questions()}
    )
    monkeypatch.setattr(
        round3,
        "_require_attempt_access",
        lambda *a, **k: {
            "id": ATTEMPT_ID,
            "application_id": APPLICATION_ID,
            "status": "completed",
        },
    )
    monkeypatch.setattr(round3, "get_supabase", lambda: client)
    monkeypatch.setattr(round3, "create_signed_audio_url", lambda *a, **k: "")
    monkeypatch.setattr(
        round3,
        "transcribe_spoken_audio",
        lambda *a, **k: pytest.fail("answer reads must not run STT inline"),
    )
    monkeypatch.setattr(
        round3,
        "_reconcile_processing_answers",
        lambda *a, **k: pytest.fail("answer reads must not reconcile inline"),
    )

    items = round3.get_attempt_answers(
        ATTEMPT_ID, {"id": "candidate-1", "role": "candidate"}
    )

    q2 = next(item for item in items if item["question_id"] == "q2")
    assert q2["evaluation_status"] == "received"


# ---------------------------------------------------------------------------
# Leases, stale results, retry caps
# ---------------------------------------------------------------------------


def test_active_lease_is_skipped_by_other_workers(monkeypatch):
    answers = _full_answers(q5=_scored_answer("q5", category="goals", status="processing"))
    now = datetime.now(timezone.utc)
    answers["q5"].update(
        {
            "evaluation_claimed_at": now.isoformat(),
            "evaluation_claimed_by": "other-worker",
            "evaluation_attempts": 1,
            "processing_started_at": now.isoformat(),
        }
    )
    client = FakeWorkerSupabase(
        details={
            "answers": answers,
            "served_questions": _served_questions(),
            "evaluation_status": "processing",
            "consent_at": "2026-12-21T10:00:00+00:00",
            "completed_at": now.isoformat(),
        },
        score=None,
    )
    monkeypatch.setattr(
        round3,
        "_evaluate_answer_with_ai",
        lambda *a, **k: pytest.fail("active lease must not be evaluated"),
    )

    assert (
        round3_worker.collect_candidate_refs(
            client, settings=_settings(), now_dt=now
        )
        == []
    )
    outcome = round3_worker.process_candidate(
        client,
        APPLICATION_ID,
        "q5",
        worker_id="worker-2",
        settings=_settings(),
        now_dt=now,
    )

    assert outcome == "skipped"
    record = client.answer("q5")
    assert record["evaluation_status"] == "processing"
    assert record["evaluation_claimed_by"] == "other-worker"


def test_expired_lease_is_reclaimed_and_evaluated(monkeypatch):
    stale = datetime.now(timezone.utc) - timedelta(minutes=10)
    answers = _full_answers(q5=_scored_answer("q5", category="goals", status="processing"))
    answers["q5"].update(
        {
            "evaluation_claimed_at": stale.isoformat(),
            "evaluation_claimed_by": "dead-worker",
            "evaluation_attempts": 1,
            "processing_started_at": stale.isoformat(),
        }
    )
    client = FakeWorkerSupabase(
        details={
            "answers": answers,
            "served_questions": _served_questions(),
            "evaluation_status": "processing",
            "consent_at": "2026-12-21T10:00:00+00:00",
            "completed_at": stale.isoformat(),
        },
        score=None,
    )
    calls = []
    monkeypatch.setattr(round3, "download_audio", lambda _path: b"x" * 2000)
    monkeypatch.setattr(
        round3,
        "_evaluate_answer_with_ai",
        lambda *a, **k: calls.append(1) or _eval_result(overall=90.0),
    )

    outcome = round3_worker.process_candidate(
        client,
        APPLICATION_ID,
        "q5",
        worker_id="worker-2",
        settings=_settings(),
    )

    assert outcome == "evaluated"
    assert len(calls) == 1
    assert client.answer("q5")["evaluation_status"] == "completed"
    assert client.details()["evaluation_status"] == "completed"
    assert client.details()["overall_score"] == 82.0


def test_superseded_capture_discards_stale_worker_result(monkeypatch):
    answers = _full_answers(q5=_scored_answer("q5", category="goals", status="received"))
    client = FakeWorkerSupabase(
        details={
            "answers": answers,
            "served_questions": _served_questions(),
            "evaluation_status": "processing",
            "consent_at": "2026-12-21T10:00:00+00:00",
            "completed_at": "2026-12-21T10:05:00+00:00",
        },
        score=None,
    )
    old_path = client.answer("q5")["audio_storage_path"]
    monkeypatch.setattr(round3, "download_audio", lambda _path: b"x" * 2000)

    def evaluate_while_rerecorded(*a, **k):
        # The candidate re-records q5 while the worker is evaluating the old clip.
        current = client.answer("q5")
        current.update(
            {
                "evaluation_status": "received",
                "audio_storage_path": f"{ATTEMPT_ID}/audio/q5_2.webm",
                "client_answer_id": "cap-q5-new",
                "submitted_at": "2026-12-21T10:06:00+00:00",
                "evaluation_attempts": 0,
            }
        )
        return _eval_result(overall=90.0)

    monkeypatch.setattr(round3, "_evaluate_answer_with_ai", evaluate_while_rerecorded)

    outcome = round3_worker.process_candidate(
        client,
        APPLICATION_ID,
        "q5",
        worker_id="worker-1",
        settings=_settings(),
    )

    assert outcome == "discarded"
    record = client.answer("q5")
    assert record["evaluation_status"] == "received"
    assert record["client_answer_id"] == "cap-q5-new"
    assert record["audio_storage_path"] != old_path
    assert "scores" not in record
    assert not client.tables["hr_answers"]
    assert client.details()["evaluation_status"] == "processing"
    assert client.round_row()["score"] is None


def test_abandoned_attempt_discards_worker_result(monkeypatch):
    answers = _full_answers(q5=_scored_answer("q5", category="goals", status="received"))
    client = FakeWorkerSupabase(
        details={
            "answers": answers,
            "served_questions": _served_questions(),
            "evaluation_status": "processing",
            "consent_at": "2026-12-21T10:00:00+00:00",
        },
        attempts=[
            {
                "id": ATTEMPT_ID,
                "application_id": APPLICATION_ID,
                "status": "in_progress",
                "completed_at": "2026-12-21T10:05:00+00:00",
            }
        ],
        score=None,
    )
    monkeypatch.setattr(round3, "download_audio", lambda _path: b"x" * 2000)

    def evaluate_after_abandon(*a, **k):
        client.attempt_row()["status"] = "abandoned"
        return _eval_result(overall=90.0)

    monkeypatch.setattr(round3, "_evaluate_answer_with_ai", evaluate_after_abandon)

    outcome = round3_worker.process_candidate(
        client,
        APPLICATION_ID,
        "q5",
        worker_id="worker-1",
        settings=_settings(),
    )

    assert outcome == "discarded"
    assert client.answer("q5")["evaluation_status"] == "processing"
    assert client.round_row()["score"] is None


def test_scored_transient_failures_retry_then_become_manual_review(monkeypatch):
    answers = _full_answers(q5=_scored_answer("q5", category="goals", status="received"))
    client = FakeWorkerSupabase(
        details={
            "answers": answers,
            "served_questions": _served_questions(),
            "evaluation_status": "processing",
            "consent_at": "2026-12-21T10:00:00+00:00",
            "completed_at": "2026-12-21T10:05:00+00:00",
        },
        score=None,
    )
    monkeypatch.setattr(
        round3,
        "download_audio",
        lambda _path: (_ for _ in ()).throw(RuntimeError("storage timeout")),
    )
    settings = _settings(round3_eval_max_attempts=2)

    first = round3_worker.process_candidate(
        client,
        APPLICATION_ID,
        "q5",
        worker_id="worker-1",
        settings=settings,
    )
    assert first == "retried"
    retried = client.answer("q5")
    assert retried["evaluation_status"] == "received"
    assert retried["evaluation_attempts"] == 1
    assert "evaluation_retry_after" in retried
    assert "evaluation_claimed_by" not in retried
    assert client.attempt_row()["status"] == "completed"
    assert client.attempt_row()["overall_score"] is None

    # Simulate the backoff window elapsing.
    client.answer("q5").pop("evaluation_retry_after", None)
    second = round3_worker.process_candidate(
        client,
        APPLICATION_ID,
        "q5",
        worker_id="worker-1",
        settings=settings,
    )

    assert second == "evaluated"
    final_answer = client.answer("q5")
    assert final_answer["evaluation_status"] == "manual_review"
    assert final_answer["needs_human_review"] is True
    assert final_answer["retryable"] is False
    assert "evaluator_unavailable" in final_answer["review_reasons"]
    assert final_answer["evaluation_attempts"] == 2
    assert "round_status" not in final_answer

    assert client.details()["evaluation_status"] == "completed"
    assert client.details()["overall_score"] == 80.0
    assert client.details()["review_required"] is True
    assert "manual_review" in client.details()["review_reasons"]
    assert client.round_row()["round_status"] == "Under Review"
    assert client.round_row()["score"] == 80.0
    assert client.attempt_row()["ai_recommendation"] == "Hold"


def test_exhausted_answer_is_finalized_without_another_evaluation(monkeypatch):
    answers = _full_answers(q5=_scored_answer("q5", category="goals", status="received"))
    answers["q5"].update(
        {
            "evaluation_attempts": 3,
            "evaluation_last_error": "storage timeout",
        }
    )
    client = FakeWorkerSupabase(
        details={
            "answers": answers,
            "served_questions": _served_questions(),
            "evaluation_status": "processing",
            "consent_at": "2026-12-21T10:00:00+00:00",
            "completed_at": "2026-12-21T10:05:00+00:00",
        },
        score=None,
    )
    monkeypatch.setattr(
        round3,
        "download_audio",
        lambda _path: pytest.fail("exhausted work must not be retried"),
    )

    outcome = round3_worker.process_candidate(
        client,
        APPLICATION_ID,
        "q5",
        worker_id="worker-1",
        settings=_settings(round3_eval_max_attempts=3),
    )

    assert outcome == "exhausted"
    assert client.answer("q5")["evaluation_status"] == "manual_review"
    assert client.details()["evaluation_status"] == "completed"
    assert client.details()["overall_score"] == 80.0


# ---------------------------------------------------------------------------
# Practice outcomes and late silence flagging
# ---------------------------------------------------------------------------


def test_practice_outage_retries_then_ends_unavailable_without_blocking(
    monkeypatch,
):
    answers = _full_answers(q0=_practice_answer(status="received"))
    client = FakeWorkerSupabase(
        details={
            "answers": answers,
            "served_questions": _served_questions(),
            "evaluation_status": "processing",
            "consent_at": "2026-12-21T10:00:00+00:00",
            "completed_at": "2026-12-21T10:05:00+00:00",
        },
        score=None,
    )
    monkeypatch.setattr(round3, "download_audio", lambda _path: b"x" * 2000)
    monkeypatch.setattr(round3, "transcribe_spoken_audio", lambda *a, **k: _stt_unavailable())
    settings = _settings(round3_eval_max_attempts=2)

    first = round3_worker.process_candidate(
        client,
        APPLICATION_ID,
        "q0",
        worker_id="worker-1",
        settings=settings,
    )
    assert first == "retried"
    assert client.answer("q0")["evaluation_status"] == "received"
    assert client.answer("q0")["evaluation_attempts"] == 1

    client.answer("q0").pop("evaluation_retry_after", None)
    second = round3_worker.process_candidate(
        client,
        APPLICATION_ID,
        "q0",
        worker_id="worker-1",
        settings=settings,
    )

    assert second == "evaluated"
    practice = client.answer("q0")
    assert practice["evaluation_status"] == "unavailable"
    assert practice["reason_code"] == "stt_unavailable"
    assert practice["is_practice"] is True
    assert client.details()["evaluation_status"] == "completed"
    assert client.details()["overall_score"] == 80.0
    assert client.round_row()["score"] == 80.0
    # Practice status never creates a scored manual-review question.
    assert "practice_no_speech" not in client.details()["review_reasons"]


def test_late_practice_silence_finishes_and_flags_recruiter_review(monkeypatch):
    answers = _full_answers(q0=_practice_answer(status="received"))
    client = FakeWorkerSupabase(
        details={
            "answers": answers,
            "served_questions": _served_questions(),
            "evaluation_status": "processing",
            "consent_at": "2026-12-21T10:00:00+00:00",
            "completed_at": "2026-12-21T10:05:00+00:00",
        },
        score=None,
    )
    monkeypatch.setattr(round3, "download_audio", lambda _path: b"x" * 2000)
    monkeypatch.setattr(
        round3, "transcribe_spoken_audio", lambda *a, **k: _stt_no_speech()
    )

    outcome = round3_worker.process_candidate(
        client,
        APPLICATION_ID,
        "q0",
        worker_id="worker-1",
        settings=_settings(),
    )

    assert outcome == "evaluated"
    practice = client.answer("q0")
    assert practice["evaluation_status"] == "no_speech"
    assert practice["needs_human_review"] is True
    assert "practice_no_speech" in practice["review_reasons"]
    details = client.details()
    assert details["evaluation_status"] == "completed"
    assert details["overall_score"] == 80.0
    assert details["review_required"] is True
    assert "practice_no_speech" in details["review_reasons"]
    assert details["needs_human_review"] is True
    # The late silence does not block scoring of the spoken answers.
    assert client.round_row()["score"] == 80.0
    assert client.attempt_row()["overall_score"] == 80.0


# ---------------------------------------------------------------------------
# Legacy merge fallback and batching
# ---------------------------------------------------------------------------


def test_legacy_worker_merge_preserves_round_metadata():
    client = FakeWorkerSupabase(
        rpc_unavailable=True,
        round_status="Under Review",
        score=82.0,
        details={
            "answers": {
                "q1": _scored_answer("q1"),
                "q2": _scored_answer("q2"),
            },
            "evaluation_status": "processing",
            "consent_at": "2026-12-21T10:00:00+00:00",
            "completed_at": "2026-12-21T10:05:00+00:00",
        },
    )
    updated = {
        **client.answer("q1"),
        "evaluation_status": "completed",
        "scores": {"overall": 91.0},
        "transcript": "Updated.",
    }

    assert round3_worker._merge_worker_answer(client, APPLICATION_ID, "q1", updated)

    round_row = client.round_row()
    assert round_row["round_status"] == "Under Review"
    assert round_row["score"] == 82.0
    assert round_row["completed_at"] == "2026-12-21T10:05:00+00:00"
    assert client.details()["evaluation_status"] == "processing"
    assert client.answer("q1")["scores"]["overall"] == 91.0


def test_process_pending_answers_batches_queue_and_finalizes(monkeypatch):
    answers = _full_answers(q5=_scored_answer("q5", category="goals", status="received"))
    client = FakeWorkerSupabase(
        details={
            "answers": answers,
            "served_questions": _served_questions(),
            "evaluation_status": "processing",
            "consent_at": "2026-12-21T10:00:00+00:00",
            "completed_at": "2026-12-21T10:05:00+00:00",
        },
        score=None,
    )
    client.tables["application_rounds"][0]["application_id"] = APPLICATION_ID
    monkeypatch.setattr(round3, "download_audio", lambda _path: b"x" * 2000)
    monkeypatch.setattr(
        round3, "_evaluate_answer_with_ai", lambda *a, **k: _eval_result(overall=90.0)
    )

    results = round3_worker.process_pending_answers(
        client,
        settings=_settings(),
        worker_id="batch-worker",
    )

    assert results == {"evaluated": 1}
    assert client.details()["evaluation_status"] == "completed"
    assert client.round_row()["score"] == 82.0
