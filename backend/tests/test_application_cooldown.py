"""Tests for per-role 90-day re-apply cooldown (after withdraw, delete, or rejection)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.services import applications as apps


class _FakeQuery:
    def __init__(self, tables, name):
        self.tables = tables
        self.name = name
        self.op = "select"
        self.payload = None
        self.filters = []
        self._limit = None

    def select(self, *a, **k):
        self.op = "select"
        return self

    def insert(self, payload):
        self.op = "insert"
        self.payload = payload
        return self

    def update(self, payload):
        self.op = "update"
        self.payload = payload
        return self

    def delete(self):
        self.op = "delete"
        return self

    def eq(self, col, val):
        self.filters.append(("eq", col, val))
        return self

    def neq(self, col, val):
        self.filters.append(("neq", col, val))
        return self

    def gt(self, col, val):
        self.filters.append(("gt", col, val))
        return self

    def in_(self, col, vals):
        self.filters.append(("in", col, set(vals)))
        return self

    def is_(self, col, val):
        self.filters.append(("is", col, val))
        return self

    def order(self, *a, **k):
        return self

    def limit(self, n):
        self._limit = n
        return self

    def _matches(self, row):
        for kind, col, val in self.filters:
            rv = row.get(col)
            if kind == "eq" and rv != val:
                return False
            if kind == "neq" and rv == val:
                return False
            if kind == "gt" and (rv is None or str(rv) <= str(val)):
                return False
            if kind == "in" and rv not in val:
                return False
            if kind == "is" and val == "null" and rv is not None:
                return False
        return True

    def execute(self):
        rows = self.tables.setdefault(self.name, [])
        if self.op == "select":
            matched = [dict(r) for r in rows if self._matches(r)]
            if self._limit is not None:
                matched = matched[: self._limit]
            return SimpleNamespace(data=matched)
        if self.op == "insert":
            rows.append(dict(self.payload))
            return SimpleNamespace(data=[dict(self.payload)])
        if self.op == "update":
            updated = []
            for r in rows:
                if self._matches(r):
                    r.update(self.payload)
                    updated.append(dict(r))
            return SimpleNamespace(data=updated)
        if self.op == "delete":
            kept = [r for r in rows if not self._matches(r)]
            self.tables[self.name] = kept
            return SimpleNamespace(data=[])
        return SimpleNamespace(data=[])


class _FakeSB:
    def __init__(self, tables=None):
        self.tables = tables if tables is not None else {"applications": [], "application_cooldowns": [], "application_events": []}

    def table(self, name):
        return _FakeQuery(self.tables, name)

    def rpc(self, fn_name, params):
        if fn_name == "delete_application_atomic":
            app_id = params.get("p_application_id")
            self.tables["applications"] = [
                r for r in self.tables.get("applications", []) if r.get("id") != app_id
            ]
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=True))


def test_cooldown_blocks_reapply_after_candidate_delete(monkeypatch):
    sb = _FakeSB()
    sb.tables["applications"].append(
        {
            "id": "app-1",
            "candidate_id": "cand-1",
            "job_role_id": "role-devops",
            "decision_status": "Submitted",
            "current_stage": "ATS",
        }
    )
    monkeypatch.setattr(apps, "get_supabase", lambda: sb)
    monkeypatch.setattr(apps, "_fetch_resume", lambda _id: None)
    monkeypatch.setattr(apps, "_collect_interview_media_paths", lambda _id: [])
    monkeypatch.setattr(apps, "_ensure_candidate_can_delete", lambda *_a, **_k: None)
    monkeypatch.setattr(apps, "invalidate_application_list_cache", lambda: None)

    apps.delete_application("app-1", {"user_id": "cand-1", "role": "candidate"}, allow_any=False)
    assert len(sb.tables["application_cooldowns"]) == 1
    assert sb.tables["application_cooldowns"][0]["reason"] == "deleted"

    # Re-applying to same role within 90 days raises 409.
    with pytest.raises(HTTPException) as exc:
        apps._enforce_reapply_cooldown("cand-1", "role-devops")
    assert exc.value.status_code == 409
    assert "90-day cooldown" in str(exc.value.detail)

    # Applying to a different role is still allowed immediately.
    apps._enforce_reapply_cooldown("cand-1", "role-backend")


def test_cooldown_blocks_reapply_after_withdraw_and_allows_after_expiry(monkeypatch):
    recent = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
    old = (datetime.now(timezone.utc) - timedelta(days=95)).isoformat()
    sb = _FakeSB(
        {
            "applications": [
                {
                    "id": "app-recent",
                    "candidate_id": "cand-1",
                    "job_role_id": "role-1",
                    "decision_status": "Withdrawn",
                    "withdrawn_at": recent,
                    "created_at": recent,
                },
                {
                    "id": "app-old",
                    "candidate_id": "cand-1",
                    "job_role_id": "role-2",
                    "decision_status": "Rejected",
                    "updated_at": old,
                    "created_at": old,
                },
            ],
            "application_cooldowns": [],
        }
    )
    monkeypatch.setattr(apps, "get_supabase", lambda: sb)

    with pytest.raises(HTTPException) as exc:
        apps._enforce_reapply_cooldown("cand-1", "role-1")
    assert exc.value.status_code == 409
    assert "withdrawn" in str(exc.value.detail).lower()

    # Older than 90 days -> allowed.
    apps._enforce_reapply_cooldown("cand-1", "role-2")


def test_admin_delete_clears_cooldown(monkeypatch):
    future = (datetime.now(timezone.utc) + timedelta(days=80)).isoformat()
    sb = _FakeSB(
        {
            "applications": [
                {
                    "id": "app-1",
                    "candidate_id": "cand-1",
                    "job_role_id": "role-devops",
                    "decision_status": "Submitted",
                    "current_stage": "ATS",
                }
            ],
            "application_cooldowns": [
                {
                    "candidate_id": "cand-1",
                    "job_role_id": "role-devops",
                    "reason": "deleted",
                    "cooldown_until": future,
                }
            ],
        }
    )
    monkeypatch.setattr(apps, "get_supabase", lambda: sb)
    monkeypatch.setattr(apps, "_fetch_resume", lambda _id: None)
    monkeypatch.setattr(apps, "_collect_interview_media_paths", lambda _id: [])
    monkeypatch.setattr(apps, "invalidate_application_list_cache", lambda: None)

    apps.delete_application("app-1", {"user_id": "admin-1", "role": "admin"}, allow_any=True)
    assert sb.tables["application_cooldowns"] == []
    apps._enforce_reapply_cooldown("cand-1", "role-devops")


def test_sql_019_enables_rls_and_revokes_client_access():
    text = Path("backend/sql/019_application_role_cooldown.sql").read_text(encoding="utf-8").lower()
    assert "application_cooldowns" in text
    assert "enable row level security" in text
    assert "revoke all on table public.application_cooldowns from anon, authenticated" in text
