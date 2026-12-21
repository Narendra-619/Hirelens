"""Phase 1 regressions for Round 3 final decisions, offer gating and telemetry.

These tests encode the recruiter policy:

* A completed Round 3 is always "Under Review" until a recruiter records a
  Passed/Failed decision. A score alone never produces "Passed".
* Scores within 3 points of 55 or 65 are always "Hold" with a review flag.
* An offer needs a written override when Round 3 is failing, unscored, or
  carries a HIGH/CRITICAL proctoring risk.
* Proctoring severity is derived by the server; client severity and invalid
  timestamps are never trusted.
* Episode updates collapse into the original episode.
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.routers.round3 import ingest_proctoring_events
from backend.schemas.round3 import ProctorEventBatchRequest, ProctorEventItem
from backend.scoring_config import (
    derive_round3_recommendation,
    is_round3_score_near_threshold,
    normalize_round3_status,
)
from backend.services.applications import _round3_offer_gate_reason, record_round3_decision
from backend.services.proctoring_config import derive_event_severity
from backend.services.risk_scorer import calculate_proctoring_risk


def _scored_answers(score: float) -> dict:
    return {
        "q1": {
            "scores": {"overall": score},
            "question_category": "behavioral",
        }
    }


# ---------------------------------------------------------------------------
# Threshold band and status policy
# ---------------------------------------------------------------------------


def test_recommendation_holds_inside_the_review_band():
    assert derive_round3_recommendation(66.0, _scored_answers(66.0)) == "Hold"
    assert derive_round3_recommendation(65.0, _scored_answers(65.0)) == "Hold"
    assert derive_round3_recommendation(62.0, _scored_answers(62.0)) == "Hold"
    assert derive_round3_recommendation(68.0, _scored_answers(68.0)) == "Hold"
    assert derive_round3_recommendation(68.1, _scored_answers(68.1)) == "Advance"

    assert derive_round3_recommendation(54.0, _scored_answers(54.0)) == "Hold"
    assert derive_round3_recommendation(52.0, _scored_answers(52.0)) == "Hold"
    assert derive_round3_recommendation(58.0, _scored_answers(58.0)) == "Hold"
    assert derive_round3_recommendation(51.9, _scored_answers(51.9)) == "Reject"

    assert is_round3_score_near_threshold(66.0) is True
    assert is_round3_score_near_threshold(65.0) is True
    assert is_round3_score_near_threshold(54.0) is True


def test_completed_round3_is_under_review_until_a_decision_is_recorded():
    # A stored Passed/Failed without a recruiter decision is legacy
    # score-derived state and must not be shown as a decision.
    assert normalize_round3_status(80.0, True, "Passed") == "Under Review"
    assert normalize_round3_status(40.0, True, "Failed") == "Under Review"
    assert normalize_round3_status(80.0, True, "In Progress") == "Under Review"
    assert normalize_round3_status(80.0, True, "Under Review") == "Under Review"

    # Explicit recruiter decisions are preserved.
    assert normalize_round3_status(80.0, True, "Under Review", final_decision="Passed") == "Passed"
    assert normalize_round3_status(40.0, True, "Under Review", final_decision="Failed") == "Failed"

    # Incomplete attempts keep their live status.
    assert normalize_round3_status(80.0, False, "In Progress") == "In Progress"
    assert normalize_round3_status(None, False, None) == "Pending"


# ---------------------------------------------------------------------------
# Offer gate
# ---------------------------------------------------------------------------


def _round3_row(
    *,
    score: float | None = 80.0,
    completed: bool = True,
    risk: int = 0,
    severity: str = "SAFE",
    final_decision: str | None = None,
) -> dict:
    details = {
        "proctoring": {"risk_score": risk, "severity": severity},
    }
    if final_decision:
        details["final_decision"] = final_decision
    row = {
        "round_number": 3,
        "round_status": "Under Review" if completed else "In Progress",
        "score": score,
        "details": details,
    }
    if completed:
        row["completed_at"] = "2026-12-01T10:00:00+00:00"
    return row


def test_offer_gate_requires_round3_completion():
    reason = _round3_offer_gate_reason(_round3_row(completed=False), None)
    assert reason and "complete" in reason.lower()


def test_offer_gate_requires_override_for_failing_score():
    reason = _round3_offer_gate_reason(_round3_row(score=60.0), None)
    assert reason and "override" in reason.lower()

    assert _round3_offer_gate_reason(_round3_row(score=60.0), "Strong panel feedback") is None


def test_offer_gate_requires_override_for_null_score():
    reason = _round3_offer_gate_reason(_round3_row(score=None), "  ")
    assert reason and "override" in reason.lower()

    assert _round3_offer_gate_reason(_round3_row(score=None), "Manual review completed") is None


def test_offer_gate_requires_override_for_high_proctoring_risk():
    reason = _round3_offer_gate_reason(
        _round3_row(score=82.0, risk=75, severity="HIGH"), None
    )
    assert reason and "override" in reason.lower()

    assert (
        _round3_offer_gate_reason(
            _round3_row(score=82.0, risk=75, severity="HIGH"),
            "Risk reviewed against full recording",
        )
        is None
    )


def test_offer_gate_allows_a_passing_score_without_override():
    assert _round3_offer_gate_reason(_round3_row(score=82.0), None) is None


def test_offer_gate_requires_override_after_a_failed_decision():
    reason = _round3_offer_gate_reason(
        _round3_row(score=82.0, final_decision="Failed"), None
    )
    assert reason and "override" in reason.lower()


# ---------------------------------------------------------------------------
# Fake Supabase used by the write-back tests
# ---------------------------------------------------------------------------


class FakeQuery:
    def __init__(self, client, table_name):
        self.client = client
        self.table_name = table_name
        self.operation = "select"
        self.payload = None
        self.filters = {}

    def select(self, *args, **kwargs):
        self.operation = "select"
        return self

    def eq(self, column, value):
        self.filters[column] = value
        return self

    def is_(self, *args, **kwargs):
        return self

    def limit(self, _value):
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
        self.client.ops.append(
            (self.operation, self.table_name, self.payload, dict(self.filters))
        )
        return SimpleNamespace(data=[])


class FakeSupabase:
    def __init__(self):
        self.ops = []

    def table(self, table_name):
        return FakeQuery(self, table_name)


def _application():
    return {
        "id": "app-1",
        "candidate_id": "cand-1",
        "job_role_id": "role-1",
        "decision_status": "Shortlisted",
        "current_stage": "Interview",
        "current_round_number": 3,
        "overall_score": 85.0,
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
    }


@pytest.fixture
def applications_env(monkeypatch):
    from backend.services import applications as apps

    client = FakeSupabase()
    state = {"rounds": [_round3_row(score=80.0), {"round_number": 4, "details": {}}]}

    monkeypatch.setattr(apps, "get_supabase", lambda: client)
    monkeypatch.setattr(apps, "fetch_application", lambda application_id: _application())
    monkeypatch.setattr(apps, "_fetch_rounds", lambda application_id: state["rounds"])
    monkeypatch.setattr(apps, "invalidate_application_list_cache", lambda: None)
    monkeypatch.setattr(
        "backend.services.storage.purge_candidate_biometric_snapshots",
        lambda *args, **kwargs: 0,
    )
    return apps, client, state


def test_record_round3_decision_requires_override_for_a_failing_pass(
    applications_env,
):
    apps, _client, state = applications_env
    state["rounds"] = [_round3_row(score=60.0)]

    with pytest.raises(HTTPException) as exc:
        apps.record_round3_decision(
            application_id="app-1",
            recruiter={"user_id": "rec-1", "email": "rec@example.com"},
            decision="Passed",
            reason="",
        )

    assert exc.value.status_code == 422
    assert "override" in str(exc.value.detail).lower()


def test_record_round3_decision_writes_back_the_final_decision(applications_env):
    apps, client, state = applications_env
    state["rounds"] = [_round3_row(score=60.0)]

    result = apps.record_round3_decision(
        application_id="app-1",
        recruiter={"user_id": "rec-1", "email": "rec@example.com"},
        decision="Passed",
        reason="Panel override after live interview",
    )

    assert result["final_decision"] == "Passed"
    updates = [
        payload
        for operation, table, payload, _filters in client.ops
        if table == "application_rounds" and operation == "update"
    ]
    assert updates
    payload = updates[0]
    assert payload["round_status"] == "Passed"
    details = payload["details"]
    assert details["final_decision"] == "Passed"
    assert details["finalized_by"] == "rec@example.com"
    assert details["finalized_at"]
    assert details["decision_reason"] == "Panel override after live interview"


def test_record_round3_decision_rejects_an_incomplete_round(applications_env):
    apps, _client, state = applications_env
    state["rounds"] = [_round3_row(score=None, completed=False)]

    with pytest.raises(HTTPException) as exc:
        apps.record_round3_decision(
            application_id="app-1",
            recruiter={"user_id": "rec-1", "email": "rec@example.com"},
            decision="Failed",
            reason="No attendance",
        )

    assert exc.value.status_code == 409


def test_offer_gate_is_enforced_by_update_application_status(applications_env):
    apps, _client, state = applications_env
    state["rounds"] = [_round3_row(score=60.0)]

    with pytest.raises(HTTPException) as exc:
        apps.update_application_status(
            application_id="app-1",
            new_status="Shortlisted",
            recruiter={"user_id": "rec-1", "email": "rec@example.com"},
            reason="Excellent panel feedback",
            stage="Offer",
        )

    assert exc.value.status_code == 422
    assert "override" in str(exc.value.detail).lower()


def test_offer_with_override_writes_round3_decision_and_offer_audit(
    applications_env,
):
    apps, client, state = applications_env
    state["rounds"] = [_round3_row(score=60.0)]

    result = apps.update_application_status(
        application_id="app-1",
        new_status="Shortlisted",
        recruiter={"user_id": "rec-1", "email": "rec@example.com"},
        reason="Excellent panel feedback",
        stage="Offer",
        override_reason="Panel rated the spoken answers above the automated score",
    )

    assert result["current_stage"] == "Offer"
    r3_updates = [
        payload
        for operation, table, payload, _filters in client.ops
        if table == "application_rounds" and operation == "update"
    ]
    assert r3_updates
    assert r3_updates[0]["details"]["final_decision"] == "Passed"
    assert (
        r3_updates[0]["details"]["recruiter_override_reason"]
        == "Panel rated the spoken answers above the automated score"
    )

    r4_upserts = [
        payload
        for operation, table, payload, _filters in client.ops
        if table == "application_rounds" and operation == "upsert"
    ]
    assert r4_upserts
    assert (
        r4_upserts[0]["details"]["round3_override_reason"]
        == "Panel rated the spoken answers above the automated score"
    )


def test_rejection_writes_back_a_failed_round3_decision(applications_env):
    apps, client, state = applications_env
    state["rounds"] = [_round3_row(score=55.0)]

    apps.update_application_status(
        application_id="app-1",
        new_status="Rejected",
        recruiter={"user_id": "rec-1", "email": "rec@example.com"},
        reason="Not enough depth for the role",
    )

    updates = [
        payload
        for operation, table, payload, _filters in client.ops
        if table == "application_rounds" and operation == "update"
    ]
    assert updates
    assert updates[0]["round_status"] == "Failed"
    assert updates[0]["details"]["final_decision"] == "Failed"


# ---------------------------------------------------------------------------
# Proctoring server-side trust
# ---------------------------------------------------------------------------


def test_event_severity_is_derived_from_event_type_not_client_input():
    assert derive_event_severity("TAB_SWITCH", "direct") == "LOW"
    assert derive_event_severity("PHONE_DETECTED", "violation") == "HIGH"
    assert derive_event_severity("MULTIPLE_PERSONS", "violation") == "HIGH"
    assert derive_event_severity("FACE_MISSING", "violation") == "MEDIUM"
    assert derive_event_severity("INTERVAL_SNAPSHOT", "interval") == "SAFE"
    assert derive_event_severity("SOMETHING_NEW", "violation") == "LOW"


def test_proctoring_ingest_ignores_client_severity_and_bad_timestamps():
    from backend.routers import round3

    started_at = datetime.now(timezone.utc) - timedelta(hours=1)
    attempt = {
        "id": "attempt-1",
        "application_id": "app-1",
        "status": "in_progress",
        "started_at": started_at.isoformat(),
    }
    batch = ProctorEventBatchRequest(
        events=[
            ProctorEventItem(
                event_type="TAB_SWITCH",
                severity="CRITICAL",
                kind="direct",
                started_at="1970-01-01T00:02:32Z",
                is_update=True,
                meta={"episode_id": "evt_1"},
            ),
            ProctorEventItem(
                event_type="PHONE_DETECTED",
                severity="SAFE",
                kind="violation",
                started_at=datetime.now(timezone.utc).isoformat(),
            ),
        ]
    )
    client = FakeSupabase()

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(round3, "_check_rate_limit", lambda _attempt_id: None)
        mp.setattr(round3, "_require_attempt_access", lambda *args, **kwargs: attempt)
        mp.setattr(round3, "get_supabase", lambda: client)

        result = ingest_proctoring_events("attempt-1", batch, {"id": "cand-1"})

    assert result["received"] == 2
    insert_ops = [
        payload
        for operation, table, payload, _filters in client.ops
        if table == "proctor_events" and operation == "insert"
    ]
    assert insert_ops
    rows = insert_ops[0]
    tab_switch, phone = rows

    assert tab_switch["severity"] == "LOW"
    assert not tab_switch["timestamp"].startswith("1970")
    assert tab_switch["metadata"]["is_update"] is True
    assert tab_switch["metadata"]["client_timestamp_rejected"] is True
    assert tab_switch["metadata"]["episode_id"] == "evt_1"
    assert tab_switch["metadata"]["client_severity"] == "CRITICAL"

    assert phone["severity"] == "HIGH"
    assert phone["metadata"]["client_severity"] == "SAFE"


def test_risk_scorer_collapses_episode_updates_even_when_timestamps_differ():
    events = [
        {
            "event_type": "PHONE_DETECTED",
            "timestamp": "2026-12-01T10:00:00+00:00",
            "confidence": 0.61,
            "metadata": {"episode_id": "evt_phone_1"},
        },
        {
            "event_type": "PHONE_DETECTED",
            "timestamp": "1970-01-01T00:00:03+00:00",
            "confidence": 0.61,
            "is_update": True,
            "metadata": {"episode_id": "evt_phone_1", "episode_ended": True},
        },
    ]

    score, _severity, summary = calculate_proctoring_risk(events)

    assert score == 50
    assert summary["breakdown"]["PHONE_DETECTED"]["total_count"] == 1
