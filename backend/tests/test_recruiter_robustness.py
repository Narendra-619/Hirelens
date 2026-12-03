from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

import backend.services.applications as apps


def test_rejection_purge_meta_handles_naive_and_aware_datetimes():
    now = datetime.now(timezone.utc)
    
    # 1. Fresh rejected application (1 hour ago) -> not expired, ~47h remaining
    fresh_ts = (now - timedelta(hours=1)).isoformat()
    app_fresh = {"decision_status": "Rejected", "updated_at": fresh_ts}
    is_expired, hours = apps._get_rejection_purge_meta(app_fresh)
    assert is_expired is False
    assert hours is not None
    assert 46.0 <= hours <= 48.0

    # 2. Old rejected application (50 hours ago) -> expired, 0h
    old_ts = (now - timedelta(hours=50)).isoformat()
    app_old = {"decision_status": "Rejected", "updated_at": old_ts}
    is_expired, hours = apps._get_rejection_purge_meta(app_old)
    assert is_expired is True
    assert hours == 0.0

    # 3. Naive datetime string (without Z or offset)
    naive_str = "2026-11-04 10:00:00"
    app_naive = {"decision_status": "Rejected", "updated_at": naive_str}
    # Should not raise TypeError: can't subtract offset-naive and offset-aware datetimes
    is_expired, hours = apps._get_rejection_purge_meta(app_naive)
    assert isinstance(is_expired, bool)

    # 4. Non-rejected application -> not expired, None
    app_active = {"decision_status": "Shortlisted", "updated_at": fresh_ts}
    is_expired, hours = apps._get_rejection_purge_meta(app_active)
    assert is_expired is False
    assert hours is None


def test_list_recruiter_applications_handles_none_ids_and_missing_data():
    sample_apps = [
        {
            "id": "app-1",
            "candidate_id": "cand-1",
            "job_role_id": "role-1",
            "job_roles": {"id": "role-1", "title": "Full Stack Developer", "slug": "full-stack"},
            "profiles": {"id": "cand-1", "full_name": "Alice Candidate", "email": "alice@example.com"},
            "decision_status": "Submitted",
            "current_stage": "ATS",
            "current_round_number": 1,
            "overall_score": 85.0,
            "created_at": "2026-11-04T12:00:00Z",
            "updated_at": "2026-11-04T12:00:00Z",
        },
        {
            "id": "app-2",
            "candidate_id": None,  # Candidate ID is None
            "job_role_id": None,   # Job Role ID is None
            "job_roles": None,
            "profiles": None,
            "decision_status": "On Hold",
            "current_stage": "ATS",
            "current_round_number": 1,
            "overall_score": None,
            "created_at": "2026-11-04T12:00:00Z",
            "updated_at": "2026-11-04T12:00:00Z",
        },
    ]

    def mock_table(table_name):
        mock = MagicMock()
        if table_name == "applications":
            mock.select.return_value.is_.return_value.order.return_value.execute.return_value.data = sample_apps
        elif table_name == "job_roles":
            mock.select.return_value.in_.return_value.execute.return_value.data = [
                {"id": "role-1", "title": "Full Stack Developer", "slug": "full-stack"}
            ]
        elif table_name == "profiles":
            mock.select.return_value.in_.return_value.execute.return_value.data = [
                {"id": "cand-1", "full_name": "Alice Candidate", "email": "alice@example.com"}
            ]
        elif table_name == "resume_analyses":
            mock.select.return_value.in_.return_value.execute.return_value.data = [
                {"application_id": "app-1", "ats_score": 85.0, "missing_skills": ["Docker"]}
            ]
        return mock

    mock_supabase = MagicMock()
    mock_supabase.table.side_effect = mock_table

    with patch.object(apps, "get_supabase", return_value=mock_supabase):
        result = apps.list_recruiter_applications()
        assert result["total"] == 2
        assert len(result["items"]) == 2
        app1 = next(item for item in result["items"] if item["id"] == "app-1")
        assert app1["role_title"] == "Full Stack Developer"
        assert app1["candidate"]["full_name"] == "Alice Candidate"
        # app-2 should have gracefully handled None role and candidate
        app2 = next(item for item in result["items"] if item["id"] == "app-2")
        assert app2["role_title"] == "Unknown role"
        assert app2["candidate"]["full_name"] is None


def test_recruiter_stats_handles_malformed_and_none_scores():
    recent_now = datetime.now(timezone.utc).isoformat()
    sample_apps = [
        {"decision_status": "Shortlisted", "overall_score": "88.5", "updated_at": recent_now},
        {"decision_status": "Submitted", "overall_score": None, "updated_at": recent_now},
        {"decision_status": "Rejected", "overall_score": "invalid", "updated_at": recent_now},
    ]
    mock_supabase = MagicMock()
    mock_supabase.table.return_value.select.return_value.is_.return_value.execute.return_value.data = sample_apps

    with patch.object(apps, "get_supabase", return_value=mock_supabase):
        stats = apps.recruiter_stats()
        assert stats["total"] == 3
        assert stats["shortlisted"] == 1
        assert stats["submitted"] == 1
        assert stats["rejected"] == 1
        assert stats["average_score"] == 88.5


def test_get_application_detail_synthesizes_baseline_report_when_analysis_is_missing():
    app_data = {
        "id": "app-test",
        "candidate_id": "cand-test",
        "job_role_id": "role-test",
        "decision_status": "Submitted",
        "current_stage": "ATS",
        "current_round_number": 1,
        "overall_score": 75.0,
        "created_at": "2026-11-04T12:00:00Z",
        "updated_at": "2026-11-04T12:00:00Z",
    }
    user = {"user_id": "recruiter-1", "role": "recruiter"}

    with patch.object(apps, "fetch_application", return_value=app_data), \
         patch.object(apps, "fetch_role", return_value={"id": "role-test", "title": "DevOps Engineer", "skills_required": ["Docker", "Kubernetes"]}), \
         patch.object(apps, "_fetch_analysis", return_value=None), \
         patch.object(apps, "_fetch_resume", return_value=None), \
         patch.object(apps, "_fetch_rounds", return_value=[]), \
         patch.object(apps, "_fetch_events", return_value=[]), \
         patch.object(apps, "_fetch_profile", return_value={"id": "cand-test", "full_name": "Test Candidate"}), \
         patch.object(apps, "_fetch_notes", return_value=[]):

        detail = apps.get_application_detail("app-test", user, recruiter_view=True)
        assert detail["application"]["overall_score"] == 75.0
        assert detail["analysis"] is not None
        assert detail["analysis"]["ats_score"] == 75.0
        assert "Docker" in detail["analysis"]["matched_skills"]
        assert len(detail["analysis"]["strengths"]) > 0
        assert detail["candidate"]["full_name"] == "Test Candidate"


def test_promote_candidate_to_round_3():
    app_data = {
        "id": "app-promote-1",
        "candidate_id": "cand-p",
        "job_role_id": "role-p",
        "decision_status": "Shortlisted",
        "current_stage": "Technical Quiz",
        "current_round_number": 2,
    }
    recruiter = {"user_id": "rec-1", "email": "recruiter@hirelens.com"}

    mock_supabase = MagicMock()
    mock_supabase.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
        {"application_id": "app-promote-1", "round_number": 2, "score": 72.0, "details": {}}
    ]

    with patch.object(apps, "fetch_application", return_value=app_data), \
         patch.object(apps, "get_supabase", return_value=mock_supabase):
        result = apps.promote_candidate_to_round_3(
            application_id="app-promote-1",
            recruiter=recruiter,
            reason="Strong coding logic in spite of borderline score",
        )
        assert result["current_stage"] == "Interview"
        assert result["current_round_number"] == 3

        # Verify Round 2 score was preserved during upsert
        upsert_calls = mock_supabase.table.return_value.upsert.call_args_list
        r2_upsert = next((c[0][0] for c in upsert_calls if c[0][0].get("round_number") == 2), None)
        assert r2_upsert is not None
        assert r2_upsert["score"] == 72.0
        assert r2_upsert["round_status"] == "Passed"


def test_schedule_final_interview_dispatches_email_and_persists_logistics():
    from backend.schemas.application import FinalInterviewRequest

    app_data = {
        "id": "app-final-1",
        "candidate_id": "cand-final",
        "job_role_id": "role-final",
        "decision_status": "Shortlisted",
        "current_stage": "Interview",
        "current_round_number": 3,
        "overall_score": 88.0,
    }
    recruiter = {"user_id": "rec-1", "email": "recruiter@hirelens.com"}
    profile = {"id": "cand-final", "email": "alice@example.com", "full_name": "Alice Wonder"}
    role = {"id": "role-final", "title": "Senior AI Architect"}
    rounds = [
        {"round_number": 1, "score": 90.0, "round_status": "Passed", "completed_at": "2026-11-20T10:00:00Z"},
        {"round_number": 2, "score": 85.0, "round_status": "Passed", "completed_at": "2026-11-21T10:00:00Z"},
        {"round_number": 3, "score": 92.0, "round_status": "Passed", "completed_at": "2026-11-22T10:00:00Z"},
        {"round_number": 4, "score": 88.5, "details": {}},
    ]

    mock_supabase = MagicMock()
    payload = FinalInterviewRequest(
        interview_date="2026-11-25",
        interview_time="11:00 AM IST",
        interview_location="HQ Tower B - Floor 7, Executive Conference Room",
        poc_name="David Miller",
        poc_email="dmiller@hirelens.com",
        notes="Please bring identification and portfolio presentation.",
    )

    with patch.object(apps, "fetch_application", return_value=app_data), \
         patch.object(apps, "_fetch_profile", return_value=profile), \
         patch.object(apps, "fetch_role", return_value=role), \
         patch.object(apps, "_fetch_rounds", return_value=rounds), \
         patch.object(apps, "get_supabase", return_value=mock_supabase), \
         patch("backend.services.email_service.send_final_interview_invitation_email") as mock_email:

        result = apps.schedule_final_interview_or_offer(
            application_id="app-final-1",
            recruiter=recruiter,
            payload=payload,
        )

        assert result["current_stage"] == "Offer"
        assert result["decision_status"] == "Shortlisted"

        # Verify email dispatch call
        mock_email.assert_called_once()
        k = mock_email.call_args[1]
        assert k["candidate_email"] == "alice@example.com"
        assert k["role_title"] == "Senior AI Architect"
        assert k["interview_date"] == "2026-11-25"
        assert k["interview_location"] == "HQ Tower B - Floor 7, Executive Conference Room"


def test_get_rejection_feedback_preview_and_reject_with_feedback():
    from backend.schemas.application import RejectWithFeedbackRequest

    app_data = {
        "id": "app-reject-1",
        "candidate_id": "cand-rej",
        "job_role_id": "role-rej",
        "decision_status": "Shortlisted",
        "current_stage": "Interview",
        "current_round_number": 3,
        "overall_score": 68.0,
    }
    recruiter = {"user_id": "rec-1", "email": "recruiter@hirelens.com"}
    profile = {"id": "cand-rej", "email": "bob@example.com", "full_name": "Bob Builder"}
    role = {"id": "role-rej", "title": "Full Stack Engineer"}
    analysis = {
        "application_id": "app-reject-1",
        "matched_skills": ["Python", "FastAPI", "React"],
        "missing_skills": ["Kubernetes", "GraphQL"],
        "strengths": ["Clean modular code design", "Quick comprehension of specs"],
        "weaknesses": ["Limited exposure to cloud scale orchestration"],
    }
    rounds = [
        {"round_number": 1, "score": 75.0},
        {"round_number": 2, "score": 65.0, "details": {"coding_stats": {"earned_points": 20, "total_points": 40}}},
        {"round_number": 3, "score": 70.0},
    ]

    mock_supabase = MagicMock()

    with patch.object(apps, "fetch_application", return_value=app_data), \
         patch.object(apps, "_fetch_profile", return_value=profile), \
         patch.object(apps, "fetch_role", return_value=role), \
         patch.object(apps, "_fetch_analysis", return_value=analysis), \
         patch.object(apps, "_fetch_rounds", return_value=rounds), \
         patch.object(apps, "get_supabase", return_value=mock_supabase), \
         patch("backend.services.email_service.send_constructive_rejection_email") as mock_email:

        # 1. Test preview generation
        preview = apps.get_rejection_feedback_preview("app-reject-1")
        assert preview["candidate_name"] == "Bob Builder"
        assert preview["role_title"] == "Full Stack Engineer"
        assert len(preview["strengths"]) >= 2
        assert any("Python" in s or "Clean modular" in s for s in preview["strengths"])
        assert any("Kubernetes" in g or "orchestration" in g or "DSA" in g for g in preview["growth_areas"])

        # 2. Test rejection with feedback
        reject_payload = RejectWithFeedbackRequest(
            reason="Skill gap in production Kubernetes cluster management",
            send_feedback_email=True,
            strengths=preview["strengths"],
            growth_areas=preview["growth_areas"],
            recruiter_note="We loved your coding fundamentals; with more K8s practice you'll be a standout candidate.",
        )

        result = apps.reject_candidate_with_feedback(
            application_id="app-reject-1",
            recruiter=recruiter,
            payload=reject_payload,
        )

        assert result["decision_status"] == "Rejected"
        assert result["current_stage"] == "Closed"

        # Verify email dispatch call
        mock_email.assert_called_once()
        k = mock_email.call_args[1]
        assert k["candidate_email"] == "bob@example.com"
        assert "We loved your coding fundamentals" in k["recruiter_note"]


