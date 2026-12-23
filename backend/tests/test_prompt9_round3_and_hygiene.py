import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from backend.routers import round3
from backend.scoring_config import derive_round3_recommendation
from backend.services.applications import (
    _round3_offer_gate_reason,
    _round3_offer_override_required,
)
from backend.utils import llm_client


# ---------------------------------------------------------------------------
# R3-07: Server-measured duration via STT overrides untrusted client duration
# ---------------------------------------------------------------------------


def test_r3_07_real_audio_ignores_forged_short_client_duration_and_uses_stt(monkeypatch):
    monkeypatch.setattr(
        round3,
        "get_settings",
        lambda: SimpleNamespace(
            gemini_api_key="test-key",
            round3_answer_budget_seconds=30.0,
            round3_stt_timeout_seconds=10.0,
            round3_stt_max_attempts=1,
            round3_llm_timeout_seconds=10.0,
            round3_llm_max_models=1,
            round3_llm_max_retries=0,
            round3_evaluator_probe_timeout_seconds=8.0,
            stt_min_confidence=0.80,
            stt_max_unclear_ratio=0.25,
        ),
    )
    stt_mock = lambda *a, **k: {
        "status": "ok",
        "audible": True,
        "transcript": "I led the distributed cache migration and reduced tail latency.",
        "word_count": 10,
        "duration_sec": 14.2,
        "wpm": 42.3,
        "confidence": 0.96,
        "unclear_ratio": 0.0,
        "language": "en",
        "audio_quality": "good",
        "provider": "deepgram",
        "model": "nova-3",
    }
    monkeypatch.setattr(round3, "transcribe_spoken_audio", stt_mock)
    monkeypatch.setattr(
        round3,
        "evaluate_hr_answer_transcript",
        lambda *a, **k: {
            "transcript": a[0],
            "audible": True,
            "evidence_quotes": ["reduced tail latency"],
            "evidence_quotes_dropped": 0,
            "scores": {"relevance": 82.0, "clarity": 80.0, "behavioral": 84.0, "overall": 82.0},
            "delivery_metrics": {"duration_sec": k.get("duration_sec", 0.0), "word_count": 10, "wpm": 42.3},
            "ai_reasoning": "Solid concrete example.",
            "strengths": ["Clear outcome"],
            "improvements": [],
            "injection_attempt": False,
            "needs_human_review": False,
            "evaluation_status": "completed",
        },
    )

    real_sized_audio = b"\x1a\x45\xdf\xa3" + b"A" * 8000
    res = round3._evaluate_answer_with_ai(
        audio_bytes=real_sized_audio,
        mime_type="audio/webm",
        question_prompt="Tell me about a system migration.",
        category="behavioral",
        duration_sec=1.0,  # Forged/zero client duration on real clip
    )

    assert res["evaluation_status"] == "completed"
    assert res["delivery_metrics"]["duration_sec"] == 14.2


def test_r3_07_stt_short_duration_rejects_forged_long_client_duration(monkeypatch):
    monkeypatch.setattr(
        round3,
        "get_settings",
        lambda: SimpleNamespace(
            gemini_api_key="test-key",
            round3_answer_budget_seconds=30.0,
            round3_stt_timeout_seconds=10.0,
            round3_stt_max_attempts=1,
            round3_llm_timeout_seconds=10.0,
            round3_llm_max_models=1,
            round3_llm_max_retries=0,
            round3_evaluator_probe_timeout_seconds=8.0,
            stt_min_confidence=0.80,
            stt_max_unclear_ratio=0.25,
        ),
    )
    monkeypatch.setattr(
        round3,
        "transcribe_spoken_audio",
        lambda *a, **k: {
            "status": "ok",
            "audible": True,
            "transcript": "uh ok yeah test",
            "word_count": 4,
            "duration_sec": 1.4,  # Real measured duration < 3.0s
            "wpm": 171.0,
            "confidence": 0.9,
            "unclear_ratio": 0.0,
            "language": "en",
            "audio_quality": "good",
        },
    )

    real_sized_audio = b"\x1a\x45\xdf\xa3" + b"A" * 8000
    res = round3._evaluate_answer_with_ai(
        audio_bytes=real_sized_audio,
        mime_type="audio/webm",
        question_prompt="Tell me about yourself.",
        category="intro",
        duration_sec=25.0,  # Client forged long duration
    )

    assert res["evaluation_status"] == "unavailable"
    assert res["reason_code"] == "too_short"


# ---------------------------------------------------------------------------
# R3-08: NaN score guard + injection_attempt forces Hold & offer override
# ---------------------------------------------------------------------------


def test_r3_08_nan_dimension_score_never_clamps_to_100():
    result = round3._process_hr_evaluation_output(
        parsed={
            "transcript": "I solved the database deadlock by ordering lock acquisition.",
            "audible": True,
            "scores": {"relevance": "nan", "clarity": 80.0, "behavioral": 80.0},
            "evidence_quotes": ["ordering lock acquisition"],
            "reasoning": "Mixed",
            "strengths": [],
            "improvements": [],
            "injection_attempt": False,
        },
        duration_sec=15.0,
        verbatim_transcript="I solved the database deadlock by ordering lock acquisition.",
    )
    assert result["scores"]["relevance"] == 0.0
    assert result["scores"]["overall"] < 55.0


def test_r3_08_injection_attempt_forces_hold_and_offer_override():
    answers = {
        "q1": {
            "question_id": "q1",
            "evaluation_status": "completed",
            "scores": {"overall": 88.0},
            "injection_attempt": True,
            "needs_human_review": True,
        }
    }
    assert derive_round3_recommendation(88.0, answers) == "Hold"

    high_score_injected_round = {
        "round_number": 3,
        "score": 88.0,
        "round_status": "Under Review",
        "completed_at": "2026-12-22T10:00:00+00:00",
        "details": {
            "overall_score": 88.0,
            "round_status": "Under Review",
            "completed_at": "2026-12-22T10:00:00+00:00",
            "review_reasons": ["injection_attempt"],
            "answers": answers,
            "proctoring": {"risk_score": 0, "severity": "SAFE"},
        },
    }
    assert _round3_offer_override_required(high_score_injected_round) is True
    gate_msg = _round3_offer_gate_reason(high_score_injected_round, override_reason="")
    assert gate_msg and "injection" in gate_msg.lower()
    assert _round3_offer_gate_reason(high_score_injected_round, override_reason="Reviewed transcript manually") is None


# ---------------------------------------------------------------------------
# R3-10: Candidate endpoints scrub internal evaluation & proctoring PII
# ---------------------------------------------------------------------------


class _FakeQuery:
    def __init__(self, rows):
        self._rows = list(rows)

    def select(self, *args, **kwargs):
        return self

    def eq(self, col, val):
        self._rows = [r for r in self._rows if str(r.get(col)) == str(val)]
        return self

    def order(self, *args, **kwargs):
        return self

    def limit(self, n):
        self._rows = self._rows[:n]
        return self

    def execute(self):
        return SimpleNamespace(data=list(self._rows))


class _FakeSupabaseR3Privacy:
    def __init__(self):
        self.tables = {
            "applications": [
                {
                    "id": "app-1",
                    "candidate_id": "cand-1",
                    "job_role_id": "job-1",
                    "current_stage": "Interview",
                    "decision_status": "Shortlisted",
                    "job_roles": {"title": "Backend Engineer"},
                }
            ],
            "hr_attempts": [
                {
                    "id": "att-1",
                    "application_id": "app-1",
                    "candidate_id": "cand-1",
                    "status": "completed",
                    "overall_score": 78.0,
                }
            ],
            "hr_answers": [
                {
                    "attempt_id": "att-1",
                    "question_id": "q1",
                    "transcript": "I built resilient pipelines.",
                    "score": 78.0,
                    "audio_storage_path": "att-1/audio/q1.webm",
                }
            ],
            "application_rounds": [
                {
                    "application_id": "app-1",
                    "round_number": 3,
                    "score": 78.0,
                    "round_status": "Under Review",
                    "completed_at": "2026-12-22T10:00:00+00:00",
                    "details": {
                        "attempt_id": "att-1",
                        "completed_at": "2026-12-22T10:00:00+00:00",
                        "round_status": "Under Review",
                        "final_decision": "Passed",
                        "finalized_by": "recruiter@company.com",
                        "finalized_at": "2026-12-22T11:00:00+00:00",
                        "answers": {
                            "q1": {
                                "question_id": "q1",
                                "question_prompt": "Tell me about yourself.",
                                "question_category": "intro",
                                "evaluation_status": "completed",
                                "transcript": "I built resilient pipelines.",
                                "scores": {"relevance": 78, "clarity": 78, "behavioral": 78, "overall": 78},
                                "ai_reasoning": "Internal recruiter AI note",
                                "evidence_quotes": ["built resilient pipelines"],
                                "strengths": ["Clear"],
                                "improvements": ["More metrics"],
                                "audio_storage_path": "att-1/audio/q1.webm",
                                "rescore_history": [{"by": "recruiter@company.com"}],
                                "transcript_meta": {"request_id": "dg-req-1"},
                            }
                        },
                    },
                }
            ],
            "proctor_events": [
                {
                    "attempt_id": "att-1",
                    "event_type": "PHONE_DETECTED",
                    "severity": "HIGH",
                    "kind": "violation",
                    "snapshot_path": "att-1/snapshots/phone.jpg",
                }
            ],
            "job_roles": [{"id": "job-1", "title": "Backend Engineer"}],
        }

    def table(self, name):
        return _FakeQuery(self.tables.get(name, []))


def test_r3_10_candidate_blocked_from_proctoring_and_internal_fields_stripped(monkeypatch):
    fake_db = _FakeSupabaseR3Privacy()
    monkeypatch.setattr(round3, "get_supabase", lambda: fake_db)
    monkeypatch.setattr(round3, "create_signed_audio_url", lambda *a, **k: "https://signed/audio")
    monkeypatch.setattr(round3, "create_signed_audio_urls", lambda paths, **k: {p: "https://signed/audio" for p in paths})
    monkeypatch.setattr(round3, "create_signed_snapshot_urls", lambda paths, **k: {p: "https://signed/snap" for p in paths})
    monkeypatch.setattr(round3, "create_signed_snapshot_url", lambda *a, **k: "https://signed/snap")

    candidate_user = {"user_id": "cand-1", "email": "cand@example.com", "role": "candidate"}
    recruiter_user = {"user_id": "rec-1", "email": "recruiter@company.com", "role": "recruiter"}

    # 1. Proctoring endpoint refuses candidates
    with pytest.raises(HTTPException) as exc_info:
        round3._get_attempt_proctoring_report_sync("att-1", candidate_user)
    assert exc_info.value.status_code == 403

    # 2. Candidate /answers hides AI reasoning, evidence quotes, rescore history, transcript_meta
    cand_answers = round3.get_attempt_answers("att-1", candidate_user)
    assert len(cand_answers) == 1
    assert "ai_reasoning" not in cand_answers[0]
    assert "evidence_quotes" not in cand_answers[0]
    assert "rescore_history" not in cand_answers[0]
    assert "transcript_meta" not in cand_answers[0]

    # 3. Candidate /report hides finalized_by, proctoring details/snapshots, and AI reasoning
    cand_report = round3.get_hr_application_report("app-1", candidate_user)
    assert "finalized_by" not in cand_report
    assert "proctoring" not in cand_report
    assert all("ai_reasoning" not in a and "evidence_quotes" not in a for a in cand_report.get("answers", []))

    # 4. Recruiter /report retains full internal fields
    rec_report = round3.get_hr_application_report("app-1", recruiter_user)
    assert rec_report["finalized_by"] == "recruiter@company.com"
    assert rec_report["proctoring"]["events_count"] == 1


# ---------------------------------------------------------------------------
# CROSS-13 & CROSS-14: Case-insensitive transient errors + PII-safe LLM log
# ---------------------------------------------------------------------------


def test_cross_13_transient_error_detection_is_case_insensitive():
    assert llm_client._is_transient_error(RuntimeError("TimeoutError during Gemini request")) is True
    assert llm_client._is_transient_error(RuntimeError("Handshake Operation Timed Out")) is True
    assert llm_client._is_transient_error(RuntimeError("Invalid API key 401")) is False


def test_cross_14_llm_audit_log_redacts_raw_output_and_error_details(tmp_path, monkeypatch):
    log_path = tmp_path / "llm_calls.jsonl"
    monkeypatch.setattr(llm_client, "LLM_LOG_PATH", log_path)

    secret_text = "CONFIDENTIAL_CANDIDATE_RESUME_TEXT_SAROJ_99999"
    llm_client._log_llm_call(
        purpose="round1_extract",
        model_used="gemini-2.5-flash",
        prompt_version="v1",
        latency_ms=123.4,
        success=False,
        raw_output=secret_text,
        input_hash="abc123",
        attempt_count=1,
        error="Gemini failed on candidate SSN 123-45-6789",
    )

    written = log_path.read_text(encoding="utf-8")
    assert secret_text not in written
    assert "123-45-6789" not in written
    entry = json.loads(written.strip())
    assert entry["raw_output_length"] == len(secret_text)
    assert entry["raw_output_sha256"]
    assert "raw_output" not in entry


def test_require_application_access_retries_transient_winerror_10035(monkeypatch):
    attempts = {"count": 0}

    class _Query:
        def select(self, *_a, **_k):
            return self

        def eq(self, *_a, **_k):
            return self

        def limit(self, *_a, **_k):
            return self

        def execute(self):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise RuntimeError("[WinError 10035] A non-blocking socket operation could not be completed immediately")
            return SimpleNamespace(
                data=[
                    {
                        "id": "app-1",
                        "candidate_id": "cand-1",
                        "current_stage": "Interview",
                        "decision_status": "Shortlisted",
                    }
                ]
            )

    class _FakeSupabase:
        def table(self, _name):
            return _Query()

    monkeypatch.setattr(round3, "get_supabase", lambda: _FakeSupabase())
    monkeypatch.setattr(round3.time, "sleep", lambda _s: None)

    app = round3._require_application_access(
        "app-1",
        {"user_id": "cand-1", "role": "candidate"},
    )
    assert app["id"] == "app-1"
    assert attempts["count"] == 2
