"""Prompt 3 regressions: auth OTP safety, atomic DB attempts, and delete guards."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

import backend.services.applications as applications
import backend.services.otp_service as otp_service

ROOT = Path(__file__).resolve().parents[2]
SQL_015 = ROOT / "backend" / "sql" / "015_atomic_otp_attempts.sql"


class _FakeTableQuery:
    def __init__(self, client, table_name):
        self.client = client
        self.table_name = table_name
        self.op = "select"
        self.filters = []
        self.payload = None
        self._limit = None

    def select(self, *_args, **_kwargs):
        self.op = "select"
        return self

    def eq(self, field, value):
        self.filters.append((field, "eq", value))
        return self

    def lt(self, field, value):
        self.filters.append((field, "lt", value))
        return self

    def order(self, *_args, **_kwargs):
        return self

    def limit(self, count):
        self._limit = count
        return self

    def insert(self, payload):
        self.op = "insert"
        self.payload = payload
        return self

    def upsert(self, payload, **_kwargs):
        self.op = "upsert"
        self.payload = payload
        return self

    def delete(self):
        self.op = "delete"
        return self

    def _matches(self, row):
        for field, kind, value in self.filters:
            current = row.get(field)
            if kind == "eq" and current != value:
                return False
            if kind == "lt" and not (current and current < value):
                return False
        return True

    def execute(self):
        if self.table_name == "profiles" and self.client.fail_profile_write and self.op in {"insert", "upsert"}:
            raise RuntimeError("transient profiles write error")

        rows_store = self.client.tables.setdefault(self.table_name, [])
        if self.op == "insert":
            rows_store.append(dict(self.payload))
            self.client.writes.append((self.table_name, "insert", dict(self.payload)))
            return SimpleNamespace(data=[dict(self.payload)])
        if self.op == "upsert":
            key_field = "email" if self.table_name == "signup_otps" else "id"
            key_val = self.payload.get(key_field)
            replaced = False
            for idx, existing in enumerate(rows_store):
                if key_val is not None and existing.get(key_field) == key_val:
                    rows_store[idx] = dict(self.payload)
                    replaced = True
                    break
            if not replaced:
                rows_store.append(dict(self.payload))
            self.client.writes.append((self.table_name, "upsert", dict(self.payload)))
            return SimpleNamespace(data=[dict(self.payload)])
        if self.op == "delete":
            kept = [r for r in rows_store if not self._matches(r)]
            removed = [dict(r) for r in rows_store if self._matches(r)]
            self.client.tables[self.table_name] = kept
            self.client.writes.append((self.table_name, "delete", list(removed)))
            return SimpleNamespace(data=removed)

        matched = [dict(r) for r in rows_store if self._matches(r)]
        if self._limit is not None:
            matched = matched[: self._limit]
        return SimpleNamespace(data=matched)


class _FakeAuthSupabase:
    def __init__(self, *, profiles=None, auth_users=None, fail_profile_write=False):
        self.tables = {
            "signup_otps": [],
            "profiles": [dict(p) for p in (profiles or [])],
        }
        self.writes = []
        self.fail_profile_write = fail_profile_write
        self._users = [dict(u) for u in (auth_users or [])]
        self.rpc_calls = []
        self.auth = SimpleNamespace(admin=self._build_admin())

    def _build_admin(self):
        parent = self
        admin = MagicMock()

        def list_users(page=1, per_page=200):
            start = (page - 1) * per_page
            return list(parent._users[start : start + per_page])

        def get_user_by_id(uid):
            for u in parent._users:
                if str(u.get("id")) == str(uid):
                    return SimpleNamespace(user=SimpleNamespace(**u))
            raise RuntimeError("user not found")

        def create_user(payload):
            new_id = f"user-{len(parent._users) + 1}"
            created = {
                "id": new_id,
                "email": payload["email"],
                "password": payload.get("password"),
                "email_confirmed_at": "2026-12-23T00:00:00+00:00" if payload.get("email_confirm") else None,
                "confirmed_at": "2026-12-23T00:00:00+00:00" if payload.get("email_confirm") else None,
                "user_metadata": payload.get("user_metadata") or {},
            }
            parent._users.append(created)
            return SimpleNamespace(id=new_id, user=SimpleNamespace(**created))

        def update_user_by_id(uid, payload):
            for u in parent._users:
                if str(u.get("id")) == str(uid):
                    u.update(payload)
                    if payload.get("email_confirm"):
                        u["email_confirmed_at"] = "2026-12-23T00:00:00+00:00"
                        u["confirmed_at"] = "2026-12-23T00:00:00+00:00"
                    return SimpleNamespace(user=SimpleNamespace(**u))
            raise RuntimeError("user not found")

        admin.list_users.side_effect = list_users
        admin.get_user_by_id.side_effect = get_user_by_id
        admin.create_user.side_effect = create_user
        admin.update_user_by_id.side_effect = update_user_by_id
        return admin

    def table(self, name):
        return _FakeTableQuery(self, name)

    def rpc(self, name, params):
        self.rpc_calls.append((name, dict(params)))
        assert name == "verify_signup_otp_attempt"
        email = params["p_email"]
        code_hash = params["p_code_hash"]
        now_iso = params["p_now"]
        max_attempts = int(params.get("p_max_attempts", 5))
        rows = self.tables.setdefault("signup_otps", [])
        row = next((r for r in rows if r["email"] == email), None)
        if not row:
            res = {"status": "missing"}
        elif now_iso > row["expires_at"]:
            self.tables["signup_otps"] = [r for r in rows if r["email"] != email]
            res = {"status": "expired"}
        elif int(row.get("attempts") or 0) >= max_attempts:
            self.tables["signup_otps"] = [r for r in rows if r["email"] != email]
            res = {"status": "locked", "attempts": int(row["attempts"])}
        elif row["code_hash"] != code_hash:
            row["attempts"] = min(max_attempts, int(row.get("attempts") or 0) + 1)
            res = {
                "status": "mismatch",
                "attempts": row["attempts"],
                "remaining": max(0, max_attempts - row["attempts"]),
            }
        else:
            res = {
                "status": "matched",
                "full_name": row.get("full_name") or "",
                "attempts": int(row.get("attempts") or 0),
            }
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=res))


@pytest.fixture(autouse=True)
def _reset_otp_state():
    otp_service._OTP_STORE.clear()
    otp_service._IP_RATE_STORE.clear()
    otp_service._DB_STATE.update({"unavailable_until": None, "last_prune": None})
    with patch.object(otp_service, "_otp_backend_mode", return_value="supabase"):
        yield
    otp_service._OTP_STORE.clear()
    otp_service._IP_RATE_STORE.clear()
    otp_service._DB_STATE.update({"unavailable_until": None, "last_prune": None})


def _issue_otp(client, email, full_name="Test User"):
    with patch.object(otp_service, "get_supabase", return_value=client), patch.object(
        otp_service, "dispatch_otp_email"
    ):
        return otp_service.send_signup_otp(email=email, full_name=full_name)


# ---------------------------------------------------------------------------
# CROSS-05: Existing accounts untouched & no user enumeration
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "role,is_active",
    [
        ("recruiter", True),
        ("admin", True),
        ("candidate", False),
        ("candidate", True),
    ],
)
def test_verify_otp_never_mutates_existing_account_or_reveals_registration(role, is_active):
    existing_user = {
        "id": "existing-1",
        "email": "existing@example.com",
        "password": "OriginalPassword!",
        "email_confirmed_at": "2026-12-01T00:00:00+00:00",
        "confirmed_at": "2026-12-01T00:00:00+00:00",
        "user_metadata": {"role": role},
    }
    existing_profile = {
        "id": "existing-1",
        "email": "existing@example.com",
        "full_name": "Existing Account",
        "role": role,
        "is_active": is_active,
    }
    client = _FakeAuthSupabase(profiles=[existing_profile], auth_users=[existing_user])
    code = _issue_otp(client, "existing@example.com", "Attacker Name")

    with patch.object(otp_service, "get_supabase", return_value=client):
        with pytest.raises(HTTPException) as exc:
            otp_service.verify_signup_otp(
                email="existing@example.com",
                code=code,
                password="HijackedPassword999!",
                full_name="Attacker Name",
            )

    assert exc.value.status_code == 400
    detail = exc.value.detail.lower()
    for forbidden in ("recruiter", "admin", "already registered", "already exists", "disabled", "inactive"):
        assert forbidden not in detail

    client.auth.admin.update_user_by_id.assert_not_called()
    assert client._users[0]["password"] == "OriginalPassword!"
    assert client.tables["profiles"][0]["role"] == role
    assert client.tables["profiles"][0]["is_active"] is is_active
    assert client.tables["profiles"][0]["full_name"] == "Existing Account"


def test_halfway_failed_signup_missing_profile_can_complete_without_password_reset():
    # Auth user was created and confirmed during an earlier attempt, but profile creation failed.
    halfway_user = {
        "id": "halfway-1",
        "email": "halfway@example.com",
        "password": "FirstPassword123!",
        "email_confirmed_at": "2026-12-22T23:00:00+00:00",
        "confirmed_at": "2026-12-22T23:00:00+00:00",
        "user_metadata": {"role": "candidate", "full_name": "Halfway User"},
    }
    client = _FakeAuthSupabase(profiles=[], auth_users=[halfway_user])
    code = _issue_otp(client, "halfway@example.com", "Halfway User")

    with patch.object(otp_service, "get_supabase", return_value=client):
        res = otp_service.verify_signup_otp(
            email="halfway@example.com",
            code=code,
            password="DifferentPassword456!",
            full_name="Halfway User",
        )

    assert res["success"] is True
    client.auth.admin.update_user_by_id.assert_not_called()
    assert client._users[0]["password"] == "FirstPassword123!"
    assert len(client.tables["profiles"]) == 1
    assert client.tables["profiles"][0]["id"] == "halfway-1"
    assert client.tables["profiles"][0]["role"] == "candidate"
    assert client.tables["signup_otps"] == []


def test_halfway_failed_signup_unconfirmed_candidate_can_be_completed():
    unconfirmed = {
        "id": "unconf-1",
        "email": "unconf@example.com",
        "password": None,
        "email_confirmed_at": None,
        "confirmed_at": None,
        "user_metadata": {"role": "candidate"},
    }
    client = _FakeAuthSupabase(profiles=[], auth_users=[unconfirmed])
    code = _issue_otp(client, "unconf@example.com", "Unconfirmed User")

    with patch.object(otp_service, "get_supabase", return_value=client):
        res = otp_service.verify_signup_otp(
            email="unconf@example.com",
            code=code,
            password="FinalPassword123!",
            full_name="Unconfirmed User",
        )

    assert res["success"] is True
    client.auth.admin.update_user_by_id.assert_called_once()
    assert client._users[0]["email_confirmed_at"] is not None
    assert client.tables["profiles"][0]["role"] == "candidate"


def test_failed_profile_write_keeps_otp_for_retry_then_completes():
    client = _FakeAuthSupabase(fail_profile_write=True)
    code = _issue_otp(client, "retry@example.com", "Retry Candidate")

    with patch.object(otp_service, "get_supabase", return_value=client):
        with pytest.raises(HTTPException) as exc:
            otp_service.verify_signup_otp(
                email="retry@example.com",
                code=code,
                password="SecurePassword123!",
                full_name="Retry Candidate",
            )
    assert exc.value.status_code == 502
    assert len(client.tables["signup_otps"]) == 1

    # Profile table recovers; retrying the same OTP completes signup without mutating password.
    client.fail_profile_write = False
    with patch.object(otp_service, "get_supabase", return_value=client):
        res = otp_service.verify_signup_otp(
            email="retry@example.com",
            code=code,
            password="SecurePassword123!",
            full_name="Retry Candidate",
        )
    assert res["success"] is True
    assert len(client.tables["profiles"]) == 1
    assert client.tables["signup_otps"] == []


# ---------------------------------------------------------------------------
# CROSS-06: Atomic DB OTP counting & multi-worker L1 cache removal
# ---------------------------------------------------------------------------


def test_otp_resend_on_another_worker_invalidates_stale_worker_cache():
    client = _FakeAuthSupabase()
    code_worker_a = _issue_otp(client, "worker@example.com", "Worker")
    assert "worker@example.com" in otp_service._OTP_STORE

    # Simulate Worker B resending: DB gets a brand-new code hash, while Worker A's
    # local _OTP_STORE still holds code_worker_a.
    client.tables["signup_otps"][0]["created_at"] = (
        datetime.now(timezone.utc) - timedelta(seconds=120)
    ).isoformat()
    client.tables["signup_otps"][0]["code_hash"] = otp_service._hash_code("999888")

    with patch.object(otp_service, "get_supabase", return_value=client):
        with pytest.raises(HTTPException) as old_exc:
            otp_service.verify_signup_otp(
                email="worker@example.com",
                code=code_worker_a if code_worker_a != "999888" else "111222",
                password="SecurePassword123!",
            )
    assert old_exc.value.status_code == 400

    with patch.object(otp_service, "get_supabase", return_value=client):
        ok = otp_service.verify_signup_otp(
            email="worker@example.com",
            code="999888",
            password="SecurePassword123!",
        )
    assert ok["success"] is True


def test_otp_verify_uses_atomic_database_rpc_and_handles_concurrent_guesses():
    client = _FakeAuthSupabase()
    _issue_otp(client, "atomic@example.com", "Atomic")

    def bad_guess(_idx):
        with patch.object(otp_service, "get_supabase", return_value=client):
            try:
                otp_service.verify_signup_otp(
                    email="atomic@example.com",
                    code="000000",
                    password="SecurePassword123!",
                )
            except HTTPException as exc:
                return exc.status_code
        return 200

    with ThreadPoolExecutor(max_workers=8) as pool:
        statuses = list(pool.map(bad_guess, range(8)))

    assert any(name == "verify_signup_otp_attempt" for name, _ in client.rpc_calls)
    assert 429 in statuses
    assert all(code in (400, 429) for code in statuses)


def test_sql_015_migration_exists_and_locks_signup_otps_for_update():
    sql = SQL_015.read_text(encoding="utf-8").lower()
    assert "create or replace function public.verify_signup_otp_attempt" in sql
    assert "from public.signup_otps" in sql
    assert "for update" in sql
    assert "revoke all on function public.verify_signup_otp_attempt" in sql
    assert "to service_role" in sql


# ---------------------------------------------------------------------------
# CROSS-04: Early-stage only candidate deletion
# ---------------------------------------------------------------------------


def _patch_delete_env(monkeypatch, application, rounds=None, attempts=None):
    writes = []

    class _FakeDeleteClient:
        def rpc(self, name, params):
            writes.append(("rpc", name, params))
            return SimpleNamespace(execute=lambda: SimpleNamespace(data={"deleted": True}))

        def table(self, name):
            class _Q:
                def select(self, *a, **k):
                    return self

                def eq(self, *a, **k):
                    return self

                def order(self, *a, **k):
                    return self

                def delete(self):
                    writes.append(("delete", name))
                    return self

                def execute(self):
                    if name == "application_rounds":
                        return SimpleNamespace(data=list(rounds or []))
                    if name == "hr_attempts":
                        return SimpleNamespace(data=list(attempts or []))
                    return SimpleNamespace(data=[])

            return _Q()

    client = _FakeDeleteClient()
    monkeypatch.setattr(applications, "fetch_application", lambda _id: dict(application))
    monkeypatch.setattr(applications, "_fetch_resume", lambda _id: {"storage_path": "c1/app/r.pdf"})
    monkeypatch.setattr(applications, "get_supabase", lambda: client)
    monkeypatch.setattr(applications, "delete_resume_if_present", lambda _p: writes.append(("resume", _p)) or True)
    monkeypatch.setattr(applications, "delete_media_file", lambda _p: writes.append(("media", _p)) or True)
    return writes


@pytest.mark.parametrize(
    "app_overrides,rounds,attempts",
    [
        ({"decision_status": "Rejected", "current_stage": "Closed"}, [], []),
        ({"decision_status": "Withdrawn", "current_stage": "Closed"}, [], []),
        ({"decision_status": "Shortlisted", "current_stage": "Offer", "current_round_number": 4}, [], []),
        ({"decision_status": "Shortlisted", "current_stage": "Technical Quiz", "current_round_number": 2}, [], []),
        ({"decision_status": "Shortlisted", "current_stage": "Interview", "current_round_number": 3}, [], []),
        (
            {"decision_status": "Submitted", "current_stage": "ATS", "current_round_number": 1},
            [{"round_number": 2, "details": {"proctoring": {"integrity_flag": True}}}],
            [],
        ),
        (
            {"decision_status": "Submitted", "current_stage": "ATS", "current_round_number": 1},
            [{"round_number": 2, "details": {"evicted": True}}],
            [],
        ),
        (
            {"decision_status": "Submitted", "current_stage": "ATS", "current_round_number": 1},
            [{"round_number": 3, "details": {"proctoring_severity": "HIGH"}}],
            [],
        ),
        (
            {"decision_status": "Submitted", "current_stage": "ATS", "current_round_number": 1},
            [],
            [{"id": "att-1", "status": "disqualified"}],
        ),
    ],
)
def test_candidate_cannot_delete_non_early_or_malpractice_applications(
    monkeypatch, app_overrides, rounds, attempts
):
    app = {
        "id": "app-1",
        "candidate_id": "cand-1",
        "decision_status": "Submitted",
        "current_stage": "ATS",
        "current_round_number": 1,
    }
    app.update(app_overrides)
    writes = _patch_delete_env(monkeypatch, app, rounds=rounds, attempts=attempts)

    with pytest.raises(HTTPException) as exc:
        applications.delete_application("app-1", {"user_id": "cand-1", "role": "candidate"})

    assert exc.value.status_code == 409
    assert writes == []


def test_admin_can_still_delete_rejected_or_malpractice_application(monkeypatch):
    app = {
        "id": "app-1",
        "candidate_id": "cand-1",
        "decision_status": "Rejected",
        "current_stage": "Closed",
        "current_round_number": 2,
    }
    writes = _patch_delete_env(
        monkeypatch,
        app,
        rounds=[{"round_number": 2, "details": {"proctoring": {"integrity_flag": True}}}],
    )

    res = applications.delete_application(
        "app-1", {"user_id": "admin-1", "role": "admin"}, allow_any=True
    )
    assert res["deleted"] is True
    assert ("rpc", "delete_application_atomic", {"p_application_id": "app-1"}) in writes
