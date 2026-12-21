"""Round 3 /start safety: disqualification refusal and concurrent-start races."""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.routers.round3 import start_or_get_hr_attempt


class FakeUniqueViolation(Exception):
    """Mirrors the PostgREST error shape for a partial unique index conflict."""

    code = "23505"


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
                if self.filters.get("status") == "in_progress":
                    if self.client.race_winner and not self.client.insert_attempted:
                        return SimpleNamespace(data=[])
                    if self.client.race_winner:
                        return SimpleNamespace(data=[self.client.race_winner])
                    if self.client.active_attempt:
                        return SimpleNamespace(data=[self.client.active_attempt])
                    return SimpleNamespace(data=[])
                return SimpleNamespace(
                    data=[self.client.latest_attempt] if self.client.latest_attempt else []
                )
            return SimpleNamespace(data=[])

        if self.operation == "insert" and self.table_name == "hr_attempts":
            self.client.insert_attempted = True
            if self.client.unique_conflict:
                raise FakeUniqueViolation(
                    "duplicate key value violates unique constraint "
                    '"uq_hr_attempts_one_in_progress"'
                )
            new_row = {**self.payload, "id": "new-attempt"}
            self.client.inserted_attempt = new_row
            return SimpleNamespace(data=[new_row])

        return SimpleNamespace(data=[])


class FakeSupabase:
    def __init__(self, rounds=None, application=None):
        self.ops = []
        self.round_rows = rounds or []
        self.application = application or {}
        self.latest_attempt = None
        self.active_attempt = None
        self.race_winner = None
        self.unique_conflict = False
        self.insert_attempted = False
        self.inserted_attempt = None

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
        "overall_score": 80.0,
    }


def _round(details=None, status="Pending"):
    return {
        "round_status": status,
        "score": None,
        "completed_at": None,
        "details": {
            "served_questions": [
                {
                    "id": "q0",
                    "category": "practice",
                    "prompt": "practice",
                    "is_practice": True,
                }
            ],
            **(details or {}),
        },
    }


@pytest.fixture
def start_env(monkeypatch):
    from backend.routers import round3

    application = _application()
    monkeypatch.setattr(
        round3,
        "_require_application_access",
        lambda application_id, user, recruiter_ok=False: application,
    )
    return round3, application


def _run_start(round3, monkeypatch, client):
    monkeypatch.setattr(round3, "get_supabase", lambda: client)
    return start_or_get_hr_attempt("app-1", {"id": "cand-1", "role": "candidate"})


def test_start_refuses_new_attempt_after_disqualification(start_env, monkeypatch):
    round3, _application_row = start_env
    client = FakeSupabase(rounds=[_round()], application=_application())
    client.latest_attempt = {
        "id": "dq-attempt",
        "application_id": "app-1",
        "status": "disqualified",
        "updated_at": "2026-01-01T10:00:00+00:00",
        "completed_at": "2026-01-01T10:00:00+00:00",
    }

    with pytest.raises(HTTPException) as exc_info:
        _run_start(round3, monkeypatch, client)

    assert exc_info.value.status_code == 409
    assert "disqualified" in str(exc_info.value.detail).lower()
    assert not any(
        op == "insert" and table == "hr_attempts"
        for op, table, _payload, _filters in client.ops
    )


def test_start_allows_new_attempt_after_later_reconduct(start_env, monkeypatch):
    round3, _application_row = start_env
    client = FakeSupabase(
        rounds=[
            _round(
                details={
                    "reconducted_at": "2026-01-01T11:00:00+00:00",
                    "reconduct_count": 1,
                }
            )
        ],
        application=_application(),
    )
    client.latest_attempt = {
        "id": "dq-attempt",
        "application_id": "app-1",
        "status": "disqualified",
        "updated_at": "2026-01-01T10:00:00+00:00",
        "completed_at": "2026-01-01T10:00:00+00:00",
    }

    result = _run_start(round3, monkeypatch, client)

    assert result["status"] == "in_progress"
    assert result["id"] == "new-attempt"
    assert client.inserted_attempt is not None


def test_start_refuses_when_the_only_reconduct_predates_disqualification(
    start_env, monkeypatch
):
    round3, _application_row = start_env
    client = FakeSupabase(
        rounds=[
            _round(
                details={
                    "reconducted_at": "2026-01-01T09:00:00+00:00",
                    "reconduct_count": 1,
                }
            )
        ],
        application=_application(),
    )
    client.latest_attempt = {
        "id": "dq-attempt",
        "application_id": "app-1",
        "status": "disqualified",
        "updated_at": "2026-01-01T10:00:00+00:00",
        "completed_at": "2026-01-01T10:00:00+00:00",
    }

    with pytest.raises(HTTPException) as exc_info:
        _run_start(round3, monkeypatch, client)

    assert exc_info.value.status_code == 409
    assert client.insert_attempted is False


def test_start_does_not_create_second_attempt_when_it_already_exists(
    start_env, monkeypatch
):
    round3, _application_row = start_env
    existing = {
        "id": "existing-attempt",
        "application_id": "app-1",
        "status": "in_progress",
    }
    client = FakeSupabase(rounds=[_round()], application=_application())
    client.latest_attempt = existing
    client.active_attempt = existing

    result = _run_start(round3, monkeypatch, client)

    assert result["id"] == "existing-attempt"
    assert not any(
        op == "insert" and table == "hr_attempts"
        for op, table, _payload, _filters in client.ops
    )


def test_start_returns_winner_when_insert_hits_unique_conflict(
    start_env, monkeypatch
):
    round3, _application_row = start_env
    winner = {
        "id": "winner-attempt",
        "application_id": "app-1",
        "status": "in_progress",
    }
    client = FakeSupabase(rounds=[_round()], application=_application())
    client.race_winner = winner
    client.unique_conflict = True

    result = _run_start(round3, monkeypatch, client)

    assert result["id"] == "winner-attempt"
    assert result["status"] == "in_progress"
    assert client.insert_attempted is True


def test_start_returns_503_instead_of_application_fallback_after_lost_race(
    start_env, monkeypatch
):
    round3, _application_row = start_env
    client = FakeSupabase(rounds=[_round()], application=_application())
    client.unique_conflict = True

    with pytest.raises(HTTPException) as exc_info:
        _run_start(round3, monkeypatch, client)

    assert exc_info.value.status_code == 503
    assert client.insert_attempted is True
