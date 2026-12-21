"""Regression tests for candidate payload sanitization and proctoring dedup."""

from backend.services.applications import (
    _application_summary,
    _candidate_visible_hr_attempt,
    _normalize_round3_row,
    _sanitize_event_for_candidate,
)
from backend.services.quiz_service import (
    _candidate_safe_questions,
    _candidate_safe_quiz_details,
)
from backend.services.risk_scorer import calculate_proctoring_risk


def test_candidate_safe_quiz_details_strips_answer_keys_and_solutions():
    details = {
        "questions": [{"id": "q_1", "correct_index": 2}],
        "solutions": {"q_1": {"correct_index": 2}},
        "breakdown": [
            {
                "id": "q_1",
                "correct_index": 2,
                "explanation": "Because it is correct.",
                "hidden_test_cases": [{"input": "secret"}],
                "test_cases": [{"input": "secret"}],
                "is_correct": True,
                "selected_index": 0,
            }
        ],
        "score": 91,
        "generation_status": "ready",
        "expires_at": "2026-01-01T00:00:00+00:00",
    }

    safe = _candidate_safe_quiz_details(details)

    assert "solutions" not in safe
    assert "questions" not in safe
    assert "score" not in safe
    assert safe["generation_status"] == "ready"
    assert safe["expires_at"] == "2026-01-01T00:00:00+00:00"

    breakdown = safe["breakdown"][0]
    assert breakdown["is_correct"] is True
    assert breakdown["selected_index"] == 0
    for key in ("correct_index", "explanation", "hidden_test_cases", "test_cases"):
        assert key not in breakdown


def test_candidate_safe_questions_strips_grading_fields():
    questions = [
        {
            "id": "q_1",
            "options": ["a", "b"],
            "correct_index": 1,
            "correct_answer": "b",
            "answer_key": "b",
            "explanation": "Because b.",
            "solution": "print('b')",
            "hidden_test_cases": [{"input": "secret"}],
        }
    ]

    safe = _candidate_safe_questions(questions)

    assert safe[0]["id"] == "q_1"
    assert safe[0]["options"] == ["a", "b"]
    for key in (
        "correct_index",
        "correct_answer",
        "answer_key",
        "explanation",
        "solution",
        "hidden_test_cases",
    ):
        assert key not in safe[0]


def test_application_summary_sanitizes_round_details():
    application = {
        "id": "app-1",
        "job_role_id": "role-1",
        "decision_status": "Shortlisted",
        "current_stage": "Technical Quiz",
        "current_round_number": 2,
        "overall_score": 80,
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    rounds = [
        {
            "round_number": 2,
            "round_status": "Pending",
            "score": None,
            "details": {
                "questions": [{"id": "q_1", "correct_index": 1}],
                "solutions": {"q_1": {"correct_index": 1}},
                "generation_status": "ready",
            },
        }
    ]

    summary = _application_summary(application, None, None, rounds)

    round_details = summary["rounds"][0]["details"]
    assert "questions" not in round_details
    assert "solutions" not in round_details
    assert round_details["generation_status"] == "ready"


def test_normalize_round3_row_applies_current_pass_policy():
    row = {
        "round_number": 3,
        "round_status": "In Progress",
        "score": 69.9,
        "pass_mark": 75,
        "completed_at": "2026-11-27T12:19:42+00:00",
        "details": {
            "answers": {
                "q0": {"is_practice": True, "scores": {}},
                "q1": {"scores": {"overall": 69.9}, "question_category": "behavioral"},
            },
            "ai_recommendation": "Hold",
        },
    }

    normalized = _normalize_round3_row(row)

    assert normalized["round_status"] == "Under Review"
    assert normalized["pass_mark"] == 65.0
    assert normalized["details"]["ai_recommendation"] == "Advance"
    # The stored row is not mutated.
    assert row["round_status"] == "In Progress"
    assert row["pass_mark"] == 75


def test_application_summary_normalizes_existing_round3_row():
    application = {
        "id": "app-1",
        "job_role_id": "role-1",
        "decision_status": "Shortlisted",
        "current_stage": "Interview",
        "current_round_number": 3,
        "overall_score": 80,
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    rounds = [
        {
            "round_number": 3,
            "round_status": "In Progress",
            "score": 69.9,
            "pass_mark": 75,
            "completed_at": "2026-11-27T12:19:42+00:00",
            "details": {
                "answers": {
                    "q1": {"scores": {"overall": 69.9}, "question_category": "behavioral"},
                },
            },
        }
    ]

    summary = _application_summary(application, None, None, rounds)
    round_3 = summary["rounds"][0]

    assert round_3["round_status"] == "Under Review"
    assert round_3["pass_mark"] == 65.0
    assert round_3["details"]["ai_recommendation"] == "Advance"


def test_candidate_hides_abandoned_and_disqualified_attempts():
    abandoned = {
        "id": "old-attempt",
        "status": "abandoned",
        "overall_score": 80.3,
        "integrity_score": 100,
    }
    disqualified = {**abandoned, "id": "dq-attempt", "status": "disqualified"}

    assert _candidate_visible_hr_attempt(abandoned) is None
    assert _candidate_visible_hr_attempt(disqualified) is None


def test_candidate_keeps_active_attempt_but_strips_internal_fields():
    active = {
        "id": "active-attempt",
        "status": "in_progress",
        "recruiter_notes": "internal",
        "recruiter_override": {"reason": "internal"},
        "integrity_score": 100,
    }

    visible = _candidate_visible_hr_attempt(active)

    assert visible["id"] == "active-attempt"
    assert visible["status"] == "in_progress"
    assert "recruiter_notes" not in visible
    assert "recruiter_override" not in visible
    assert "integrity_score" not in visible
    assert _candidate_visible_hr_attempt(None) is None


def test_event_sanitizer_keeps_candidate_context_only():
    event = {
        "id": "evt-1",
        "action": "status_changed",
        "from_status": "Shortlisted",
        "to_status": "Interview",
        "metadata": {
            "reason": "Strong technical assessment.",
            "stage": "Interview",
            "note": "Scheduled for Thursday.",
            "message": "Please check your email.",
            "model": "gemini-2.5-flash",
            "ats_score": 91.4,
            "recruiter_id": "user-secret",
        },
    }

    cleaned = _sanitize_event_for_candidate(event)

    assert cleaned["action"] == "status_changed"
    assert cleaned["to_status"] == "Interview"
    assert cleaned["metadata"] == {
        "reason": "Strong technical assessment.",
        "stage": "Interview",
        "note": "Scheduled for Thursday.",
        "message": "Please check your email.",
    }


def test_event_sanitizer_tolerates_missing_or_non_dict_metadata():
    cleaned = _sanitize_event_for_candidate({"id": "evt-2", "metadata": "legacy"})

    assert "metadata" not in cleaned

    no_metadata = _sanitize_event_for_candidate({"id": "evt-3"})
    assert "metadata" not in no_metadata


def test_risk_scorer_collapses_update_events_for_same_episode():
    events = [
        {
            "event_type": "FACE_MISSING",
            "kind": "violation",
            "timestamp": "2026-01-01T00:00:00Z",
            "duration_seconds": 2.0,
            "is_update": False,
        },
        {
            "event_type": "FACE_MISSING",
            "kind": "violation",
            "timestamp": "2026-01-01T00:00:00Z",
            "duration_seconds": 5.0,
            "is_update": "true",
        },
    ]

    score, severity, summary = calculate_proctoring_risk(events)

    assert score == 30
    assert severity == "LOW"
    assert summary["breakdown"]["FACE_MISSING"]["total_count"] == 1
    assert summary["breakdown"]["FACE_MISSING"]["durations"] == [5.0]
