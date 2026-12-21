"""Unit and integration tests for the proctoring risk scorer and endpoints."""

from unittest.mock import MagicMock, patch
import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from backend.routers.round3 import ingest_proctoring_events
from backend.schemas.round3 import ProctorEventBatchRequest, ProctorEventItem
from backend.services.proctoring_config import (
    DEFAULT_VIOLATION_WEIGHTS,
    MAX_EPISODES_PER_TYPE,
    MAX_RISK_SCORE,
    resolve_severity,
)
from backend.services.risk_scorer import calculate_proctoring_risk


def test_severity_boundaries():
    assert resolve_severity(0) == "SAFE"
    assert resolve_severity(20) == "SAFE"
    assert resolve_severity(21) == "LOW"
    assert resolve_severity(40) == "LOW"
    assert resolve_severity(41) == "MEDIUM"
    assert resolve_severity(60) == "MEDIUM"
    assert resolve_severity(61) == "HIGH"
    assert resolve_severity(80) == "HIGH"
    assert resolve_severity(81) == "CRITICAL"
    assert resolve_severity(100) == "CRITICAL"


def test_risk_scorer_weights_and_diminishing_repeats():
    # 1 episode of FACE_MISSING (weight 30) -> 30 pts (LOW)
    events = [{"event_type": "FACE_MISSING", "kind": "violation"}]
    score, severity, summary = calculate_proctoring_risk(events)
    assert score == 30
    assert severity == "LOW"
    assert summary["breakdown"]["FACE_MISSING"]["counted_episodes"] == 1

    # 2 episodes of FACE_MISSING -> 60 pts (MEDIUM)
    events = [
        {"event_type": "FACE_MISSING", "kind": "violation"},
        {"event_type": "FACE_MISSING", "kind": "violation"},
    ]
    score, severity, summary = calculate_proctoring_risk(events)
    assert score == 60
    assert severity == "MEDIUM"
    assert summary["breakdown"]["FACE_MISSING"]["counted_episodes"] == 2

    # 5 episodes of FACE_MISSING -> capped at MAX_EPISODES_PER_TYPE (2) = 60 pts
    events = [{"event_type": "FACE_MISSING", "kind": "violation"} for _ in range(5)]
    score, severity, summary = calculate_proctoring_risk(events)
    assert score == 60
    assert severity == "MEDIUM"
    assert summary["breakdown"]["FACE_MISSING"]["total_count"] == 5
    assert summary["breakdown"]["FACE_MISSING"]["counted_episodes"] == 2


def test_risk_scorer_cap_at_100():
    # PHONE_DETECTED (2 * 50 = 100) + MULTIPLE_PERSONS (2 * 40 = 80) = 180 raw
    events = [
        {"event_type": "PHONE_DETECTED", "kind": "violation"},
        {"event_type": "PHONE_DETECTED", "kind": "violation"},
        {"event_type": "MULTIPLE_PERSONS", "kind": "violation"},
        {"event_type": "MULTIPLE_PERSONS", "kind": "violation"},
    ]
    score, severity, summary = calculate_proctoring_risk(events)
    assert score == 100
    assert severity == "CRITICAL"
    assert summary["raw_score"] == 180


def test_risk_scorer_ignores_interval_snapshots():
    # Routine interval snapshots have kind='interval' and shouldn't add penalties
    events = [
        {"event_type": "INTERVAL_SNAPSHOT", "kind": "interval"},
        {"event_type": "WEBCAM_CHECK", "kind": "system"},
        {"event_type": "TAB_SWITCH", "kind": "direct"},
    ]
    score, severity, summary = calculate_proctoring_risk(events)
    # Only TAB_SWITCH (weight 10) should count
    assert score == 10
    assert severity == "SAFE"
    assert "INTERVAL_SNAPSHOT" not in summary["breakdown"]
    assert "TAB_SWITCH" in summary["breakdown"]


def test_events_endpoint_validation_and_status():
    mock_user = {"id": "test-user-uuid", "role": "candidate"}

    # 1. Pydantic validation: invalid payload raises ValidationError
    with pytest.raises(ValidationError):
        ProctorEventItem(event_type="")

    with pytest.raises(ValidationError):
        ProctorEventItem(event_type="TAB_SWITCH", duration_seconds=-5.0)

    valid_batch = ProctorEventBatchRequest(
        events=[
            ProctorEventItem(
                event_type="TAB_SWITCH",
                severity="LOW",
                duration_seconds=0.0,
                confidence=1.0,
                kind="direct",
            )
        ]
    )

    # 2. Reject events for attempts that are not in_progress (e.g. 'completed')
    mock_completed_attempt = {"id": "attempt-1", "status": "completed"}
    with patch("backend.routers.round3._require_attempt_access", return_value=mock_completed_attempt):
        with pytest.raises(HTTPException) as exc_info:
            ingest_proctoring_events("attempt-1", valid_batch, mock_user)
        assert exc_info.value.status_code == 409
        assert "Cannot log proctoring events" in exc_info.value.detail

    # 3. Successful ingestion for active in_progress attempt
    mock_active_attempt = {"id": "attempt-1", "status": "in_progress"}
    mock_supabase = MagicMock()
    with patch("backend.routers.round3._require_attempt_access", return_value=mock_active_attempt):
        with patch("backend.routers.round3.get_supabase", return_value=mock_supabase):
            result = ingest_proctoring_events("attempt-1", valid_batch, mock_user)
            assert result["status"] == "ok"
            assert result["received"] == 1
            assert result["types"]["TAB_SWITCH"] == 1


def test_get_hr_questions_endpoint():
    from backend.routers.round3 import get_hr_questions

    mock_user = {"id": "test-candidate", "role": "candidate"}
    with patch("backend.routers.round3.get_supabase") as mock_sb:
        mock_sb.side_effect = Exception("DB offline")
        questions = get_hr_questions(user=mock_user)
        assert len(questions) == 6
        assert questions[0]["id"] == "q0"
        assert questions[0]["is_practice"] is True


def test_answer_submission_and_evaluation():
    import asyncio
    from io import BytesIO
    from fastapi import UploadFile
    from backend.routers.round3 import submit_hr_answer

    mock_user = {"id": "test-candidate", "role": "candidate"}
    mock_attempt = {"id": "test-attempt-uuid", "status": "in_progress", "application_id": "app-uuid"}

    fake_audio_bytes = b"RIFF....WAVEfmt ....data...."
    upload_file = UploadFile(
        filename="answer.webm",
        file=BytesIO(fake_audio_bytes),
        headers={"content-type": "audio/webm"},
    )

    mock_eval = {
        "transcript": "A structured answer.",
        "scores": {"relevance": 82.0, "clarity": 84.0, "behavioral": 80.0, "overall": 82.0},
        "delivery_metrics": {"duration_sec": 45.0},
        "ai_reasoning": "Clear and relevant.",
        "strengths": ["Structured response"],
        "improvements": [],
        "evaluation_status": "completed",
    }

    from backend.routers import round3
    from backend.services import round3_worker

    captured = {}

    def fake_persist(supabase, application_id, question_id, record, now_str=None):
        captured["record"] = record
        return {"answers": {question_id: record}}

    with patch("backend.routers.round3._require_attempt_access", return_value=mock_attempt):
        with patch("backend.routers.round3._evaluate_answer_with_ai", return_value=mock_eval):
            with patch("backend.routers.round3.upload_audio", return_value="test-attempt-uuid/audio/q1.webm"):
                with patch("backend.routers.round3.create_signed_audio_url", return_value="https://storage.supabase.co/signed/q1.webm"):
                    with patch("backend.routers.round3.get_supabase", return_value=MagicMock()):
                        with patch("backend.routers.round3._find_stored_answer", return_value=None):
                            with patch("backend.routers.round3._persist_answer_record_strict", side_effect=fake_persist):
                                res = submit_hr_answer(
                                    attempt_id="test-attempt-uuid",
                                    question_id="q1",
                                    duration_sec=45.0,
                                    audio=upload_file,
                                    user=mock_user,
                                )

                            assert res["status"] == "accepted"
                            assert res["question_id"] == "q1"
                            # The upload response must not carry a signed audio URL;
                            # recruiters get those from the report endpoint.
                            assert "audio_url" not in res
                            # Ingest returns before STT/LLM evaluation runs.
                            assert res["evaluation"]["evaluation_status"] == "received"
                            assert res["evaluation"]["scores"] == {}
                            assert res["evaluation"]["recording_saved"] is True
                            assert captured["record"]["evaluation_status"] == "received"
                            assert captured["record"]["audio_storage_path"] == "test-attempt-uuid/audio/q1.webm"

                            # The background worker performs STT/evaluation later.
                            with patch("backend.routers.round3.download_audio", return_value=fake_audio_bytes):
                                outcome, eval_result = round3_worker.evaluate_answer_record(
                                    MagicMock(), captured["record"]
                                )
                            assert outcome == "done"
                            assert eval_result["evaluation_status"] == "completed"
                            assert eval_result["scores"]["overall"] == 82.0
                            assert eval_result["transcript"] == "A structured answer."
                            completed = round3._apply_eval_to_record(
                                captured["record"], eval_result
                            )
                            assert completed["evaluation_status"] == "completed"
                            assert completed["scores"]["overall"] == 82.0
