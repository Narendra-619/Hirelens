"""Phase 2 regressions: composite integrity and the Round 3 reconduct lifecycle."""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.routers.round3 import (
    ROUND3_SCORED_CATEGORIES,
    _ensure_round3_question_set,
    select_round3_questions,
    start_or_get_hr_attempt,
)
from backend.services.applications import (
    _application_summary,
    compute_composite,
    reconduct_application_round,
)


# ---------------------------------------------------------------------------
# Composite scoring
# ---------------------------------------------------------------------------


def _round(number, score=None, details=None, completed=True):
    row = {
        "round_number": number,
        "round_status": "Under Review" if completed else "In Progress",
        "score": score,
        "details": details or {},
    }
    if completed:
        row["completed_at"] = "2026-12-01T10:00:00+00:00"
    return row


def test_composite_does_not_count_a_missing_round_as_zero():
    result = compute_composite([_round(1, 80.0), _round(2, 60.0)], {})
    # (80*0.20 + 60*0.45) / 0.65, not / 1.0 and not a zero for Round 3.
    assert result["score"] == 66.2
    assert result["provisional"] is True
    assert result["rounds_present"] == [1, 2]
    assert result["missing_rounds"] == [3]
    assert result["breakdown"]["round_3_hr"]["score"] is None


def test_composite_is_final_only_when_all_three_rounds_exist():
    result = compute_composite(
        [_round(1, 80.0), _round(2, 60.0), _round(3, 70.0)], {}
    )
    assert result["score"] == 67.5
    assert result["provisional"] is False
    assert result["rounds_present"] == [1, 2, 3]
    assert result["missing_rounds"] == []


def test_composite_uses_round_details_and_ats_fallback():
    rounds = [
        _round(2, None, {"score": 50.0}),
        _round(3, None, {"overall_score": 80.0}),
    ]
    result = compute_composite(rounds, {"overall_score": 90.0})
    # R1 falls back to the ATS score; R2/R3 come from details.
    assert result["score"] == 68.5
    assert result["rounds_present"] == [1, 2, 3]
    assert result["provisional"] is False


def test_composite_without_any_observed_round_is_null_and_provisional():
    result = compute_composite([], {"overall_score": None})
    assert result["score"] is None
    assert result["provisional"] is True
    assert result["rounds_present"] == []


def test_application_summary_exposes_provisional_composite_metadata():
    application = {
        "id": "app-1",
        "job_role_id": "role-1",
        "decision_status": "Shortlisted",
        "current_stage": "Technical Quiz",
        "current_round_number": 2,
        "overall_score": 80.0,
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    summary = _application_summary(
        application,
        None,
        None,
        [_round(1, 80.0), _round(2, 60.0)],
    )

    assert summary["composite_score"] == 66.2
    assert summary["composite_provisional"] is True
    assert summary["composite_rounds_present"] == [1, 2]
    assert summary["composite_missing_rounds"] == [3]
    assert summary["composite_label"] == "Provisional"


# ---------------------------------------------------------------------------
# Question selection and persistence
# ---------------------------------------------------------------------------


def _rows(category, count, prefix=None):
    prefix = prefix or category[0]
    return [
        {
            "id": f"{prefix}{i}",
            "category": category,
            "prompt": f"{category} question {i}",
            "default_duration_sec": 90,
            "order_index": i,
            "is_active": True,
            "role_id": None,
        }
        for i in range(count)
    ]


def _full_bank_rows():
    rows = []
    for category in ROUND3_SCORED_CATEGORIES:
        rows.extend(_rows(category, 10))
    rows.extend(_rows("practice", 1, prefix="p"))
    return rows


def test_reconduct_selection_excludes_every_prior_scored_question():
    application = "33333333-3333-3333-3333-333333333333"
    role = "11111111-1111-1111-1111-111111111111"
    first = select_round3_questions(
        application_id=application, job_role_id=role, db_rows=_full_bank_rows()
    )
    excluded = [q["id"] for q in first if not q["is_practice"]]

    second = select_round3_questions(
        application_id=application,
        job_role_id=role,
        db_rows=_full_bank_rows(),
        exclude_ids=excluded,
    )

    assert len(second) == 6
    assert all(q["id"] not in excluded for q in second if not q["is_practice"])
    assert [q["category"] for q in second[1:]] == list(ROUND3_SCORED_CATEGORIES)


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

    def or_(self, *args, **kwargs):
        return self

    def limit(self, _value):
        return self

    def order(self, *args, **kwargs):
        return self

    def update(self, payload):
        self.operation = "update"
        self.payload = payload
        return self

    def insert(self, payload):
        self.operation = "insert"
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
        if self.operation == "select":
            if self.table_name == "application_rounds":
                return SimpleNamespace(data=self.client.round_rows)
            if self.table_name == "applications":
                return SimpleNamespace(data=[self.client.application])
            if self.table_name == "hr_attempts":
                return SimpleNamespace(data=self.client.hr_attempt_rows)
            return SimpleNamespace(data=[])
        return SimpleNamespace(data=[])


class FakeSupabase:
    def __init__(self, rounds=None, application=None):
        self.ops = []
        self.round_rows = rounds or []
        self.application = application or {}
        self.hr_attempt_rows = []

    def table(self, table_name):
        return FakeQuery(self, table_name)


@pytest.fixture
def reconduct_env(monkeypatch):
    from backend.services import applications as apps

    application = {
        "id": "app-1",
        "candidate_id": "cand-1",
        "job_role_id": "role-1",
        "decision_status": "Shortlisted",
        "current_stage": "Interview",
        "current_round_number": 3,
        "overall_score": 80.0,
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    details = {
        "answers": {"q_old": {"scores": {"overall": 70.0}}},
        "proctoring": {"risk_score": 20, "severity": "LOW"},
        "overall_score": 70.0,
        "served_questions": [
            {"id": "q_old", "category": "behavioral", "prompt": "old"}
        ],
        "reconduct_count": 0,
    }
    client = FakeSupabase(
        rounds=[{"details": details}],
        application=application,
    )

    monkeypatch.setattr(apps, "fetch_application", lambda application_id: application)
    monkeypatch.setattr(apps, "get_supabase", lambda: client)
    monkeypatch.setattr(apps, "invalidate_application_list_cache", lambda: None)
    return apps, client, details


def test_round3_reconduct_requires_a_written_reason(reconduct_env):
    apps, _client, _details = reconduct_env

    with pytest.raises(HTTPException) as exc:
        apps.reconduct_application_round(
            "app-1", 3, "   ", {"user_id": "rec-1", "email": "rec@example.com"}
        )

    assert exc.value.status_code == 422
    assert "reason" in str(exc.value.detail).lower()


def test_round3_reconduct_is_limited_to_one_by_default(reconduct_env):
    apps, _client, details = reconduct_env
    details["reconduct_count"] = 1

    with pytest.raises(HTTPException) as exc:
        apps.reconduct_application_round(
            "app-1", 3, "Candidate reported a network outage", {"email": "rec@example.com"}
        )

    assert exc.value.status_code == 409
    assert "reconduct" in str(exc.value.detail).lower()


def test_round3_reconduct_preserves_all_prior_attempts_and_rotates_questions(
    reconduct_env,
):
    apps, client, details = reconduct_env
    details.pop("reconduct_count", None)
    details["previous_attempts"] = [
        {
            "answers": {f"q_prev_{i}": {"scores": {"overall": 60.0 + i}}},
            "proctoring": {"risk_score": 10 * i, "severity": "LOW"},
            "served_questions": [
                {"id": f"q_prev_{i}", "category": "behavioral", "prompt": "old"}
            ],
            "overall_score": 60.0 + i,
        }
        for i in range(4)
    ]

    result = apps.reconduct_application_round(
        "app-1",
        3,
        "Candidate's microphone failed mid-interview",
        {"user_id": "rec-1", "email": "rec@example.com"},
    )

    assert result["status"] == "success"
    updates = [
        payload
        for operation, table, payload, _filters in client.ops
        if table == "application_rounds" and operation == "update"
    ]
    assert updates
    updated = updates[0]["details"]

    # All four historical attempts plus the one being reset are retained.
    assert len(updated["previous_attempts"]) == 5
    assert updated["previous_attempts"][-1]["answers"] == details["answers"]
    assert updated["previous_attempts"][-1]["proctoring"] == details["proctoring"]
    assert updated["previous_attempts"][-1]["served_questions"] == details["served_questions"]

    assert updated["reconduct_count"] == 1
    assert "served_questions" not in updated
    assert set(updated["excluded_question_ids"]) >= {
        "q_old",
        "q_prev_0",
        "q_prev_1",
        "q_prev_2",
        "q_prev_3",
    }


def test_round3_reconduct_archives_a_row_score_before_clearing_it(reconduct_env):
    apps, client, details = reconduct_env
    details.pop("overall_score", None)
    client.round_rows[0]["score"] = 71.5
    client.round_rows[0]["round_status"] = "Under Review"

    apps.reconduct_application_round(
        "app-1",
        3,
        "Candidate's browser crashed before submission",
        {"email": "rec@example.com"},
    )

    updates = [
        payload
        for operation, table, payload, _filters in client.ops
        if table == "application_rounds" and operation == "update"
    ]
    archived = updates[0]["details"]["previous_attempts"][-1]
    assert archived["overall_score"] == 71.5
    assert archived["stored_round_score"] == 71.5
    assert archived["round_status"] == "Under Review"
    assert updates[0]["score"] is None


def test_attempt_start_persists_the_served_question_set(monkeypatch):
    from backend.routers import round3

    application = {
        "id": "app-1",
        "candidate_id": "cand-1",
        "job_role_id": "role-1",
        "decision_status": "Shortlisted",
        "current_stage": "Interview",
        "current_round_number": 3,
        "overall_score": 80.0,
    }
    client = FakeSupabase(
        rounds=[{"details": {"started_at": None}}],
        application=application,
    )
    served = [
        {"id": "q0", "category": "practice", "prompt": "practice"},
        {"id": "q1", "category": "intro", "prompt": "intro"},
    ]

    monkeypatch.setattr(
        round3,
        "_require_application_access",
        lambda application_id, user, recruiter_ok=False: application,
    )
    monkeypatch.setattr(round3, "get_supabase", lambda: client)
    monkeypatch.setattr(
        round3, "load_round3_questions", lambda *args, **kwargs: served
    )

    start_or_get_hr_attempt("app-1", {"id": "cand-1", "role": "candidate"})

    updates = [
        payload
        for operation, table, payload, _filters in client.ops
        if table == "application_rounds" and operation == "update"
    ]
    assert updates
    assert updates[0]["details"]["served_questions"] == served
    assert updates[0]["details"]["served_questions_saved_at"]


def test_ensure_question_set_reuses_the_saved_set_and_does_not_reselect(monkeypatch):
    from backend.routers import round3

    saved = [{"id": "q_saved", "category": "intro", "prompt": "saved"}]
    calls = []
    client = FakeSupabase()

    monkeypatch.setattr(round3, "get_supabase", lambda: client)
    monkeypatch.setattr(
        round3,
        "load_round3_questions",
        lambda *args, **kwargs: calls.append(1) or [{"id": "q_new"}],
    )

    served, details = _ensure_round3_question_set(
        client, "app-1", {"served_questions": saved}
    )

    assert served == saved
    assert details["served_questions"] == saved
    assert calls == []


def test_attempt_start_does_not_resume_an_abandoned_session(monkeypatch):
    from backend.routers import round3

    application = {
        "id": "app-1",
        "candidate_id": "cand-1",
        "job_role_id": "role-1",
        "decision_status": "Shortlisted",
        "current_stage": "Interview",
        "current_round_number": 3,
        "overall_score": 80.0,
    }
    client = FakeSupabase(rounds=[{"details": {}}], application=application)
    client.hr_attempt_rows = [
        {"id": "old-attempt", "status": "abandoned", "application_id": "app-1"}
    ]

    monkeypatch.setattr(
        round3,
        "_require_application_access",
        lambda application_id, user, recruiter_ok=False: application,
    )
    monkeypatch.setattr(round3, "get_supabase", lambda: client)
    monkeypatch.setattr(
        round3,
        "load_round3_questions",
        lambda *args, **kwargs: [
            {"id": "q0", "category": "practice", "prompt": "practice"}
        ],
    )

    result = start_or_get_hr_attempt("app-1", {"id": "cand-1", "role": "candidate"})

    assert result["status"] == "in_progress"
    assert result["id"] != "old-attempt"
    assert any(
        operation == "insert" and table == "hr_attempts"
        for operation, table, _payload, _filters in client.ops
    )


def test_questions_endpoint_serves_the_saved_attempt_snapshot(monkeypatch):
    from backend.routers import round3

    saved = [
        {"id": "q0", "category": "practice", "prompt": "practice", "is_practice": True},
        {"id": "q_saved", "category": "intro", "prompt": "saved"},
    ]
    client = FakeSupabase(
        rounds=[{"details": {"served_questions": saved}}],
        application={
            "id": "app-1",
            "candidate_id": "cand-1",
            "current_stage": "Interview",
            "decision_status": "Shortlisted",
        },
    )

    monkeypatch.setattr(round3, "get_supabase", lambda: client)

    def _must_not_redraw(*args, **kwargs):
        raise AssertionError("a started attempt must not redraw its question set")

    monkeypatch.setattr(round3, "load_round3_questions", _must_not_redraw)

    served = round3.get_hr_questions(
        application_id="app-1", user={"id": "cand-1", "role": "candidate"}
    )

    assert served == saved
