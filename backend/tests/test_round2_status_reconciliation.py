"""Regression tests for Round 2 decisions after a recruiter override.

Promotion to Round 3 writes top-level ``round_status='Passed'`` but used to
leave the Round 2 details saying ``Under Review``/``passed=False``/
``in_progress=True``. Candidate endpoints preferred the stale details, so a
promoted candidate was still shown as under review.

The automatic score decision must remain available for audit, while the final
recruiter decision is the one candidates and recruiters see.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.services import applications, quiz_service


class _RoundQuery:
    def __init__(self, client, table_name):
        self.client = client
        self.table_name = table_name
        self.round_number = None

    def select(self, *_args, **_kwargs):
        return self

    def eq(self, field, value):
        if field == "round_number":
            self.round_number = value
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

    def execute(self):
        if self.table_name != "application_rounds":
            return SimpleNamespace(data=[])
        if self.round_number == 3:
            return SimpleNamespace(data=[])
        if self.round_number == 2:
            return SimpleNamespace(data=[dict(self.client.round_two)])
        return SimpleNamespace(data=[dict(self.client.round_two)])


class _RoundSupabase:
    def __init__(self, round_two):
        self.round_two = round_two
        self.writes = []

    def table(self, name):
        return _RoundQuery(self, name)


def _stale_round_two():
    return {
        "application_id": "app-1",
        "round_number": 2,
        "round_type": "Technical Quiz",
        "round_status": "In Progress",
        "score": 85.85,
        "pass_mark": 80,
        "completed_at": "2026-12-03T20:00:00+00:00",
        "details": {
            "round_status": "Under Review",
            "db_round_status": "In Progress",
            "passed": False,
            "review_needed": True,
            "in_progress": True,
            "decision_label": "Held for Recruiter Review (Score 80%+ but Integrity Flags Detected)",
            "score": 85.85,
            "earned_points": 85.85,
            "total_points": 100,
            "completed_at": "2026-12-03T20:00:00+00:00",
            "package_id": "pkg-1",
            "questions": [],
            "solutions": {},
        },
    }


def test_promotion_records_auto_and_final_decisions(monkeypatch):
    client = _RoundSupabase(_stale_round_two())
    monkeypatch.setattr(applications, "get_supabase", lambda: client)
    monkeypatch.setattr(
        applications,
        "fetch_application",
        lambda application_id: {
            "id": application_id,
            "candidate_id": "cand-1",
            "decision_status": "Shortlisted",
            "current_stage": "Technical Quiz",
            "current_round_number": 2,
        },
    )
    monkeypatch.setattr(applications, "invalidate_application_list_cache", lambda: None)

    result = applications.promote_candidate_to_round_3(
        "app-1",
        {"user_id": "rec-1", "email": "recruiter@example.com"},
        reason="Recruiter reviewed the flagged proctoring snapshots.",
    )

    assert result["current_stage"] == "Interview"
    assert result["current_round_number"] == 3

    r2_write = next(
        payload
        for table, action, payload in client.writes
        if table == "application_rounds"
        and action == "upsert"
        and payload.get("round_number") == 2
    )
    details = r2_write["details"]
    assert r2_write["round_status"] == "Passed"
    assert r2_write["score"] == 85.85

    # The automatic decision remains audit evidence.
    assert details["auto_decision"] == "Under Review"
    assert details["auto_passed"] is False
    assert details["auto_review_needed"] is True

    # The recruiter decision is now the effective one.
    assert details["final_decision"] == "Passed"
    assert details["passed"] is True
    assert details["review_needed"] is False
    assert details["in_progress"] is False
    assert details["round_status"] == "Passed"
    assert details["db_round_status"] == "Passed"
    assert details["finalized_by"] == "recruiter@example.com"
    assert details["finalized_at"]
    assert details["override_reason"] == "Recruiter reviewed the flagged proctoring snapshots."
    assert details["promoted_by_recruiter"] is True


def test_promotion_preserves_an_existing_auto_decision(monkeypatch):
    round_two = _stale_round_two()
    round_two["details"].update(
        {
            "auto_decision": "Under Review",
            "auto_passed": False,
            "auto_review_needed": True,
            "final_decision": "Passed",
        }
    )
    client = _RoundSupabase(round_two)
    monkeypatch.setattr(applications, "get_supabase", lambda: client)
    monkeypatch.setattr(
        applications,
        "fetch_application",
        lambda application_id: {
            "id": application_id,
            "candidate_id": "cand-1",
            "decision_status": "Shortlisted",
            "current_stage": "Technical Quiz",
            "current_round_number": 2,
        },
    )
    monkeypatch.setattr(applications, "invalidate_application_list_cache", lambda: None)

    applications.promote_candidate_to_round_3(
        "app-1",
        {"user_id": "rec-1", "email": "recruiter@example.com"},
        reason="Second review.",
    )

    details = next(
        payload["details"]
        for table, action, payload in client.writes
        if table == "application_rounds"
        and action == "upsert"
        and payload.get("round_number") == 2
    )
    assert details["auto_decision"] == "Under Review"
    assert details["auto_passed"] is False
    assert details["final_decision"] == "Passed"


class _CandidateQuery:
    def __init__(self, row):
        self.row = row
        self.round_number = None

    def select(self, *_args, **_kwargs):
        return self

    def eq(self, field, value):
        if field == "round_number":
            self.round_number = value
        return self

    def execute(self):
        return SimpleNamespace(data=[dict(self.row)])


class _CandidateSupabase:
    def __init__(self, row):
        self.row = row

    def table(self, _name):
        return _CandidateQuery(self.row)


def _legacy_promoted_round():
    row = _stale_round_two()
    # The recruiter promotion wrote the top-level status but predates the
    # final_decision details fields.
    row["round_status"] = "Passed"
    return row


def _candidate_application():
    return {
        "id": "app-1",
        "candidate_id": "cand-1",
        "job_role_id": "role-1",
        "decision_status": "Shortlisted",
    }


def test_candidate_status_prefers_the_promoted_top_level_decision(monkeypatch):
    row = _legacy_promoted_round()
    monkeypatch.setattr(quiz_service, "get_supabase", lambda: _CandidateSupabase(row))
    monkeypatch.setattr(quiz_service, "fetch_application", lambda application_id: _candidate_application())

    status = quiz_service.get_quiz_status_for_application("app-1", {"user_id": "cand-1"})

    assert status["round_status"] == "Passed"


def test_candidate_quiz_details_do_not_show_stale_review_state(monkeypatch):
    row = _legacy_promoted_round()
    monkeypatch.setattr(quiz_service, "get_supabase", lambda: _CandidateSupabase(row))
    monkeypatch.setattr(quiz_service, "fetch_application", lambda application_id: _candidate_application())
    monkeypatch.setattr(quiz_service, "fetch_role", lambda role_id: {"title": "Engineer"})

    quiz = quiz_service.get_quiz_for_application("app-1", {"user_id": "cand-1"})

    assert quiz["round_status"] == "Passed"
    assert quiz["details"]["round_status"] == "Passed"
    assert quiz["details"]["passed"] is True
    assert quiz["details"]["review_needed"] is False
    assert quiz["details"]["in_progress"] is False
    assert quiz["details"]["db_round_status"] == "Passed"
    assert quiz["details"]["final_decision"] == "Passed"
    assert "recruiter review" in quiz["details"]["decision_label"].lower()


def test_candidate_resuming_a_completed_quiz_sees_the_promoted_decision(monkeypatch):
    row = _legacy_promoted_round()
    monkeypatch.setattr(quiz_service, "get_supabase", lambda: _CandidateSupabase(row))
    monkeypatch.setattr(quiz_service, "fetch_application", lambda application_id: _candidate_application())

    result = quiz_service.start_quiz_for_application("app-1", {"user_id": "cand-1"})

    assert result["is_completed"] is True
    assert result["round_status"] == "Passed"


def test_candidate_resubmit_returns_the_promoted_decision(monkeypatch):
    row = _legacy_promoted_round()
    monkeypatch.setattr(quiz_service, "get_supabase", lambda: _CandidateSupabase(row))
    monkeypatch.setattr(quiz_service, "fetch_application", lambda application_id: _candidate_application())

    result = quiz_service.submit_quiz_for_application(
        "app-1", {"user_id": "cand-1"}, {"mcq": {}, "coding": {}}
    )

    assert result["round_status"] == "Passed"
    assert result["passed"] is True
    assert result["review_needed"] is False


def test_round_sequence_projection_clears_stale_review_fields():
    row = _legacy_promoted_round()
    rounds = applications._normalize_round_sequence(
        [row, {"round_number": 3, "round_status": "Pending"}],
        {"current_stage": "Interview", "current_round_number": 3},
    )

    round_two = next(item for item in rounds if item["round_number"] == 2)
    details = round_two["details"]
    assert round_two["round_status"] == "Passed"
    assert details["round_status"] == "Passed"
    assert details["final_decision"] == "Passed"
    assert details["passed"] is True
    assert details["review_needed"] is False
    assert details["in_progress"] is False
    assert details["decision_label"] == "Passed (Recruiter Review)"


def test_normalization_never_rewrites_a_failed_round_as_passed():
    rounds = applications._normalize_round_sequence(
        [
            {
                "round_number": 2,
                "round_status": "Failed",
                "details": {"round_status": "Failed", "passed": False},
            },
            {"round_number": 3, "round_status": "Pending"},
        ],
        {"current_stage": "Interview", "current_round_number": 3},
    )

    round_two = next(item for item in rounds if item["round_number"] == 2)
    assert round_two["round_status"] == "Failed"
    assert round_two["details"]["passed"] is False
