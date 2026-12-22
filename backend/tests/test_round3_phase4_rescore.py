"""Phase 4 regressions: bounded evaluator latency, breaker, and recruiter rescore.

The remaining Round 3 hardening work has two parts:

* an answer must never spend minutes in the STT/LLM pipeline; a single answer
  budget bounds both stages and a breaker stops repeated provider outages from
  blocking every later question;
* a recruiter must be able to re-score a stored answer (from its transcript, or
  from the saved audio when transcription failed) without losing the original
  record. Every re-score is auditable and idempotent.
"""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.routers import round3
from backend.routers.round3 import (
    ManualAnswerScorePayload,
    _evaluate_answer_with_ai,
    _reset_evaluator_breaker,
    manual_score_hr_answer,
    rescore_hr_answer,
)

ATTEMPT_ID = "att-1"
APPLICATION_ID = "app-1"
QUESTION_ID = "q1"


@pytest.fixture(autouse=True)
def _clean_breaker():
    _reset_evaluator_breaker()
    yield
    _reset_evaluator_breaker()


def _settings(**overrides):
    values = {
        "gemini_api_key": "fake-key",
        "gemini_model_list": ["model-a", "model-b", "model-c"],
        "stt_min_confidence": 0.80,
        "stt_max_unclear_ratio": 0.20,
        "round3_answer_budget_seconds": 60.0,
        "round3_stt_timeout_seconds": 12.0,
        "round3_stt_max_attempts": 2,
        "round3_llm_timeout_seconds": 10.0,
        "round3_llm_max_models": 2,
        "round3_evaluator_breaker_failures": 2,
        "round3_evaluator_breaker_cooldown_seconds": 60.0,
        "round3_evaluator_probe_timeout_seconds": 8.0,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _stt(transcript="I led the migration and wrote the post mortem."):
    return {
        "status": "ok",
        "transcript": transcript,
        "audible": True,
        "language": "en",
        "audio_quality": "good",
        "confidence": 0.95,
        "duration_sec": 24.0,
        "word_count": len(transcript.split()),
        "wpm": 120.0,
        "unclear_ratio": 0.0,
        "request_id": "req-1",
        "notes": "",
        "reason": "",
        "reason_code": "",
        "retryable": False,
    }


def _completed(transcript="I led the migration and wrote the post mortem."):
    return {
        "transcript": transcript,
        "audible": True,
        "evidence_quotes": [],
        "scores": {
            "overall": 82.0,
            "relevance": 80.0,
            "clarity": 84.0,
            "behavioral": 82.0,
        },
        "delivery_metrics": {"word_count": len(transcript.split())},
        "ai_reasoning": "Clear ownership of the migration.",
        "strengths": ["Clear ownership"],
        "improvements": ["Add measurable impact"],
        "evaluation_status": "completed",
        "reason_code": "",
        "retryable": False,
        "needs_human_review": False,
        "review_reasons": [],
        "injection_attempt": False,
    }


def _unavailable():
    return round3._make_hr_unavailable(
        "AI evaluation could not be completed. The recording was saved for recruiter review.",
        duration_sec=24.0,
        status="unavailable",
        reason_code="evaluator_unavailable",
    )


# ---------------------------------------------------------------------------
# Answer budget
# ---------------------------------------------------------------------------


def test_answer_budget_bounds_both_stt_and_evaluator_timeouts(monkeypatch):
    stt_calls = []
    evaluator_calls = []

    def fake_stt(_audio, _mime, *, timeout, max_attempts):
        stt_calls.append({"timeout": timeout, "max_attempts": max_attempts})
        return _stt()

    def fake_evaluator(_transcript, _prompt, _category, **kwargs):
        evaluator_calls.append(kwargs)
        return _completed()

    monkeypatch.setattr(round3, "get_settings", lambda: _settings())
    monkeypatch.setattr(round3, "transcribe_spoken_audio", fake_stt)
    monkeypatch.setattr(round3, "evaluate_hr_answer_transcript", fake_evaluator)

    result = _evaluate_answer_with_ai(
        b"x" * 2000,
        "audio/webm",
        "Tell me about a migration.",
        "behavioral",
        24.0,
    )

    assert result["evaluation_status"] == "completed"
    assert stt_calls == [{"timeout": 12.0, "max_attempts": 2}]
    assert evaluator_calls[0]["timeout"] == 10.0
    assert evaluator_calls[0]["max_models"] == 2


def test_a_tight_answer_budget_shrinks_each_stage_instead_of_overrunning(monkeypatch):
    stt_calls = []
    evaluator_calls = []

    def fake_stt(_audio, _mime, *, timeout, max_attempts):
        stt_calls.append({"timeout": timeout, "max_attempts": max_attempts})
        return _stt()

    def fake_evaluator(_transcript, _prompt, _category, **kwargs):
        evaluator_calls.append(kwargs)
        return _completed()

    monkeypatch.setattr(
        round3,
        "get_settings",
        lambda: _settings(round3_answer_budget_seconds=5.0),
    )
    monkeypatch.setattr(round3, "transcribe_spoken_audio", fake_stt)
    monkeypatch.setattr(round3, "evaluate_hr_answer_transcript", fake_evaluator)

    _evaluate_answer_with_ai(
        b"x" * 2000,
        "audio/webm",
        "Tell me about a migration.",
        "behavioral",
        24.0,
    )

    # STT gets at most half the budget per attempt, and scoring gets what is
    # left. Neither stage may use its standalone timeout when the budget is
    # smaller.
    assert stt_calls[0]["timeout"] == pytest.approx(2.5, abs=1e-3)
    assert evaluator_calls[0]["timeout"] <= 5.0
    assert evaluator_calls[0]["timeout"] > 0


# ---------------------------------------------------------------------------
# Circuit breaker
# ---------------------------------------------------------------------------


def _run_evaluation(monkeypatch, evaluator, settings=None):
    monkeypatch.setattr(round3, "get_settings", lambda: settings or _settings())
    monkeypatch.setattr(round3, "transcribe_spoken_audio", lambda *a, **k: _stt())
    monkeypatch.setattr(round3, "evaluate_hr_answer_transcript", evaluator)
    return _evaluate_answer_with_ai(
        b"x" * 2000,
        "audio/webm",
        "Tell me about a migration.",
        "behavioral",
        24.0,
    )


def test_breaker_opens_after_two_exhausted_answers_then_probes_once(monkeypatch):
    calls = []

    def failing(*args, **kwargs):
        calls.append(kwargs)
        return _unavailable()

    first = _run_evaluation(monkeypatch, failing)
    second = _run_evaluation(monkeypatch, failing)
    third = _run_evaluation(monkeypatch, failing)
    fourth = _run_evaluation(monkeypatch, failing)

    assert first["evaluation_status"] == "unavailable"
    assert second["evaluation_status"] == "unavailable"
    assert third["evaluation_status"] == "unavailable"
    assert fourth["evaluation_status"] == "unavailable"

    # Two normal answers retry once each (4 calls). The third answer is the
    # single 8s/one-model probe. The fourth answer is skipped entirely.
    assert len(calls) == 5
    assert calls[4]["timeout"] == 8.0
    assert calls[4]["max_models"] == 1

    # A skipped evaluation still keeps the transcript so the recruiter can
    # review what the candidate actually said.
    assert fourth["transcript"] == _stt()["transcript"]
    assert fourth["audible"] is True


def test_successful_probe_closes_the_breaker(monkeypatch):
    clock = {"now": 1000.0}
    monkeypatch.setattr(round3.time, "monotonic", lambda: clock["now"])
    calls = []

    def sequence(*args, **kwargs):
        calls.append(kwargs)
        if len(calls) <= 5:
            return _unavailable()
        return _completed()

    for _ in range(4):
        _run_evaluation(monkeypatch, sequence)

    # The cooldown after the failed probe must elapse before the next probe.
    clock["now"] += 61.0
    fifth = _run_evaluation(monkeypatch, sequence)

    assert fifth["evaluation_status"] == "completed"
    assert len(calls) == 6
    assert calls[-1]["max_models"] == 1

    # A normal evaluation after the reset uses the full two-model budget again.
    _run_evaluation(monkeypatch, sequence)
    assert len(calls) == 7
    assert calls[-1]["max_models"] == 2


# ---------------------------------------------------------------------------
# Recruiter rescore
# ---------------------------------------------------------------------------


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

    def update(self, payload):
        self.operation = "update"
        self.payload = payload
        return self

    def upsert(self, payload, on_conflict=None):
        self.operation = "upsert"
        self.payload = payload
        return self

    def execute(self):
        self.client.ops.append((self.table_name, self.operation, self.payload))
        return SimpleNamespace(data=[])


class FakeSupabase:
    def __init__(self):
        self.ops = []

    def table(self, table_name):
        return FakeQuery(self, table_name)


def _manual_review_answer(**overrides):
    answer = {
        "question_id": QUESTION_ID,
        "question_prompt": "Tell me about a migration.",
        "question_category": "behavioral",
        "is_practice": False,
        "evaluation_status": "manual_review",
        "reason_code": "evaluator_unavailable",
        "retryable": False,
        "needs_human_review": True,
        "review_reasons": ["evaluator_unavailable"],
        "transcript": "I led the migration and wrote the post mortem.",
        "scores": {},
        "delivery_metrics": {"word_count": 9},
        "audio_storage_path": f"{ATTEMPT_ID}/audio/{QUESTION_ID}.webm",
        "audio_duration_sec": 24.0,
    }
    answer.update(overrides)
    return answer


def _rescore_env(monkeypatch, answer, *, evaluator=None, client=None):
    client = client or FakeSupabase()
    details = {"answers": {QUESTION_ID: answer}, "served_questions": []}
    calls = {"merge": [], "hr": [], "stt": [], "download": []}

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
    monkeypatch.setattr(
        round3,
        "_load_attempt_answers",
        lambda *a, **k: (details, {QUESTION_ID: dict(answer)}),
    )

    def fake_merge(_supabase, _app_id, qid, record):
        calls["merge"].append(record)
        return {
            "answers": {qid: record},
            "served_questions": [],
            "overall_score": 82.0,
        }

    monkeypatch.setattr(round3, "_merge_answer_into_details", fake_merge)
    monkeypatch.setattr(
        round3,
        "_write_hr_answer_row",
        lambda _supabase, row: calls["hr"].append(row),
    )
    monkeypatch.setattr(
        round3,
        "evaluate_hr_answer_transcript",
        evaluator or (lambda *a, **k: _completed()),
    )
    monkeypatch.setattr(
        round3,
        "download_audio",
        lambda path: calls["download"].append(path) or b"x" * 2000,
    )
    monkeypatch.setattr(
        round3,
        "transcribe_spoken_audio",
        lambda *a, **k: calls["stt"].append(k) or _stt(),
    )
    return client, calls


def test_rescore_is_recruiter_only(monkeypatch):
    monkeypatch.setattr(
        round3,
        "_require_attempt_access",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("candidate must be rejected before attempt lookup")
        ),
    )

    with pytest.raises(HTTPException) as excinfo:
        rescore_hr_answer(
            ATTEMPT_ID,
            QUESTION_ID,
            user={"id": "cand-1", "role": "candidate"},
        )

    assert excinfo.value.status_code == 403


def test_rescore_is_idempotent_for_an_already_scored_answer(monkeypatch):
    answer = _manual_review_answer(
        evaluation_status="completed",
        reason_code="",
        needs_human_review=False,
        review_reasons=[],
        scores={"overall": 80.0},
    )
    calls = {"evaluator": 0}

    def must_not_score(*args, **kwargs):
        calls["evaluator"] += 1
        raise AssertionError("a completed answer must not be re-scored")

    client, _ = _rescore_env(monkeypatch, answer, evaluator=must_not_score)

    result = rescore_hr_answer(
        ATTEMPT_ID,
        QUESTION_ID,
        user={"id": "rec-1", "role": "recruiter"},
    )

    assert result["status"] == "already_scored"
    assert calls["evaluator"] == 0
    assert not client.ops


def test_rescore_uses_the_stored_transcript_and_keeps_an_audit_history(monkeypatch):
    answer = _manual_review_answer(
        rescore_history=[
            {
                "at": "2026-12-01T10:00:00+00:00",
                "by": "rec-0@example.com",
                "previous_evaluation_status": "unavailable",
            }
        ]
    )
    client, calls = _rescore_env(monkeypatch, answer)

    result = rescore_hr_answer(
        ATTEMPT_ID,
        QUESTION_ID,
        user={"id": "rec-1", "email": "rec@example.com", "role": "recruiter"},
    )

    assert result["status"] == "rescored"
    assert result["overall_score"] == 82.0
    assert result["ai_recommendation"] == "Advance"
    assert result["review_required"] is False

    merged = calls["merge"][0]
    assert merged["evaluation_status"] == "completed"
    assert merged["scores"]["overall"] == 82.0
    assert merged["reason_code"] == ""
    assert merged["retryable"] is False
    assert merged["rescored_by"] == "rec@example.com"
    assert len(merged["rescore_history"]) == 2
    assert merged["rescore_history"][-1]["previous_evaluation_status"] == "manual_review"
    assert merged["rescore_history"][-1]["previous_scores"] == {}

    assert calls["hr"][0]["transcript"] == answer["transcript"]
    assert calls["hr"][0]["scores"]["overall"] == 82.0

    round_updates = [
        payload
        for table, operation, payload in client.ops
        if table == "application_rounds" and operation == "update"
    ]
    assert round_updates
    assert round_updates[-1]["score"] == 82.0
    assert round_updates[-1]["details"]["overall_score"] == 82.0
    assert round_updates[-1]["details"]["ai_recommendation"] == "Advance"
    assert round_updates[-1]["details"]["review_required"] is False


def test_rescore_runs_stt_when_the_transcript_is_missing(monkeypatch):
    answer = _manual_review_answer(
        transcript="",
        evaluation_status="unavailable",
        reason_code="stt_unavailable",
        review_reasons=["stt_unavailable"],
    )
    client, calls = _rescore_env(monkeypatch, answer)

    result = rescore_hr_answer(
        ATTEMPT_ID,
        QUESTION_ID,
        user={"id": "rec-1", "role": "recruiter"},
    )

    assert result["status"] == "rescored"
    assert calls["download"] == [answer["audio_storage_path"]]
    assert calls["stt"]
    assert calls["merge"][0]["transcript"] == _stt()["transcript"]
    assert calls["merge"][0]["evaluation_status"] == "completed"


def test_rescore_preserves_the_answer_when_evaluation_still_fails(monkeypatch):
    answer = _manual_review_answer()
    client, calls = _rescore_env(
        monkeypatch, answer, evaluator=lambda *a, **k: _unavailable()
    )

    with pytest.raises(HTTPException) as excinfo:
        rescore_hr_answer(
            ATTEMPT_ID,
            QUESTION_ID,
            user={"id": "rec-1", "role": "recruiter"},
        )

    assert excinfo.value.status_code == 502
    assert not calls["merge"]
    assert not calls["hr"]
    assert not [
        payload
        for table, operation, payload in client.ops
        if table == "application_rounds" and operation == "update"
    ]


def test_rescore_requires_a_transcript_or_a_stored_recording(monkeypatch):
    answer = _manual_review_answer(transcript="", audio_storage_path=None)
    _rescore_env(monkeypatch, answer)

    with pytest.raises(HTTPException) as excinfo:
        rescore_hr_answer(
            ATTEMPT_ID,
            QUESTION_ID,
            user={"id": "rec-1", "role": "recruiter"},
        )

    assert excinfo.value.status_code == 400


def test_manual_score_updates_average_recommendation_and_audit_history(monkeypatch):
    answers = {
        "q0": {"question_id": "q0", "is_practice": True, "evaluation_status": "practice"},
        "q1_4": {"question_id": "q1_4", "evaluation_status": "completed", "transcript": "a", "scores": {"overall": 80.0}},
        "q2_5": _manual_review_answer(
            question_id="q2_5",
            transcript="",
            evaluation_status="manual_review",
            reason_code="stt_unavailable",
            review_reasons=["stt_unavailable"],
            scores={},
        ),
        "q3_3": {"question_id": "q3_3", "evaluation_status": "completed", "transcript": "b", "scores": {"overall": 83.5}},
        "q4_3": {"question_id": "q4_3", "evaluation_status": "completed", "transcript": "c", "scores": {"overall": 80.5}},
        "q5_4": {"question_id": "q5_4", "evaluation_status": "completed", "transcript": "d", "scores": {"overall": 82.6}},
    }
    client = FakeSupabase()
    calls = {"merge": [], "hr": [], "invalidated": 0}
    state = {"answers": dict(answers)}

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
    monkeypatch.setattr(
        round3,
        "_load_attempt_answers",
        lambda *a, **k: ({"answers": state["answers"]}, dict(state["answers"])),
    )

    def fake_merge(_supabase, _app_id, qid, record):
        calls["merge"].append(record)
        state["answers"][qid] = record
        return {
            "answers": dict(state["answers"]),
            "review_reasons": ["stt_unavailable"],
        }

    monkeypatch.setattr(round3, "_merge_answer_into_details", fake_merge)
    monkeypatch.setattr(
        round3,
        "_write_hr_answer_row",
        lambda _supabase, row: calls["hr"].append(row),
    )
    monkeypatch.setattr(
        round3,
        "invalidate_application_list_cache",
        lambda: calls.__setitem__("invalidated", calls["invalidated"] + 1),
    )

    result = manual_score_hr_answer(
        ATTEMPT_ID,
        "q2_5",
        ManualAnswerScorePayload(score=70, reason="Reviewed recording directly."),
        user={"id": "rec-1", "email": "rec@example.com", "role": "recruiter"},
    )

    assert result["status"] == "manual_scored"
    assert result["score"] == 70.0
    assert result["overall_score"] == 79.3
    assert result["ai_recommendation"] == "Advance"
    assert result["review_required"] is False
    assert calls["invalidated"] == 1

    saved = calls["merge"][0]
    assert saved["evaluation_status"] == "manual_scored"
    assert saved["scores"]["overall"] == 70.0
    assert saved["needs_human_review"] is False
    assert saved["review_reasons"] == []
    assert saved["manual_scored_by"] == "rec@example.com"
    assert saved["manual_score_reason"] == "Reviewed recording directly."
    assert saved["rescore_history"][-1]["action"] == "manual_score"
    assert saved["rescore_history"][-1]["manual_score"] == 70.0

    assert calls["hr"][0]["scores"]["overall"] == 70.0
    round_updates = [
        payload
        for table, operation, payload in client.ops
        if table == "application_rounds" and operation == "update"
    ]
    assert round_updates[-1]["score"] == 79.3
    assert round_updates[-1]["details"]["review_required"] is False
    assert round_updates[-1]["details"]["review_reasons"] == []

    # An existing manual score can also be adjusted without overwriting history.
    updated_res = manual_score_hr_answer(
        ATTEMPT_ID,
        "q2_5",
        ManualAnswerScorePayload(score=85, reason="Rechecked clarity"),
        user={"id": "rec-1", "email": "rec@example.com", "role": "recruiter"},
    )
    assert updated_res["score"] == 85.0
    assert updated_res["overall_score"] == 82.3
    assert len(calls["merge"][-1]["rescore_history"]) == 2


def test_manual_score_validates_bounds_role_and_ai_completed_guard(monkeypatch):
    completed_answer = _manual_review_answer(
        evaluation_status="completed",
        transcript="Detailed answer",
        scores={"overall": 81.0},
    )
    _rescore_env(monkeypatch, completed_answer)

    with pytest.raises(HTTPException) as out_of_range:
        manual_score_hr_answer(
            ATTEMPT_ID,
            QUESTION_ID,
            ManualAnswerScorePayload(score=105),
            user={"id": "rec-1", "role": "recruiter"},
        )
    assert out_of_range.value.status_code == 422

    with pytest.raises(HTTPException) as negative:
        manual_score_hr_answer(
            ATTEMPT_ID,
            QUESTION_ID,
            ManualAnswerScorePayload(score=-1),
            user={"id": "rec-1", "role": "recruiter"},
        )
    assert negative.value.status_code == 422

    with pytest.raises(HTTPException) as already_ai:
        manual_score_hr_answer(
            ATTEMPT_ID,
            QUESTION_ID,
            ManualAnswerScorePayload(score=75),
            user={"id": "rec-1", "role": "recruiter"},
        )
    assert already_ai.value.status_code == 400

    with pytest.raises(HTTPException) as candidate_forbidden:
        manual_score_hr_answer(
            ATTEMPT_ID,
            QUESTION_ID,
            ManualAnswerScorePayload(score=75),
            user={"id": "cand-1", "role": "candidate"},
        )
    assert candidate_forbidden.value.status_code == 403
