"""Regressions for Round 3 final submission.

The live ``hr_answers`` table stores transcript, scores and audio metadata but
not ``evaluation_status``, ``question_category`` or ``is_practice``. Those live
in ``application_rounds.details["answers"]``. Submission must merge the two
records instead of letting the trimmed table row replace the full record,
otherwise every scored answer looks unscored and the attempt can never be
submitted.
"""

import asyncio
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.routers import round3
from backend.routers.round3 import (
    AttemptSubmitPayload,
    _answer_is_final,
    _answer_needs_manual_review,
    _find_stored_answer,
    _stored_answer_is_final,
    submit_hr_answer,
    submit_hr_attempt,
)
from backend.services import round3_worker

ATTEMPT_ID = "att-1"
APPLICATION_ID = "app-1"
SCORED_CATEGORIES = ("intro", "behavioral", "situational", "culture", "goals")


def _served_questions():
    questions = [
        {
            "id": "practice-1",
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


def _full_answers():
    answers = {
        "practice-1": {
            "question_id": "practice-1",
            "question_prompt": "Practice question",
            "question_category": "practice",
            "is_practice": True,
            "evaluation_status": "practice",
            "transcript": "I am testing my microphone.",
            "scores": {},
            "audio_storage_path": f"{ATTEMPT_ID}/audio/practice-1.webm",
        }
    }
    for index, category in enumerate(SCORED_CATEGORIES, start=1):
        qid = f"q{index}"
        answers[qid] = {
            "question_id": qid,
            "question_prompt": f"{category} question",
            "question_category": category,
            "is_practice": False,
            "evaluation_status": "completed",
            "transcript": f"I answered the {category} question with evidence.",
            "scores": {"overall": 80.0},
            "delivery_metrics": {"word_count": 12},
            "audio_storage_path": f"{ATTEMPT_ID}/audio/{qid}.webm",
        }
    return answers


def _trimmed_hr_rows(answers):
    """Same shape the live hr_answers table returns: no evaluation metadata."""
    rows = []
    for qid, answer in answers.items():
        rows.append(
            {
                "id": f"row-{qid}",
                "attempt_id": ATTEMPT_ID,
                "question_id": qid,
                "transcript": answer["transcript"],
                "scores": answer["scores"],
                "delivery_metrics": answer.get("delivery_metrics") or {},
                "ai_reasoning": "",
                "audio_storage_path": answer["audio_storage_path"],
                "audio_duration_sec": 60.0,
                "submitted_at": "2026-12-04T12:00:00+00:00",
            }
        )
    return rows


class FakeQuery:
    def __init__(self, client, table_name):
        self.client = client
        self.table_name = table_name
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

    def update(self, payload):
        self.operation = "update"
        self.payload = payload
        return self

    def upsert(self, payload, on_conflict=None):
        self.operation = "upsert"
        self.payload = payload
        return self

    def execute(self):
        self.client.ops.append((self.table_name, self.operation))
        if self.table_name == "application_rounds":
            if self.operation == "select":
                return SimpleNamespace(data=[self.client.round_row])
            if self.operation == "upsert":
                self.client.upserts.append(self.payload)
                return SimpleNamespace(data=[self.payload])
        if self.table_name == "hr_answers" and self.operation == "select":
            return SimpleNamespace(data=self.client.hr_answer_rows)
        if self.table_name == "applications" and self.operation == "select":
            return SimpleNamespace(data=[{"current_stage": "Interview"}])
        return SimpleNamespace(data=[])


class FakeSupabase:
    def __init__(self, details, hr_rows):
        self.ops = []
        self.upserts = []
        self.hr_answer_rows = hr_rows
        self.round_row = {
            "round_status": "In Progress",
            "score": None,
            "completed_at": None,
            "details": details,
        }

    def table(self, table_name):
        return FakeQuery(self, table_name)


def _run_submit(client, monkeypatch):
    attempt = {
        "id": ATTEMPT_ID,
        "application_id": APPLICATION_ID,
        "status": "in_progress",
        "overall_score": None,
        "proctoring_risk_score": 0,
        "proctoring_severity": "SAFE",
    }
    monkeypatch.setattr(round3, "_require_attempt_access", lambda *a, **k: dict(attempt))
    monkeypatch.setattr(round3, "get_supabase", lambda: client)
    monkeypatch.setattr(round3, "_load_proctor_events", lambda *a, **k: [])
    return asyncio.run(
        submit_hr_attempt(
            ATTEMPT_ID,
            AttemptSubmitPayload(consent_at="2026-12-22T06:20:00Z"),
            {"id": "candidate-1", "role": "candidate"},
        )
    )


def test_submit_keeps_full_answers_when_hr_rows_lack_evaluation_status(monkeypatch):
    answers = _full_answers()
    details = {
        "answers": answers,
        "served_questions": _served_questions(),
    }
    client = FakeSupabase(details, _trimmed_hr_rows(answers))

    result = _run_submit(client, monkeypatch)

    assert result["status"] == "completed"
    assert result["overall_score"] == 80.0
    assert result["ai_recommendation"] == "Advance"
    assert result["proctoring_severity"] == "SAFE"

    assert client.upserts
    saved = client.upserts[-1]
    assert saved["round_status"] == "Under Review"
    saved_answers = saved["details"]["answers"]
    for qid in ("q1", "q2", "q3", "q4", "q5"):
        assert saved_answers[qid]["evaluation_status"] == "completed"
        assert saved_answers[qid]["question_category"] in SCORED_CATEGORIES
        assert saved_answers[qid]["is_practice"] is False


def test_submit_still_rejects_an_answer_explicitly_marked_unavailable(monkeypatch):
    answers = _full_answers()
    answers["q3"]["evaluation_status"] = "unavailable"
    details = {
        "answers": answers,
        "served_questions": _served_questions(),
    }
    client = FakeSupabase(details, _trimmed_hr_rows(answers))

    with pytest.raises(HTTPException) as excinfo:
        _run_submit(client, monkeypatch)

    assert excinfo.value.status_code == 400
    assert "1 without a usable transcript" in excinfo.value.detail
    assert not client.upserts


def test_answer_is_final_accepts_trimmed_hr_row_with_a_score():
    # hr_answers stores no evaluation_status: transcript + overall score is the
    # strongest proof available that the answer was evaluated successfully.
    assert _answer_is_final(
        {"transcript": "I led the migration.", "scores": {"overall": 82.0}}
    )
    assert _answer_is_final(
        {"transcript": "I led the migration.", "scores": {"overall": "82.0"}}
    )
    assert not _answer_is_final({"transcript": "I led the migration.", "scores": {}})
    assert not _answer_is_final(
        {"transcript": "I led the migration.", "scores": {"overall": None}}
    )
    # An explicit non-completed status is never rescued by a stray score.
    assert not _answer_is_final(
        {
            "transcript": "I led the migration.",
            "evaluation_status": "unavailable",
            "scores": {"overall": 82.0},
        }
    )


def test_find_stored_answer_merges_details_metadata_over_hr_row():
    details_answer = {
        "question_id": "q1",
        "evaluation_status": "completed",
        "question_category": "intro",
        "is_practice": False,
        "transcript": "I led the migration.",
        "scores": {"overall": 82.0},
        "audio_storage_path": f"{ATTEMPT_ID}/audio/q1.webm",
    }
    client = FakeSupabase(
        {"answers": {"q1": details_answer}},
        [
            {
                "question_id": "q1",
                "transcript": "I led the migration.",
                "scores": {"overall": 82.0},
                "audio_storage_path": f"{ATTEMPT_ID}/audio/q1.webm",
            }
        ],
    )

    answer = _find_stored_answer(client, ATTEMPT_ID, APPLICATION_ID, "q1")

    assert answer is not None
    assert answer["evaluation_status"] == "completed"
    assert answer["question_category"] == "intro"
    assert answer["is_practice"] is False
    assert _answer_is_final(answer)


# ---------------------------------------------------------------------------
# Phase 3: a saved recording whose AI evaluation failed is reviewable, not an
# unsubmittable interview. Candidate-fixable failures still force a re-record.
# ---------------------------------------------------------------------------


def _manual_review_answer(qid="q3", **overrides):
    answer = {
        "question_id": qid,
        "question_prompt": f"{qid} question",
        "question_category": "situational",
        "is_practice": False,
        "evaluation_status": "manual_review",
        "reason_code": "evaluator_unavailable",
        "retryable": False,
        "needs_human_review": True,
        "review_reasons": ["evaluator_unavailable"],
        "transcript": "",
        "scores": {},
        "delivery_metrics": {},
        "audio_storage_path": f"{ATTEMPT_ID}/audio/{qid}.webm",
    }
    answer.update(overrides)
    return answer


def test_submit_accepts_a_manual_review_answer_and_holds_the_recommendation(monkeypatch):
    answers = _full_answers()
    answers["q3"] = _manual_review_answer("q3")
    details = {
        "answers": answers,
        "served_questions": _served_questions(),
    }
    client = FakeSupabase(details, _trimmed_hr_rows(answers))

    result = _run_submit(client, monkeypatch)

    assert result["status"] == "completed"
    # The manual-review answer is saved but never averaged into the score.
    assert result["overall_score"] == 80.0
    assert result["ai_recommendation"] == "Hold"
    assert client.upserts
    saved = client.upserts[-1]
    assert saved["round_status"] == "Under Review"
    assert saved["details"]["review_required"] is True
    assert saved["details"]["answers"]["q3"]["evaluation_status"] == "manual_review"
    assert saved["details"]["answers"]["q3"]["scores"] == {}
    assert "need human review" in saved["details"]["ai_summary"]


def test_submit_accepts_a_legacy_server_failure_answer(monkeypatch):
    answers = _full_answers()
    answers["q4"] = _manual_review_answer(
        "q4",
        evaluation_status="unavailable",
        reason_code="stt_unavailable",
        review_reasons=["stt_unavailable"],
    )
    details = {
        "answers": answers,
        "served_questions": _served_questions(),
    }
    client = FakeSupabase(details, _trimmed_hr_rows(answers))

    result = _run_submit(client, monkeypatch)

    assert result["status"] == "completed"
    assert result["overall_score"] == 80.0
    assert result["ai_recommendation"] == "Hold"
    saved = client.upserts[-1]
    assert saved["details"]["review_required"] is True
    assert saved["details"]["answers"]["q4"]["evaluation_status"] == "unavailable"


def test_submit_accepts_a_no_speech_answer_with_saved_audio_and_flags_review(monkeypatch):
    answers = _full_answers()
    answers["q3"] = _manual_review_answer(
        "q3",
        evaluation_status="no_speech",
        reason_code="no_speech",
        retryable=True,
    )
    details = {
        "answers": answers,
        "served_questions": _served_questions(),
    }
    client = FakeSupabase(details, _trimmed_hr_rows(answers))

    result = _run_submit(client, monkeypatch)

    # Confirmed silence found after the candidate moved on must not trap them
    # in a re-record loop: the interview completes and is flagged for review.
    assert result["status"] == "completed"
    assert result["overall_score"] == 80.0
    assert result["ai_recommendation"] == "Hold"
    saved = client.upserts[-1]
    assert saved["round_status"] == "Under Review"
    assert saved["details"]["review_required"] is True
    assert "no_speech" in saved["details"]["review_reasons"]
    assert saved["details"]["answers"]["q3"]["evaluation_status"] == "no_speech"
    assert "no_speech" in saved["details"]["answers"]["q3"]["review_reasons"]


def test_answer_needs_manual_review_requires_saved_audio_and_a_server_failure():
    base = {
        "question_id": "q1",
        "question_category": "intro",
        "is_practice": False,
        "audio_storage_path": f"{ATTEMPT_ID}/audio/q1.webm",
        "scores": {},
    }

    assert _answer_needs_manual_review(
        {**base, "evaluation_status": "manual_review"}
    )
    assert _answer_needs_manual_review(
        {
            **base,
            "evaluation_status": "unavailable",
            "reason_code": "evaluator_unavailable",
        }
    )
    assert _answer_needs_manual_review(
        {**base, "evaluation_status": "unavailable", "reason_code": "stt_unavailable"}
    )

    assert not _answer_needs_manual_review(
        {**base, "evaluation_status": "manual_review", "audio_storage_path": None}
    )
    assert not _answer_needs_manual_review(
        {
            **base,
            "evaluation_status": "manual_review",
            "audio_storage_path": "emergency/q1.webm",
        }
    )
    assert not _answer_needs_manual_review(
        {**base, "evaluation_status": "no_speech", "reason_code": "no_speech"}
    )
    assert not _answer_needs_manual_review(
        {**base, "evaluation_status": "unavailable", "reason_code": "too_short"}
    )
    assert not _answer_needs_manual_review(
        {**base, "is_practice": True, "evaluation_status": "manual_review"}
    )


def test_stored_manual_review_answer_is_already_saved_but_not_scored():
    answer = _manual_review_answer("q3")

    assert _answer_is_final(answer) is False
    assert _stored_answer_is_final(answer, is_practice=False) is True


@pytest.mark.parametrize("reason_code", ["evaluator_unavailable", "stt_unavailable"])
def test_persistent_server_evaluation_failure_is_saved_for_manual_review(
    monkeypatch, reason_code
):
    captured = {}
    unavailable = round3._make_hr_unavailable(
        "The recording was saved for recruiter review.",
        duration_sec=30.0,
        status="unavailable",
        reason_code=reason_code,
        retryable=True,
    )

    monkeypatch.setattr(
        round3,
        "_require_attempt_access",
        lambda *a, **k: {
            "id": ATTEMPT_ID,
            "application_id": APPLICATION_ID,
            "status": "in_progress",
        },
    )
    monkeypatch.setattr(round3, "get_supabase", lambda: object())
    monkeypatch.setattr(round3, "_find_stored_answer", lambda *a, **k: None)
    monkeypatch.setattr(
        round3,
        "upload_audio",
        lambda *a, **k: f"{ATTEMPT_ID}/audio/q1.webm",
    )
    monkeypatch.setattr(
        round3,
        "_evaluate_answer_with_ai",
        lambda *a, **k: dict(unavailable),
    )
    monkeypatch.setattr(
        round3,
        "_write_hr_answer_row",
        lambda _supabase, row: captured.setdefault("row", row),
    )

    def capture_merge(_supabase, _app_id, qid, answer_record):
        captured["answer"] = answer_record
        return {"answers": {qid: answer_record}}

    monkeypatch.setattr(round3, "_merge_answer_into_details", capture_merge)
    monkeypatch.setattr(
        round3,
        "create_signed_audio_url",
        lambda _path: "https://example.test/audio.webm",
    )

    monkeypatch.setattr(round3, "download_audio", lambda _path: b"x" * 1000)

    result = submit_hr_answer(
        ATTEMPT_ID,
        question_id="q1",
        duration_sec=30.0,
        audio=SimpleNamespace(
            file=BytesIO(b"x" * 1000), content_type="audio/webm"
        ),
        user={"id": "candidate-1", "role": "candidate"},
    )

    # Ingest immediately queues the saved recording for the worker.
    assert result["status"] == "accepted"
    assert result["evaluation"]["evaluation_status"] == "received"
    assert captured["answer"]["evaluation_status"] == "received"
    assert captured["answer"]["recording_saved"] is True

    # The worker converts a persistent server-side failure into manual review.
    outcome, eval_result = round3_worker.evaluate_answer_record(
        object(), captured["answer"]
    )
    assert outcome == "done"
    assert eval_result["evaluation_status"] == "manual_review"
    assert eval_result["retryable"] is False
    assert eval_result["needs_human_review"] is True
    completed = round3._apply_eval_to_record(captured["answer"], eval_result)
    assert completed["evaluation_status"] == "manual_review"
    assert completed["retryable"] is False
    assert round3._answer_needs_manual_review(completed) is True
    row = round3._hr_answer_row_from_record(ATTEMPT_ID, "q1", completed)
    assert row["transcript"] == ""
    assert row["audio_storage_path"].startswith(f"{ATTEMPT_ID}/audio/")


def test_submit_leave_early_scores_answered_and_zeros_unanswered(monkeypatch):
    answers = _full_answers()
    partial_answers = {
        "q1": {**answers["q1"], "scores": {"overall": 80.0}},
        "q2": {**answers["q2"], "scores": {"overall": 70.0}},
    }
    details = {
        "answers": partial_answers,
        "served_questions": _served_questions(),
    }
    client = FakeSupabase(details, _trimmed_hr_rows(partial_answers))

    monkeypatch.setattr(round3, "get_supabase", lambda: client)
    monkeypatch.setattr(
        round3,
        "_require_attempt_access",
        lambda *_a, **_k: {
            "id": ATTEMPT_ID,
            "application_id": APPLICATION_ID,
            "status": "in_progress",
            "proctoring_risk_score": 0,
            "proctoring_severity": "SAFE",
            "ai_recommendation": "Hold",
        },
    )

    payload = round3.AttemptSubmitPayload(
        precheck_data={},
        consent_at="2026-12-22T06:20:00Z",
        leave_early=True,
        exit_reason="candidate_left_round",
    )
    result = asyncio.run(
        round3.submit_hr_attempt(
            ATTEMPT_ID, payload, user={"id": "candidate-1", "role": "candidate"}
        )
    )

    assert result["status"] == "completed"
    # (80 + 70 + 0 + 0 + 0) / 5 = 30.0
    assert result["overall_score"] == 30.0
    saved = client.upserts[-1]
    assert saved["score"] == 30.0
    assert saved["details"]["left_early"] is True
    assert saved["details"]["exit_reason"] == "candidate_left_round"
    for qid in ("q3", "q4", "q5"):
        assert saved["details"]["answers"][qid]["evaluation_status"] == "unanswered"
        assert saved["details"]["answers"][qid]["scores"]["overall"] == 0.0
        assert saved["details"]["answers"][qid]["unanswered_zero"] is True


def test_submit_leave_early_with_zero_answers_scores_zero(monkeypatch):
    details = {
        "answers": {},
        "served_questions": _served_questions(),
    }
    client = FakeSupabase(details, [])

    monkeypatch.setattr(round3, "get_supabase", lambda: client)
    monkeypatch.setattr(
        round3,
        "_require_attempt_access",
        lambda *_a, **_k: {
            "id": ATTEMPT_ID,
            "application_id": APPLICATION_ID,
            "status": "in_progress",
            "proctoring_risk_score": 0,
            "proctoring_severity": "SAFE",
            "ai_recommendation": "Hold",
        },
    )

    payload = round3.AttemptSubmitPayload(
        precheck_data={},
        consent_at="2026-12-22T06:20:00Z",
        leave_early=True,
        exit_reason="candidate_left_round",
    )
    result = asyncio.run(
        round3.submit_hr_attempt(
            ATTEMPT_ID, payload, user={"id": "candidate-1", "role": "candidate"}
        )
    )

    assert result["status"] == "completed"
    assert result["overall_score"] == 0.0
    saved = client.upserts[-1]
    assert saved["score"] == 0.0
    assert saved["details"]["left_early"] is True
    for qid in ("q1", "q2", "q3", "q4", "q5"):
        assert saved["details"]["answers"][qid]["scores"]["overall"] == 0.0
