"""Phase 1/2 regressions: attempt lookup, answer persistence and evidence gaps.

These tests encode the failure that produced a false 404 during Round 3:

* A transient ``hr_attempts`` read must be retried and must never poison later
  requests through a process-global availability flag.
* A lookup that cannot be completed returns 503, not 404. A 404 is reserved for
  an attempt that is genuinely absent.
* The answer ingest endpoint persists the queued answer record durably in
  ``application_rounds.details["answers"]`` and returns 202 immediately.
* The background worker evaluates queued answers and persists the trimmed
  ``hr_answers`` row with an upsert on ``(attempt_id, question_id)``; a failed
  critical write surfaces as 503 for the retryable path.
* Missing ``hr_answers`` rows are backfilled insert-only, never overwritten.
* A telemetry lookup failure marks this attempt's proctoring evidence as
  possibly incomplete and the report surfaces that flag.
"""

import logging
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.routers import round3
from backend.schemas.round3 import ProctorEventBatchRequest, ProctorEventItem


# ---------------------------------------------------------------------------
# Attempt lookup
# ---------------------------------------------------------------------------


class _LookupQuery:
    def __init__(self, client, table):
        self.client = client
        self.table = table
        self.filters = {}

    def select(self, *args, **kwargs):
        return self

    def eq(self, column, value):
        self.filters[column] = value
        return self

    def order(self, *args, **kwargs):
        return self

    def limit(self, *args, **kwargs):
        return self

    def execute(self):
        if self.table == "hr_attempts":
            if "id" in self.filters:
                key = "id"
            elif "application_id" in self.filters:
                key = "application_id"
            else:
                key = "other"
            outcomes = self.client.hr_outcomes.get(key) or []
            if outcomes:
                outcome = outcomes.pop(0)
                if isinstance(outcome, Exception):
                    raise outcome
                return SimpleNamespace(data=outcome)
            return SimpleNamespace(data=[])
        if self.table == "applications":
            return SimpleNamespace(data=self.client.app_rows)
        if self.table == "application_rounds":
            return SimpleNamespace(data=self.client.round_rows)
        return SimpleNamespace(data=[])


class _LookupSupabase:
    def __init__(self, hr_outcomes=None, app_rows=None, round_rows=None):
        self.hr_outcomes = {
            "id": [],
            "application_id": [],
            "other": [],
            **(hr_outcomes or {}),
        }
        self.app_rows = app_rows or []
        self.round_rows = round_rows or []

    def table(self, table):
        return _LookupQuery(self, table)


def _attempt(attempt_id="att-1", application_id="app-1", status="in_progress"):
    return {
        "id": attempt_id,
        "application_id": application_id,
        "candidate_id": "cand-1",
        "status": status,
    }


def test_lookup_retries_transient_failure_then_succeeds(monkeypatch):
    client = _LookupSupabase(
        hr_outcomes={"id": [RuntimeError("connection reset"), [_attempt()]]}
    )
    monkeypatch.setattr(round3, "get_supabase", lambda: client)
    monkeypatch.setattr(round3.time, "sleep", lambda _seconds: None)

    result = round3._get_attempt_or_404("att-1")

    assert result["id"] == "att-1"
    assert result["status"] == "in_progress"


def test_lookup_returns_503_when_database_unavailable(monkeypatch):
    client = _LookupSupabase(
        hr_outcomes={
            "id": [RuntimeError("db down"), RuntimeError("db down")],
            "application_id": [RuntimeError("db down"), RuntimeError("db down")],
        }
    )
    monkeypatch.setattr(round3, "get_supabase", lambda: client)
    monkeypatch.setattr(round3.time, "sleep", lambda _seconds: None)

    with pytest.raises(HTTPException) as exc_info:
        round3._get_attempt_or_404("att-1")

    assert exc_info.value.status_code == 503


def test_lookup_returns_404_only_when_attempt_truly_absent(monkeypatch):
    client = _LookupSupabase(hr_outcomes={"id": [[]], "application_id": [[]]})
    monkeypatch.setattr(round3, "get_supabase", lambda: client)

    with pytest.raises(HTTPException) as exc_info:
        round3._get_attempt_or_404("att-1")

    assert exc_info.value.status_code == 404


def test_transient_lookup_failure_does_not_poison_later_requests(monkeypatch):
    client = _LookupSupabase(
        hr_outcomes={
            "id": [
                RuntimeError("db down"),
                RuntimeError("db down"),
                [_attempt()],
            ],
            "application_id": [
                RuntimeError("db down"),
                RuntimeError("db down"),
            ],
        }
    )
    monkeypatch.setattr(round3, "get_supabase", lambda: client)
    monkeypatch.setattr(round3.time, "sleep", lambda _seconds: None)

    with pytest.raises(HTTPException) as exc_info:
        round3._get_attempt_or_404("att-1")
    assert exc_info.value.status_code == 503

    result = round3._get_attempt_or_404("att-1")
    assert result["id"] == "att-1"


def test_lookup_logs_attempt_id_and_exception_type(monkeypatch, caplog):
    client = _LookupSupabase(
        hr_outcomes={
            "id": [RuntimeError("db down"), RuntimeError("db down")],
            "application_id": [RuntimeError("db down"), RuntimeError("db down")],
        }
    )
    monkeypatch.setattr(round3, "get_supabase", lambda: client)
    monkeypatch.setattr(round3.time, "sleep", lambda _seconds: None)
    caplog.set_level(logging.WARNING, logger="proctoring")

    with pytest.raises(HTTPException):
        round3._get_attempt_or_404("att-log")

    assert "att-log" in caplog.text
    assert "RuntimeError" in caplog.text


def test_write_path_rechecks_status_on_every_request(monkeypatch):
    statuses = iter(["in_progress", "completed"])
    monkeypatch.setattr(
        round3,
        "_get_attempt_or_404",
        lambda _attempt_id: {**_attempt(), "status": next(statuses)},
    )
    monkeypatch.setattr(
        round3,
        "_require_application_access",
        lambda *_args, **_kwargs: {"id": "app-1", "candidate_id": "cand-1"},
    )
    user = {"id": "cand-1", "role": "candidate"}

    first = round3._require_attempt_access("att-1", user, recruiter_ok=False)
    second = round3._require_attempt_access("att-1", user, recruiter_ok=False)

    assert first["status"] == "in_progress"
    assert second["status"] == "completed"


def test_lookup_by_application_prefers_in_progress_attempt(monkeypatch):
    client = _LookupSupabase(
        hr_outcomes={
            "id": [[]],
            "application_id": [
                [
                    _attempt(attempt_id="att-done", status="completed"),
                    _attempt(attempt_id="att-live", status="in_progress"),
                ]
            ],
        }
    )
    monkeypatch.setattr(round3, "get_supabase", lambda: client)

    result = round3._get_attempt_or_404("app-1")

    assert result["id"] == "att-live"
    assert result["status"] == "in_progress"


def test_lookup_cache_hits_and_expires_and_never_caches_errors(monkeypatch):
    round3._clear_attempt_lookup_cache()
    clock = {"now": 100.0}
    monkeypatch.setattr(round3.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(round3.time, "sleep", lambda _seconds: None)

    calls = {"count": 0}

    class _CountingClient(_LookupSupabase):
        def table(self, table):
            if table == "hr_attempts":
                calls["count"] += 1
            return super().table(table)

    client = _CountingClient(
        hr_outcomes={
            "id": [
                RuntimeError("db down"),
                RuntimeError("db down"),
                [_attempt(attempt_id="att-cache", application_id="app-cache")],
                [_attempt(attempt_id="att-cache", application_id="app-cache", status="completed")],
            ],
            "application_id": [
                RuntimeError("db down"),
                RuntimeError("db down"),
            ],
        }
    )
    monkeypatch.setattr(round3, "get_supabase", lambda: client)

    try:
        # Errors must never be cached.
        with pytest.raises(HTTPException) as exc_info:
            round3._get_attempt_or_404("att-cache", use_cache=True)
        assert exc_info.value.status_code == 503

        # Next call queries DB and populates cache.
        first = round3._get_attempt_or_404("att-cache", use_cache=True)
        assert first["status"] == "in_progress"
        count_after_first = calls["count"]

        # Within TTL, repeated telemetry lookups hit cache with zero DB queries.
        second = round3._get_attempt_or_404("att-cache", use_cache=True)
        assert second["status"] == "in_progress"
        assert calls["count"] == count_after_first

        # Invalidation drops the entry immediately.
        round3._invalidate_attempt_lookup_cache("app-cache")
        third = round3._get_attempt_or_404("att-cache", use_cache=True)
        assert third["status"] == "completed"
        assert calls["count"] > count_after_first
    finally:
        round3._clear_attempt_lookup_cache()


def test_attempt_status_endpoint_reports_authoritative_terminal_flag(monkeypatch):
    monkeypatch.setattr(
        round3,
        "_require_attempt_access",
        lambda *_args, **_kwargs: _attempt(attempt_id="att-1", application_id="app-1", status="in_progress"),
    )
    active = round3.get_hr_attempt_status("att-1", {"id": "cand-1", "role": "candidate"})
    assert active == {
        "attempt_id": "att-1",
        "application_id": "app-1",
        "status": "in_progress",
        "terminal": False,
    }

    monkeypatch.setattr(
        round3,
        "_require_attempt_access",
        lambda *_args, **_kwargs: _attempt(attempt_id="att-1", application_id="app-1", status="completed"),
    )
    done = round3.get_hr_attempt_status("att-1", {"id": "cand-1", "role": "candidate"})
    assert done["terminal"] is True
    assert done["status"] == "completed"


# ---------------------------------------------------------------------------
# Answer persistence
# ---------------------------------------------------------------------------


class _PersistenceQuery:
    def __init__(self, client, table):
        self.client = client
        self.table = table
        self.operation = "select"
        self.payload = None
        self.on_conflict = None
        self.filters = {}

    def select(self, *args, **kwargs):
        self.operation = "select"
        return self

    def eq(self, column, value):
        self.filters[column] = value
        return self

    def order(self, *args, **kwargs):
        return self

    def limit(self, *args, **kwargs):
        return self

    def insert(self, payload):
        self.operation = "insert"
        self.payload = payload
        return self

    def update(self, payload):
        self.operation = "update"
        self.payload = payload
        return self

    def upsert(self, payload, on_conflict=None, ignore_duplicates=False):
        self.operation = "upsert"
        self.payload = payload
        self.on_conflict = on_conflict
        return self

    def execute(self):
        self.client.ops.append(
            {
                "table": self.table,
                "operation": self.operation,
                "payload": self.payload,
                "on_conflict": self.on_conflict,
                "filters": dict(self.filters),
            }
        )
        if self.table == "hr_answers":
            if self.operation == "select":
                return SimpleNamespace(data=list(self.client.hr_rows))
            if self.operation in {"insert", "upsert"}:
                self.client.hr_write_attempts += 1
                if self.client.hr_failures:
                    self.client.hr_failures -= 1
                    raise RuntimeError("transient hr_answers failure")
                rows = self.payload if isinstance(self.payload, list) else [self.payload]
                existing = {str(row.get("question_id")) for row in self.client.hr_rows}
                for row in rows:
                    if str(row.get("question_id")) not in existing:
                        self.client.hr_rows.append(dict(row))
                        existing.add(str(row.get("question_id")))
                return SimpleNamespace(data=rows)
        if self.table == "application_rounds":
            if self.operation == "select":
                return SimpleNamespace(
                    data=[
                        {
                            "details": self.client.details,
                            "score": self.client.score,
                            "round_status": "In Progress",
                            "completed_at": None,
                        }
                    ]
                )
            if self.operation == "update":
                if isinstance(self.payload, dict) and "details" in self.payload:
                    self.client.details = self.payload["details"]
                if isinstance(self.payload, dict) and "score" in self.payload:
                    self.client.score = self.payload["score"]
                return SimpleNamespace(data=[])
            if self.operation == "upsert":
                self.client.round_upserts.append(self.payload)
                return SimpleNamespace(data=[])
            return SimpleNamespace(data=[])
        if self.table == "hr_attempts":
            return SimpleNamespace(data=[])
        return SimpleNamespace(data=[])


class _PersistenceSupabase:
    def __init__(self, details=None, hr_rows=None, rpc_result=None):
        self.details = details or {"answers": {}}
        self.hr_rows = list(hr_rows or [])
        self.score = None
        self.ops = []
        self.round_upserts = []
        self.hr_write_attempts = 0
        self.hr_failures = 0
        self.rpc_calls = []
        self.rpc_result = rpc_result or {"answers": {}}

    def table(self, table):
        return _PersistenceQuery(self, table)

    def rpc(self, name, params):
        self.rpc_calls.append((name, params))
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=self.rpc_result))


def _audio():
    return SimpleNamespace(file=BytesIO(b"x" * 1000), content_type="audio/webm")


def _eval_result():
    return {
        "transcript": "A structured answer.",
        "audible": True,
        "evidence_quotes": [],
        "scores": {"relevance": 82.0, "clarity": 84.0, "behavioral": 80.0, "overall": 82.0},
        "delivery_metrics": {"duration_sec": 45.0},
        "ai_reasoning": "Clear and relevant.",
        "strengths": ["Structured response"],
        "improvements": [],
        "evaluation_status": "completed",
        "needs_human_review": False,
        "review_reasons": [],
        "reason_code": "",
        "retryable": False,
        "injection_attempt": False,
    }


def _run_answer(monkeypatch, client):
    monkeypatch.setattr(
        round3,
        "_require_attempt_access",
        lambda *_args, **_kwargs: {
            "id": "att-1",
            "application_id": "app-1",
            "status": "in_progress",
        },
    )
    monkeypatch.setattr(round3, "get_supabase", lambda: client)
    monkeypatch.setattr(round3, "_find_stored_answer", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        round3, "upload_audio", lambda *_args, **_kwargs: "att-1/audio/q1.webm"
    )
    monkeypatch.setattr(
        round3,
        "create_signed_audio_url",
        lambda _path: "https://example.test/audio.webm",
    )
    monkeypatch.setattr(
        round3, "_evaluate_answer_with_ai", lambda *_args, **_kwargs: _eval_result()
    )
    return round3.submit_hr_answer(
        "att-1",
        question_id="q1",
        duration_sec=45.0,
        audio=_audio(),
        user={"id": "cand-1", "role": "candidate"},
    )


def _stored_answer_from_answer_call(client):
    assert client.rpc_calls
    name, params = client.rpc_calls[-1]
    assert name == "round3_merge_answer"
    return params["p_answer"]


def _completed_hr_row(client):
    stored = _stored_answer_from_answer_call(client)
    completed = round3._apply_eval_to_record(stored, _eval_result())
    return round3._hr_answer_row_from_record("att-1", "q1", completed)


def test_answer_persist_upserts_on_attempt_question(monkeypatch):
    client = _PersistenceSupabase()

    result = _run_answer(monkeypatch, client)

    # Ingest is fast and durable: the clip is queued as "received" with no
    # inline evaluation or hr_answers write.
    assert result["status"] == "accepted"
    assert result["evaluation"]["evaluation_status"] == "received"
    stored = _stored_answer_from_answer_call(client)
    assert stored["evaluation_status"] == "received"
    assert client.hr_write_attempts == 0

    # The worker writes the finished answer to hr_answers with an upsert.
    round3._write_hr_answer_row(client, _completed_hr_row(client))
    upserts = [
        op
        for op in client.ops
        if op["table"] == "hr_answers" and op["operation"] == "upsert"
    ]
    assert upserts
    assert upserts[0]["on_conflict"] == "attempt_id,question_id"


def test_answer_persist_retries_transient_failure_once(monkeypatch):
    client = _PersistenceSupabase()

    result = _run_answer(monkeypatch, client)
    assert result["status"] == "accepted"
    row = _completed_hr_row(client)
    client.hr_failures = 1

    round3._write_hr_answer_row(client, row)

    assert client.hr_write_attempts == 2


def test_answer_persist_final_failure_surfaces_503(monkeypatch):
    client = _PersistenceSupabase()

    _run_answer(monkeypatch, client)
    row = _completed_hr_row(client)
    client.hr_failures = 10

    with pytest.raises(HTTPException) as exc_info:
        round3._write_hr_answer_row(client, row)

    assert exc_info.value.status_code == 503


def test_answer_persist_uses_atomic_details_merge(monkeypatch):
    client = _PersistenceSupabase(rpc_result={"answers": {"q1": {"question_id": "q1"}}})

    _run_answer(monkeypatch, client)

    assert client.rpc_calls
    assert client.rpc_calls[0][0] == "round3_merge_answer"
    assert client.rpc_calls[0][1]["p_question_id"] == "q1"


def test_backfill_inserts_only_missing_rows(monkeypatch):
    client = _PersistenceSupabase(
        details={
            "answers": {
                "q0": {"question_id": "q0", "transcript": "practice"},
                "q1": {"question_id": "q1", "transcript": "answer one"},
            }
        },
        hr_rows=[{"question_id": "q0", "transcript": "practice"}],
    )

    round3._backfill_hr_answers(client, "att-1", "app-1")

    inserts = [
        op
        for op in client.ops
        if op["table"] == "hr_answers" and op["operation"] == "insert"
    ]
    assert len(inserts) == 1
    rows = inserts[0]["payload"]
    assert [row["question_id"] for row in rows] == ["q1"]


def test_backfill_never_overwrites_existing_row(monkeypatch):
    client = _PersistenceSupabase(
        details={
            "answers": {
                "q0": {"question_id": "q0", "transcript": "practice"},
                "q1": {"question_id": "q1", "transcript": "answer one"},
            }
        },
        hr_rows=[{"question_id": "q0", "transcript": "practice"}],
    )

    round3._backfill_hr_answers(client, "att-1", "app-1")

    writes = [
        op
        for op in client.ops
        if op["table"] == "hr_answers" and op["operation"] != "select"
    ]
    assert all(op["operation"] == "insert" for op in writes)


def test_backfill_is_idempotent(monkeypatch):
    client = _PersistenceSupabase(
        details={
            "answers": {
                "q1": {"question_id": "q1", "transcript": "answer one"},
            }
        },
        hr_rows=[],
    )

    round3._backfill_hr_answers(client, "att-1", "app-1")
    round3._backfill_hr_answers(client, "att-1", "app-1")

    inserts = [
        op
        for op in client.ops
        if op["table"] == "hr_answers" and op["operation"] == "insert"
    ]
    assert len(inserts) == 1


# ---------------------------------------------------------------------------
# Proctoring evidence integrity
# ---------------------------------------------------------------------------


class _FlagQuery:
    def __init__(self, client, table):
        self.client = client
        self.table = table
        self.operation = "select"
        self.payload = None
        self.filters = {}

    def select(self, *args, **kwargs):
        self.operation = "select"
        return self

    def eq(self, column, value):
        self.filters[column] = value
        return self

    def limit(self, *args, **kwargs):
        return self

    def order(self, *args, **kwargs):
        return self

    def update(self, payload):
        self.operation = "update"
        self.payload = payload
        return self

    def execute(self):
        if self.table == "hr_attempts":
            return SimpleNamespace(data=[{"application_id": "app-1"}])
        if self.table == "application_rounds":
            if self.operation == "select":
                return SimpleNamespace(data=[{"details": self.client.details}])
            if self.operation == "update":
                self.client.updates.append(self.payload)
                self.client.details = self.payload.get("details", self.client.details)
                return SimpleNamespace(data=[])
        return SimpleNamespace(data=[])


class _FlagSupabase:
    def __init__(self, details=None):
        self.details = details or {"answers": {}}
        self.updates = []

    def table(self, table):
        return _FlagQuery(self, table)


def test_proctoring_lookup_failure_marks_evidence_incomplete(monkeypatch):
    client = _FlagSupabase()

    def fail_lookup(*_args, **_kwargs):
        raise HTTPException(
            status_code=503,
            detail="Could not verify your interview session. Please retry.",
        )

    monkeypatch.setattr(round3, "_check_rate_limit", lambda _attempt_id: None)
    monkeypatch.setattr(round3, "_require_attempt_access", fail_lookup)
    monkeypatch.setattr(round3, "get_supabase", lambda: client)
    batch = ProctorEventBatchRequest(
        events=[ProctorEventItem(event_type="TAB_SWITCH", kind="direct")]
    )

    with pytest.raises(HTTPException) as exc_info:
        round3.ingest_proctoring_events(
            "att-1", batch, {"id": "cand-1", "role": "candidate"}
        )

    assert exc_info.value.status_code == 503
    assert client.updates
    details = client.updates[-1]["details"]
    assert details["proctoring_evidence_incomplete"] is True
    assert details["proctoring_evidence_gap"]["attempt_id"] == "att-1"


class _ReportQuery:
    def __init__(self, client, table):
        self.client = client
        self.table = table

    def select(self, *args, **kwargs):
        return self

    def eq(self, *args, **kwargs):
        return self

    def limit(self, *args, **kwargs):
        return self

    def order(self, *args, **kwargs):
        return self

    def execute(self):
        if self.table == "applications":
            return SimpleNamespace(
                data=[
                    {
                        "id": "app-1",
                        "candidate_id": "cand-1",
                        "job_role_id": "role-1",
                        "current_stage": "Interview",
                        "decision_status": "Shortlisted",
                    }
                ]
            )
        if self.table == "application_rounds":
            return SimpleNamespace(
                data=[
                    {
                        "score": 80.0,
                        "round_status": "Under Review",
                        "completed_at": "2026-12-04T18:12:00+00:00",
                        "details": self.client.details,
                    }
                ]
            )
        if self.table == "hr_attempts":
            return SimpleNamespace(data=[])
        if self.table == "job_roles":
            return SimpleNamespace(data=[{"title": "Engineer"}])
        return SimpleNamespace(data=[])


class _ReportStorage:
    def from_(self, _bucket):
        return self

    def list(self, _prefix, _options=None):
        return []


class _ReportSupabase:
    def __init__(self, details):
        self.details = details

    def table(self, table):
        return _ReportQuery(self, table)

    @property
    def storage(self):
        return _ReportStorage()


def test_report_surfaces_proctoring_evidence_incomplete(monkeypatch):
    details = {
        "answers": {},
        "proctoring_evidence_incomplete": True,
        "proctoring_evidence_gap": {
            "attempt_id": "att-1",
            "reason": "attempt lookup failed after a transient database error",
        },
    }
    client = _ReportSupabase(details)
    monkeypatch.setattr(round3, "get_supabase", lambda: client)
    monkeypatch.setattr(
        round3, "_load_attempt_answers", lambda *_args, **_kwargs: (details, {})
    )
    monkeypatch.setattr(round3, "_load_proctor_events", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(round3, "create_signed_audio_urls", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(round3, "create_signed_snapshot_urls", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(
        round3, "create_signed_snapshot_url", lambda *_args, **_kwargs: ""
    )

    report = round3.get_hr_application_report(
        "app-1", {"id": "rec-1", "role": "recruiter"}
    )

    assert report["proctoring"]["evidence_incomplete"] is True
    assert report["proctoring_evidence_incomplete"] is True


# ---------------------------------------------------------------------------
# Supabase client timeouts
# ---------------------------------------------------------------------------


def test_supabase_client_sets_explicit_timeouts(monkeypatch):
    from backend.db import client as db_client

    captured = {}

    def fake_create_client(url, key, options=None):
        captured["url"] = url
        captured["key"] = key
        captured["options"] = options
        return object()

    monkeypatch.setattr(db_client, "create_client", fake_create_client)
    db_client.get_supabase.cache_clear()
    try:
        db_client.get_supabase()
    finally:
        db_client.get_supabase.cache_clear()

    options = captured["options"]
    assert options is not None
    assert options.postgrest_client_timeout == 15.0
    assert options.storage_client_timeout == 15
