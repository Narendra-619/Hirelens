"""Prompt 2 regressions: RLS lockdown, atomic writes, capability detection and readiness."""

import asyncio
import copy
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend import apply_schema
from backend.routers import health, round3
from backend.routers.round3 import AttemptSubmitPayload
from backend.services import applications, quiz_service
from backend.services import round3_worker

ROOT = Path(__file__).resolve().parents[2]
SQL = ROOT / "backend" / "sql"
ATTEMPT_ID = "att-1"
APPLICATION_ID = "app-1"


# ---------------------------------------------------------------------------
# Static SQL / migration checks (no live database needed)
# ---------------------------------------------------------------------------


def _sql(name: str) -> str:
    return (SQL / name).read_text(encoding="utf-8")


def test_rls_lockdown_migration_exists_and_denies_client_access():
    sql = _sql("011_rls_client_lockdown.sql").lower()
    assert "revoke all on table public.profiles" in sql
    assert "from anon, authenticated;" in sql
    for table in (
        "profiles",
        "applications",
        "application_rounds",
        "resume_analyses",
        "hr_questions",
        "hr_attempts",
        "hr_answers",
        "proctor_events",
        "media",
    ):
        assert f"on public.{table}" in sql
        assert f"revoke all on table public.{table}" in sql
    # Restrictive deny policies must block writes (and reads) even if a broad
    # permissive policy is later added in the dashboard.
    assert "as restrictive" in sql
    assert "using (false)" in sql
    assert "with check (false)" in sql
    assert "on storage.objects" in sql
    for policy in (
        "profiles_select",
        "applications_select",
        "rounds_select",
        "analyses_select",
        "hr_questions_authenticated_select",
        "hr_attempts_candidate_access",
        "hr_answers_attempt_access",
        "proctor_events_attempt_access",
    ):
        assert f"drop policy if exists {policy}" in sql


def test_no_client_write_policy_on_application_tables_in_any_migration():
    tables = {
        "profiles",
        "job_roles",
        "applications",
        "resumes",
        "resume_analyses",
        "application_rounds",
        "application_events",
        "recruiter_notes",
        "hr_attempts",
        "hr_questions",
        "hr_answers",
        "proctor_events",
        "media",
    }
    pattern = re.compile(
        r"create\s+policy[^;]+?on\s+public\.(\w+)([^;]*);", re.I | re.S
    )
    for path in sorted(SQL.glob("*.sql")):
        for match in pattern.finditer(path.read_text(encoding="utf-8")):
            table, body = match.group(1).lower(), match.group(2).lower()
            if table not in tables:
                continue
            if re.search(r"\bfor\s+(insert|update|delete|all)\b", body):
                # Only restrictive deny policies may target client writes.
                assert "as restrictive" in body and "false" in body, (
                    f"permissive client write policy for {table} in {path.name}"
                )


def test_new_migrations_have_no_hardcoded_uuid_repairs():
    uuid_re = re.compile(
        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I
    )
    for name in (
        "011_rls_client_lockdown.sql",
        "012_round3_atomic_state.sql",
        "013_atomic_round2_and_delete.sql",
        "014_schema_readiness.sql",
    ):
        sql = _sql(name)
        assert not uuid_re.search(sql), f"hardcoded UUID found in {name}"


def test_atomic_round3_migration_locks_row_and_merges_answers():
    sql = _sql("012_round3_atomic_state.sql").lower()
    assert "create or replace function public.round3_apply_state" in sql
    assert "for update" in sql
    assert "round3_merge_answer" in sql
    assert "unique (attempt_id, question_id)" in sql
    assert "revoke all on function public.round3_apply_state" in sql
    assert "grant execute on function public.round3_apply_state" in sql
    assert not re.search(
        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", sql
    )


def test_atomic_round2_and_delete_migrations_exist():
    sql = _sql("013_atomic_round2_and_delete.sql").lower()
    assert "create or replace function public.round2_submit_atomic" in sql
    assert "create or replace function public.delete_application_atomic" in sql
    assert "for update" in sql
    assert "application_events" in sql
    assert "revoke all on function public.round2_submit_atomic" in sql
    assert "revoke all on function public.delete_application_atomic" in sql


def test_readiness_migration_checks_required_migrations_and_optional_flags():
    sql = _sql("014_schema_readiness.sql").lower()
    assert "create or replace function public.schema_readiness_probe" in sql
    for marker in (
        "001_schema",
        "002_scoring",
        "003_optimizations",
        "004_round3_proctoring",
        "005_security_and_constraints",
        "006_round3_question_bank",
        "007_signup_otps",
        "008_round3_attempt_uniqueness",
        "009_round3_phase2_hardening",
        "010_round3_storage_policies",
        "011_rls_client_lockdown",
        "012_round3_atomic_state",
        "013_atomic_round2_and_delete",
    ):
        assert marker in sql
    assert "uq_hr_attempts_one_in_progress" in sql
    assert "round3_merge_answer" in sql
    assert "round3_apply_state" in sql
    assert "optional" in sql
    assert "revoke all on function public.schema_readiness_probe" in sql


def test_apply_selector_excludes_legacy_009_and_repair_script_is_outside_migrations():
    names = [path.name for path in apply_schema.select_migrations([])]
    assert "009_round3_phase2_hardening.sql" not in names
    assert "012_round3_atomic_state.sql" in names
    assert names == sorted(names)
    repair = ROOT / "backend" / "repairs" / "round3_phase2_data_repair.sql"
    assert repair.is_file()
    assert repair.parent.name != "sql"
    repair_sql = repair.read_text(encoding="utf-8").lower()
    assert "insert into public.hr_answers" in repair_sql
    assert "update public.application_rounds" in repair_sql
    # 009 remains untouched historical SQL and still contains its original DDL.
    legacy = _sql("009_round3_phase2_hardening.sql").lower()
    assert "create or replace function public.round3_merge_answer" in legacy
    with pytest.raises(SystemExit):
        apply_schema.select_migrations(["009_round3_phase2_hardening.sql"])


# ---------------------------------------------------------------------------
# Sticky capability detection
# ---------------------------------------------------------------------------


class _CapabilityClient:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def table(self, name):
        assert name == "hr_attempts"
        return self

    def select(self, *args, **kwargs):
        return self

    def in_(self, *args, **kwargs):
        return self

    def execute(self):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return SimpleNamespace(data=outcome)


def test_hr_attempts_transient_failure_does_not_poison_capability(monkeypatch):
    monkeypatch.setattr(applications, "_hr_attempts_available", None)
    rows = [{"id": "att-1", "application_id": "app-1"}]
    client = _CapabilityClient([RuntimeError("connection reset by peer"), rows])
    monkeypatch.setattr(applications, "get_supabase", lambda: client)

    assert applications._fetch_hr_attempts_for_apps(["app-1"]) == {}
    assert applications._hr_attempts_available is not False
    assert applications._fetch_hr_attempts_for_apps(["app-1"]) == {"app-1": rows[0]}
    assert client.calls == 2
    assert applications._hr_attempts_available is True


def test_hr_attempts_missing_relation_sticks_false_without_retrying(monkeypatch):
    monkeypatch.setattr(applications, "_hr_attempts_available", None)
    exc = RuntimeError("relation public.hr_attempts does not exist")
    exc.code = "42P01"
    client = _CapabilityClient([exc])
    monkeypatch.setattr(applications, "get_supabase", lambda: client)

    assert applications._fetch_hr_attempts_for_apps(["app-1"]) == {}
    assert applications._hr_attempts_available is False
    assert applications._fetch_hr_attempts_for_apps(["app-1"]) == {}
    assert client.calls == 1


# ---------------------------------------------------------------------------
# Atomic Round 3 state RPC (submit/finalize preserve concurrent answers)
# ---------------------------------------------------------------------------


class _RpcQuery:
    def __init__(self, client, table):
        self.client = client
        self.table = table
        self.operation = "select"
        self.payload = None
        self.filters = []
        self.limit_n = None

    def select(self, *args, **kwargs):
        self.operation = "select"
        return self

    def eq(self, column, value):
        self.filters.append((column, value))
        return self

    def in_(self, *args, **kwargs):
        return self

    def limit(self, value):
        self.limit_n = value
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
        client = self.client
        if self.operation != "select":
            client.table_writes.append((self.table, self.operation, copy.deepcopy(self.payload)))
            if self.table == "application_rounds" and self.operation in {"insert", "upsert", "update"}:
                client.round_row.update(copy.deepcopy(self.payload))
                if isinstance(self.payload, dict) and "details" in self.payload:
                    client.details = copy.deepcopy(self.payload["details"])
                    client.round_row["details"] = client.details
            return SimpleNamespace(data=[])
        if self.table == "application_rounds":
            return SimpleNamespace(data=[copy.deepcopy(client.round_row)])
        if self.table == "hr_attempts":
            return SimpleNamespace(data=[copy.deepcopy(client.attempt_row)])
        if self.table == "applications":
            return SimpleNamespace(data=[copy.deepcopy(client.application_row)])
        return SimpleNamespace(data=[])


class _AtomicClient:
    def __init__(self, details, *, attempt_status="in_progress"):
        self.details = copy.deepcopy(details)
        self.round_row = {
            "application_id": APPLICATION_ID,
            "round_number": 3,
            "round_type": "HR Interview",
            "round_status": "In Progress",
            "score": None,
            "completed_at": None,
            "pass_mark": 65.0,
            "details": self.details,
        }
        self.attempt_row = {
            "id": ATTEMPT_ID,
            "application_id": APPLICATION_ID,
            "status": attempt_status,
            "completed_at": None,
            "overall_score": None,
            "ai_recommendation": "Hold",
            "proctoring_risk_score": 0,
            "proctoring_severity": "SAFE",
        }
        self.application_row = {"id": APPLICATION_ID, "current_stage": "Interview"}
        self.rpc_calls = []
        self.table_writes = []
        self.fail_rpc = None

    def table(self, name):
        return _RpcQuery(self, name)

    def rpc(self, name, params):
        if self.fail_rpc:
            raise self.fail_rpc
        self.rpc_calls.append((name, copy.deepcopy(params)))
        if name == "round3_merge_answer":
            answers = self.details.setdefault("answers", {})
            answers[params["p_question_id"]] = copy.deepcopy(params["p_answer"])
            return SimpleNamespace(
                execute=lambda: SimpleNamespace(data=copy.deepcopy(self.details))
            )
        if name == "round3_apply_state":
            answers = self.details.get("answers")
            if not isinstance(answers, dict):
                answers = {}
            answers.update(copy.deepcopy(params.get("p_answer_updates") or {}))
            patch = {
                key: value
                for key, value in (params.get("p_details_patch") or {}).items()
                if key != "answers"
            }
            self.details.update(copy.deepcopy(patch))
            self.details["answers"] = answers
            for key in params.get("p_remove_keys") or []:
                self.details.pop(key, None)
            round_patch = params.get("p_round_patch") or {}
            if round_patch.get("round_status"):
                self.round_row["round_status"] = round_patch["round_status"]
            if "score" in round_patch:
                self.round_row["score"] = round_patch["score"]
            if "completed_at" in round_patch:
                self.round_row["completed_at"] = round_patch["completed_at"]
            attempt_patch = params.get("p_attempt_patch") or {}
            for key, value in attempt_patch.items():
                if key != "updated_at":
                    self.attempt_row[key] = copy.deepcopy(value)
            if params.get("p_keep_interview_stage"):
                if self.application_row.get("current_stage") not in {"Offer", "Closed"}:
                    self.application_row["current_stage"] = "Interview"
            self.round_row["details"] = self.details
            return SimpleNamespace(
                execute=lambda: SimpleNamespace(data=copy.deepcopy(self.details))
            )
        raise AssertionError(f"Unexpected RPC {name}")

    def live_answer(self, qid):
        return self.details["answers"][qid]


def _served():
    return [
        {
            "id": "q1",
            "category": "intro",
            "prompt": "Intro",
            "default_duration_sec": 90,
            "order_index": 1,
            "is_practice": False,
        },
        {
            "id": "q2",
            "category": "behavioral",
            "prompt": "Behavioral",
            "default_duration_sec": 90,
            "order_index": 2,
            "is_practice": False,
        },
    ]


def _answer(qid, status="completed", score=80.0):
    return {
        "attempt_id": ATTEMPT_ID,
        "question_id": qid,
        "question_prompt": f"Prompt {qid}",
        "question_category": "intro" if qid == "q1" else "behavioral",
        "is_practice": False,
        "evaluation_status": status,
        "audio_storage_path": f"{ATTEMPT_ID}/audio/{qid}.webm",
        "audio_duration_sec": 40.0,
        "transcript": f"answer {qid}" if status == "completed" else "",
        "scores": {"overall": score} if status == "completed" else {},
    }


def _patch_round3_env(monkeypatch, client):
    monkeypatch.setattr(
        round3,
        "_require_attempt_access",
        lambda *a, **k: copy.deepcopy(client.attempt_row),
    )
    monkeypatch.setattr(round3, "get_supabase", lambda: client)
    monkeypatch.setattr(round3, "_load_proctor_events", lambda *a, **k: [])


def _inject_worker_evaluation_after_load(monkeypatch, client, qid, score):
    original = round3._load_attempt_answers

    def wrapped(supabase, attempt_id, application_id, details=None):
        loaded_details, answers = original(
            supabase, attempt_id, application_id, details=details
        )
        # A worker commits a newer evaluation after submit/finalize read the
        # row, before it writes its own state update.
        newer = _answer(qid, status="completed", score=score)
        newer["evaluated_at"] = "2026-12-22T10:30:00+00:00"
        client.details["answers"][qid] = copy.deepcopy(newer)
        return loaded_details, answers

    monkeypatch.setattr(round3, "_load_attempt_answers", wrapped)


def test_submit_hr_attempt_uses_atomic_rpc_and_preserves_concurrent_answer(monkeypatch):
    details = {
        "answers": {"q1": _answer("q1", score=80.0), "q2": _answer("q2", score=70.0)},
        "served_questions": _served(),
        "started_at": "2026-12-22T10:00:00+00:00",
        "consent_at": "2026-12-22T10:00:00+00:00",
    }
    client = _AtomicClient(details)
    _patch_round3_env(monkeypatch, client)
    _inject_worker_evaluation_after_load(monkeypatch, client, "q2", 95.0)

    result = asyncio.run(
        round3.submit_hr_attempt(
            ATTEMPT_ID,
            AttemptSubmitPayload(),
            {"id": "candidate-1", "role": "candidate"},
        )
    )

    assert result["status"] == "completed"
    assert any(name == "round3_apply_state" for name, _ in client.rpc_calls)
    # The concurrent worker result survived; no stale full-details write ran.
    assert client.live_answer("q2")["scores"]["overall"] == 95.0
    assert client.round_row["round_status"] == "Under Review"
    assert client.attempt_row["status"] == "completed"
    assert not [
        op
        for op in client.table_writes
        if op[0] == "application_rounds" and op[1] in {"upsert", "update", "insert"}
    ]


def test_pending_submit_uses_atomic_rpc_and_preserves_concurrent_answer(monkeypatch):
    pending = _answer("q2", status="received")
    pending.pop("transcript", None)
    details = {
        "answers": {"q1": _answer("q1", score=80.0), "q2": pending},
        "served_questions": _served(),
        "started_at": "2026-12-22T10:00:00+00:00",
        "consent_at": "2026-12-22T10:00:00+00:00",
    }
    client = _AtomicClient(details)
    _patch_round3_env(monkeypatch, client)
    _inject_worker_evaluation_after_load(monkeypatch, client, "q1", 88.0)

    result = asyncio.run(
        round3.submit_hr_attempt(
            ATTEMPT_ID,
            AttemptSubmitPayload(),
            {"id": "candidate-1", "role": "candidate"},
        )
    )

    assert result["status"] == "processing"
    assert any(name == "round3_apply_state" for name, _ in client.rpc_calls)
    assert client.live_answer("q1")["scores"]["overall"] == 88.0
    assert client.live_answer("q2")["evaluation_status"] == "received"
    assert client.round_row["round_status"] == "Under Review"
    assert client.attempt_row["status"] == "completed"
    assert client.details["evaluation_status"] == "processing"
    assert not [
        op
        for op in client.table_writes
        if op[0] == "application_rounds" and op[1] in {"upsert", "update", "insert"}
    ]


def test_leave_early_atomic_rpc_sends_only_zero_answer_updates(monkeypatch):
    details = {
        "answers": {"q1": _answer("q1", score=80.0)},
        "served_questions": _served(),
        "started_at": "2026-12-22T10:00:00+00:00",
        "consent_at": "2026-12-22T10:00:00+00:00",
    }
    client = _AtomicClient(details)
    _patch_round3_env(monkeypatch, client)

    result = asyncio.run(
        round3.submit_hr_attempt(
            ATTEMPT_ID,
            AttemptSubmitPayload(
                leave_early=True,
                exit_reason="candidate_left_round",
            ),
            {"id": "candidate-1", "role": "candidate"},
        )
    )

    apply_calls = [
        params for name, params in client.rpc_calls if name == "round3_apply_state"
    ]
    assert apply_calls
    final_call = apply_calls[-1]
    assert set(final_call.get("p_answer_updates") or {}) == {"q2"}
    assert final_call["p_answer_updates"]["q2"]["evaluation_status"] == "unanswered"
    assert final_call["p_details_patch"]["left_early"] is True
    assert result["status"] == "completed"
    assert client.details["left_early"] is True
    assert client.live_answer("q2")["scores"]["overall"] == 0.0
    assert client.live_answer("q1")["scores"]["overall"] == 80.0


def test_finalize_round3_attempt_uses_atomic_rpc(monkeypatch):
    details = {
        "answers": {"q1": _answer("q1", score=80.0), "q2": _answer("q2", score=70.0)},
        "served_questions": _served(),
        "started_at": "2026-12-22T10:00:00+00:00",
        "consent_at": "2026-12-22T10:00:00+00:00",
    }
    client = _AtomicClient(details, attempt_status="completed")
    _patch_round3_env(monkeypatch, client)
    _inject_worker_evaluation_after_load(monkeypatch, client, "q2", 96.0)

    result = round3._finalize_round3_attempt(
        client, ATTEMPT_ID, APPLICATION_ID
    )

    assert result["status"] == "completed"
    assert any(name == "round3_apply_state" for name, _ in client.rpc_calls)
    assert client.live_answer("q2")["scores"]["overall"] == 96.0
    assert not [
        op
        for op in client.table_writes
        if op[0] == "application_rounds" and op[1] in {"upsert", "update", "insert"}
    ]


# ---------------------------------------------------------------------------
# Round 2 submit is delegated to one transactional RPC
# ---------------------------------------------------------------------------


class _Round2RpcClient:
    def __init__(self, fail=False):
        self.fail = fail
        self.rpc_calls = []
        self.table_writes = []

    def rpc(self, name, params):
        self.rpc_calls.append((name, params))
        if self.fail:
            raise RuntimeError("database connection lost")
        return SimpleNamespace(execute=lambda: SimpleNamespace(data={"ok": True}))

    def table(self, name):
        client = self

        class Q:
            def upsert(self, *a, **k):
                client.table_writes.append((name, "upsert"))
                return self

            def insert(self, *a, **k):
                client.table_writes.append((name, "insert"))
                return self

            def update(self, *a, **k):
                client.table_writes.append((name, "update"))
                return self

            def eq(self, *a, **k):
                return self

            def execute(self):
                return SimpleNamespace(data=[])

        return Q()


def test_round2_submit_uses_atomic_rpc_only(monkeypatch):
    persist = getattr(quiz_service, "_persist_round2_submission")
    client = _Round2RpcClient()
    persist(
        client,
        APPLICATION_ID,
        "candidate-1",
        round2_payload={
            "round_type": "Technical Quiz",
            "round_status": "Passed",
            "score": 90.0,
            "pass_mark": 80.0,
            "completed_at": "2026-12-22T10:00:00+00:00",
            "details": {"answers_submitted": {"q1": "a"}},
        },
        application_patch={
            "current_stage": "Interview",
            "current_round_number": 3,
            "updated_at": "2026-12-22T10:00:00+00:00",
        },
        round3_payload={
            "round_type": "HR Interview",
            "round_status": "Pending",
            "pass_mark": 65.0,
            "details": {"note": "qualified"},
        },
        events=[
            {
                "action": "round_2_completed",
                "from_status": "Pending",
                "to_status": "Passed",
                "metadata": {"score": 90.0},
            }
        ],
    )

    assert client.rpc_calls
    name, params = client.rpc_calls[0]
    assert name == "round2_submit_atomic"
    assert params["p_application_id"] == APPLICATION_ID
    assert params["p_round2"]["score"] == 90.0
    assert params["p_application_patch"]["current_stage"] == "Interview"
    assert params["p_round3"]["round_status"] == "Pending"
    assert params["p_events"][0]["action"] == "round_2_completed"
    assert client.table_writes == []


def test_round2_submit_rpc_failure_rolls_back_without_table_writes(monkeypatch):
    persist = getattr(quiz_service, "_persist_round2_submission")
    client = _Round2RpcClient(fail=True)
    with pytest.raises(HTTPException) as exc:
        persist(
            client,
            APPLICATION_ID,
            "candidate-1",
            round2_payload={
                "round_type": "Technical Quiz",
                "round_status": "Passed",
                "score": 90.0,
                "pass_mark": 80.0,
                "details": {},
            },
            application_patch={"current_stage": "Interview"},
            round3_payload=None,
            events=[],
        )

    assert exc.value.status_code == 503
    assert client.table_writes == []


# ---------------------------------------------------------------------------
# Application deletion: DB transaction first, storage cleanup best effort
# ---------------------------------------------------------------------------


class _DeleteRpcClient:
    def __init__(self, fail=False):
        self.fail = fail
        self.rpc_calls = []
        self.table_writes = []

    def rpc(self, name, params):
        self.rpc_calls.append((name, params))
        if self.fail:
            raise RuntimeError("database delete failed")
        return SimpleNamespace(execute=lambda: SimpleNamespace(data={"deleted": True}))

    def table(self, name):
        client = self

        class Q:
            def select(self, *a, **k):
                return self

            def eq(self, *a, **k):
                return self

            def limit(self, *a, **k):
                return self

            def delete(self):
                client.table_writes.append((name, "delete"))
                return self

            def execute(self):
                return SimpleNamespace(data=[])

        return Q()


def test_delete_application_rpc_commits_before_best_effort_storage(monkeypatch):
    order = []
    client = _DeleteRpcClient()
    monkeypatch.setattr(
        applications, "fetch_application", lambda _id: {"id": _id, "candidate_id": "c1"}
    )
    monkeypatch.setattr(
        applications, "_fetch_resume", lambda _id: {"storage_path": "c1/app/resume.pdf"}
    )
    monkeypatch.setattr(applications, "get_supabase", lambda: client)
    monkeypatch.setattr(
        applications,
        "delete_resume_if_present",
        lambda path: order.append(("resume", path)) or True,
    )
    monkeypatch.setattr(
        applications,
        "delete_media_file",
        lambda path: order.append(("media", path)) or True,
    )

    result = applications.delete_application(
        APPLICATION_ID, {"user_id": "c1", "role": "candidate"}
    )

    assert result["deleted"] is True
    assert result["resume_removed"] is True
    assert client.rpc_calls and client.rpc_calls[0][0] == "delete_application_atomic"
    assert client.table_writes == []
    assert ("resume", "c1/app/resume.pdf") in order


def test_delete_application_storage_failure_does_not_fail_after_commit(monkeypatch):
    client = _DeleteRpcClient()
    monkeypatch.setattr(
        applications, "fetch_application", lambda _id: {"id": _id, "candidate_id": "c1"}
    )
    monkeypatch.setattr(
        applications, "_fetch_resume", lambda _id: {"storage_path": "c1/app/resume.pdf"}
    )
    monkeypatch.setattr(applications, "get_supabase", lambda: client)
    monkeypatch.setattr(
        applications,
        "delete_resume_if_present",
        lambda path: (_ for _ in ()).throw(HTTPException(502, "storage failed")),
    )

    result = applications.delete_application(
        APPLICATION_ID, {"user_id": "c1", "role": "candidate"}
    )

    assert result["deleted"] is True
    assert result["resume_removed"] is False


def test_delete_application_rpc_failure_keeps_storage_untouched(monkeypatch):
    client = _DeleteRpcClient(fail=True)
    calls = []
    monkeypatch.setattr(
        applications, "fetch_application", lambda _id: {"id": _id, "candidate_id": "c1"}
    )
    monkeypatch.setattr(
        applications, "_fetch_resume", lambda _id: {"storage_path": "c1/app/resume.pdf"}
    )
    monkeypatch.setattr(applications, "get_supabase", lambda: client)
    monkeypatch.setattr(
        applications,
        "delete_resume_if_present",
        lambda path: calls.append(path) or True,
    )
    monkeypatch.setattr(
        applications,
        "delete_media_file",
        lambda path: calls.append(path) or True,
    )

    with pytest.raises(HTTPException) as exc:
        applications.delete_application(
            APPLICATION_ID, {"user_id": "c1", "role": "candidate"}
        )

    assert exc.value.status_code == 502
    assert calls == []
    assert client.table_writes == []


# ---------------------------------------------------------------------------
# /health/ready migration readiness
# ---------------------------------------------------------------------------


class _HealthSupabase:
    def __init__(self, probe_data=None, probe_error=None, has_rpc=True):
        self.probe_data = probe_data
        self.probe_error = probe_error
        self.has_rpc = has_rpc
        self.storage = SimpleNamespace(get_bucket=lambda name: {"id": name})
        if not has_rpc:
            self.rpc = None

    def table(self, name):
        return SimpleNamespace(
            select=lambda *a, **k: SimpleNamespace(
                limit=lambda *a, **k: SimpleNamespace(
                    execute=lambda: SimpleNamespace(data=[])
                )
            )
        )

    if True:

        def rpc(self, name, params):
            assert name == "schema_readiness_probe"
            if self.probe_error:
                raise self.probe_error
            return SimpleNamespace(
                execute=lambda: SimpleNamespace(data=self.probe_data)
            )


def _ready(monkeypatch, client):
    monkeypatch.setattr(health, "get_supabase", lambda: client)
    monkeypatch.setattr(
        health,
        "get_settings",
        lambda: SimpleNamespace(resume_bucket="resumes"),
    )
    return asyncio.run(health.ready())


def test_health_ready_requires_migration_probe_true(monkeypatch):
    probe = {
        "ready": True,
        "required": {"001_schema": True, "012_round3_atomic_state": True},
        "optional": {"002_scoring": False, "003_optimizations": False},
    }
    response = _ready(monkeypatch, _HealthSupabase(probe_data=probe))
    assert response.status_code == 200
    body = response.body.decode()
    assert '"migrations":true' in body.replace(" ", "").lower()


def test_health_ready_503_when_migration_probe_reports_missing(monkeypatch):
    probe = {
        "ready": False,
        "required": {"001_schema": True, "012_round3_atomic_state": False},
    }
    response = _ready(monkeypatch, _HealthSupabase(probe_data=probe))
    assert response.status_code == 503
    body = response.body.decode().replace(" ", "").lower()
    assert '"migrations":false' in body


def test_health_ready_503_when_migration_probe_unavailable(monkeypatch):
    response = _ready(
        monkeypatch, _HealthSupabase(probe_error=RuntimeError("missing RPC"))
    )
    assert response.status_code == 503
