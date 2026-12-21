"""Phase 3 regressions: the Round 3 report is aggregate-only and identity-free."""

import json
from types import SimpleNamespace

import pytest

from backend.routers.round3 import (
    _round3_answer_aggregate,
    _strip_candidate_identity,
    get_hr_application_report,
)


def test_identity_scrub_removes_nested_candidate_fields():
    payload = {
        "candidate_name": "Ada Lovelace",
        "candidate_email": "ada@example.com",
        "candidate_id": "cand-1",
        "role_title": "Backend Engineer",
        "proctoring": {
            "events": [
                {
                    "type": "TAB_SWITCH",
                    "candidate_name": "Ada Lovelace",
                    "email": "ada@example.com",
                    "metadata": {"full_name": "Ada Lovelace", "event": "hidden"},
                }
            ]
        },
        "answers": [{"question_id": "q1", "candidate_phone": "555-0100"}],
    }

    cleaned = _strip_candidate_identity(payload)

    assert cleaned["role_title"] == "Backend Engineer"
    assert cleaned["proctoring"]["events"][0]["type"] == "TAB_SWITCH"
    assert cleaned["proctoring"]["events"][0]["metadata"] == {"event": "hidden"}
    assert cleaned["answers"] == [{"question_id": "q1"}]
    serialized = json.dumps(cleaned)
    for forbidden in ("Ada", "ada@example.com", "cand-1", "555-0100"):
        assert forbidden not in serialized


def test_answer_aggregate_counts_scored_and_unscored_answers():
    aggregate = _round3_answer_aggregate(
        [
            {
                "question_category": "intro",
                "evaluation_status": "completed",
                "scores": {"overall": 80},
            },
            {
                "question_category": "behavioral",
                "evaluation_status": "unavailable",
                "scores": {"overall": None},
            },
            {"question_category": "behavioral", "evaluation_status": "completed"},
        ]
    )

    assert aggregate["total"] == 3
    assert aggregate["scored"] == 2
    assert aggregate["unscored"] == 1
    assert aggregate["by_category"] == {"intro": 1, "behavioral": 2}


class FakeQuery:
    def __init__(self, client, table_name):
        self.client = client
        self.table_name = table_name
        self.operation = "select"

    def select(self, *args, **kwargs):
        return self

    def eq(self, *args, **kwargs):
        return self

    def limit(self, *args, **kwargs):
        return self

    def order(self, *args, **kwargs):
        return self

    def execute(self):
        self.client.ops.append(self.table_name)
        if self.table_name == "application_rounds":
            return SimpleNamespace(data=[self.client.round_row])
        if self.table_name == "hr_attempts":
            return SimpleNamespace(data=[{"id": "att-1"}])
        return SimpleNamespace(data=[])


class FakeSupabase:
    def __init__(self):
        self.ops = []
        self.round_row = {
            "score": 80.0,
            "completed_at": "2026-12-01T10:00:00+00:00",
            "round_status": "Under Review",
            "details": {
                "answers": {
                    "q1": {
                        "question_id": "q1",
                        "evaluation_status": "completed",
                        "scores": {"overall": 80.0},
                        "transcript": "I led a migration project.",
                        "candidate_name": "Ada Lovelace",
                    }
                },
                "proctoring": {"risk_score": 10, "severity": "LOW"},
                "final_decision": None,
            },
        }
        self.storage = SimpleNamespace(
            from_=lambda bucket: SimpleNamespace(list=lambda *a, **k: [])
        )

    def table(self, table_name):
        return FakeQuery(self, table_name)


@pytest.fixture
def report_env(monkeypatch):
    from backend.routers import round3

    client = FakeSupabase()
    app_data = {
        "id": "app-1",
        "candidate_id": "cand-1",
        "job_role_id": "role-1",
        "profiles": {"full_name": "Ada Lovelace"},
        "job_roles": {"title": "Backend Engineer"},
    }
    event = {
        "event_type": "TAB_SWITCH",
        "kind": "violation",
        "timestamp": "2026-12-01T10:05:00+00:00",
        "candidate_name": "Ada Lovelace",
        "email": "ada@example.com",
    }

    monkeypatch.setattr(
        round3,
        "_require_application_access",
        lambda application_id, user, recruiter_ok=True: app_data,
    )
    monkeypatch.setattr(round3, "get_supabase", lambda: client)
    monkeypatch.setattr(round3, "_load_proctor_events", lambda *a, **k: [dict(event)])
    monkeypatch.setattr(round3, "create_signed_audio_urls", lambda *a, **k: {})
    monkeypatch.setattr(round3, "create_signed_snapshot_urls", lambda *a, **k: {})
    monkeypatch.setattr(
        round3,
        "calculate_proctoring_risk",
        lambda events: (10, "LOW", {"total_flags": 1, "breakdown": [{"type": "TAB_SWITCH", "count": 1}]}),
    )
    return round3, client, event


def test_round3_report_returns_no_candidate_identity(report_env):
    round3, client, _event = report_env

    report = get_hr_application_report(
        "app-1", {"id": "rec-1", "role": "recruiter"}
    )

    assert "candidate_name" not in report
    assert "candidate_email" not in report
    assert "email" not in report
    serialized = json.dumps(report)
    for forbidden in ("Ada Lovelace", "ada@example.com", "cand-1"):
        assert forbidden not in serialized

    # The report never needs to read the profile table at all.
    assert "profiles" not in client.ops
    assert report["role_title"] == "Backend Engineer"


def test_round3_report_exposes_an_aggregate_review_summary(report_env):
    round3, _client, _event = report_env

    report = get_hr_application_report(
        "app-1", {"id": "rec-1", "role": "recruiter"}
    )

    summary = report["review_summary"]
    assert summary["report_scope"] == "aggregate"
    assert summary["answers"] == {
        "total": 1,
        "scored": 1,
        "unscored": 0,
        "by_category": {"intro": 1},
    }
    assert summary["proctoring"]["risk_score"] == 10
    assert summary["proctoring"]["severity"] == "LOW"
    assert summary["proctoring"]["events_count"] == 1
    assert summary["proctoring"]["total_flags"] == 1

    # Raw per-event review data keeps its operational fields but loses PII.
    event = report["proctoring"]["events"][0]
    assert event["event_type"] == "TAB_SWITCH"
    assert "candidate_name" not in event
    assert "email" not in event


def test_practice_answer_does_not_force_a_review(report_env):
    round3, client, _event = report_env
    client.round_row["details"]["answers"]["q0"] = {
        "question_id": "q0",
        "question_category": "practice",
        "is_practice": True,
        "evaluation_status": "practice",
        "scores": {},
        "transcript": "Microphone check passed.",
    }

    report = get_hr_application_report(
        "app-1", {"id": "rec-1", "role": "recruiter"}
    )

    # The practice clip is intentionally unscored, but it is not a required
    # answer, so it must not make a clean interview look review-required.
    assert report["review_required"] is False
    assert report["ai_recommendation"] == "Advance"
    assert report["review_summary"]["answers"]["unscored"] == 1


def test_proctoring_review_is_aggregate_and_identity_free(report_env, monkeypatch):
    import asyncio

    from backend.routers.round3 import get_attempt_proctoring_report

    round3, _client, _event = report_env
    attempt = {
        "id": "att-1",
        "application_id": "app-1",
        "status": "completed",
        "started_at": "2026-12-01T10:00:00+00:00",
        "overall_score": 80.0,
        "proctoring_risk_score": 10,
        "proctoring_severity": "LOW",
        "details": {},
    }
    monkeypatch.setattr(round3, "_require_attempt_access", lambda *a, **k: attempt)

    report = asyncio.run(
        get_attempt_proctoring_report("att-1", {"id": "rec-1", "role": "recruiter"})
    )

    assert report["review_summary"] == {
        "report_scope": "aggregate",
        "risk_score": 10,
        "severity": "LOW",
        "total_flags": 1,
        "events_count": 1,
        "answers_count": 1,
        "breakdown": [{"type": "TAB_SWITCH", "count": 1}],
    }
    serialized = json.dumps(report)
    for forbidden in ("Ada Lovelace", "ada@example.com", "cand-1"):
        assert forbidden not in serialized
