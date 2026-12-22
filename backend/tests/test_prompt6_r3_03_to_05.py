"""Prompt 6 (part 1) regression tests for R3-03, R3-04, and R3-05.

Covers:
- R3-03: Routine interval flooding in Round 2/3 fallback proctoring never evicts
  violation/direct events; tech_ Round 2 attempts bypass doomed UUID FK insert.
- R3-04: Reconduct isolates old events and media strictly by attempt id (and
  reconducted_at fallback cutoff) without bulk-deleting stored evidence.
- R3-05: Unserved question IDs are rejected by /answers and excluded from
  _compute_running_score; worker claims/lists pending answers via indexed RPC
  (017_round3_pending_queue_rpc.sql) with FOR UPDATE SKIP LOCKED.
"""

from __future__ import annotations

import asyncio
import io
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, UploadFile

from backend.routers import round3
from backend.schemas.round3 import ProctorEventBatchRequest, ProctorEventItem
from backend.services import applications as app_service
from backend.services import round3_worker


REPO_ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# R3-03: Proctoring fallback truncation & tech_ FK avoidance
# ---------------------------------------------------------------------------


def test_r3_03_interval_flood_does_not_evict_violations_in_round_fallback(monkeypatch):
    stored_details = {"proctoring_events": []}

    class _FallbackDB:
        def table(self, name: str):
            assert name == "application_rounds"

            class _Q:
                def __init__(self):
                    self._op = "select"
                    self._payload = None

                def select(self, *a, **k):
                    self._op = "select"
                    return self

                def update(self, payload):
                    self._op = "update"
                    self._payload = payload
                    return self

                def eq(self, *a, **k):
                    return self

                def limit(self, *a, **k):
                    return self

                def execute(self):
                    if self._op == "select":
                        return SimpleNamespace(data=[{"details": dict(stored_details)}])
                    if self._op == "update":
                        stored_details.update(self._payload["details"])
                        return SimpleNamespace(data=[{"details": dict(stored_details)}])
                    return SimpleNamespace(data=[])

            return _Q()

    monkeypatch.setattr(round3, "get_supabase", lambda: _FallbackDB())

    # 1. Record an early violation + direct snapshot event
    assert round3._store_proctor_events_in_round(
        "app-flood",
        [
            {"event_type": "PHONE_DETECTED", "kind": "violation", "severity": "HIGH", "timestamp": "2026-12-22T10:00:00+00:00"},
            {"event_type": "FACE_CENTERED", "kind": "direct", "severity": "SAFE", "timestamp": "2026-12-22T10:00:05+00:00"},
        ],
        round_number=3,
    )

    # 2. Flood with MORE than MAX_STORED_PROCTOR_EVENTS routine interval heartbeats
    flood = [
        {"event_type": "FACE_CENTERED", "kind": "interval", "severity": "SAFE", "timestamp": f"2026-12-22T10:{i // 60:02d}:{i % 60:02d}+00:00"}
        for i in range(round3.MAX_STORED_PROCTOR_EVENTS + 75)
    ]
    assert round3._store_proctor_events_in_round("app-flood", flood, round_number=3)

    kept = stored_details["proctoring_events"]
    kept_types = {(ev["event_type"], ev["kind"]) for ev in kept}
    assert ("PHONE_DETECTED", "violation") in kept_types
    assert ("FACE_CENTERED", "direct") in kept_types


def test_r3_03_tech_attempt_routes_directly_to_round2_store_without_fk_insert(monkeypatch):
    proctor_table_calls = []

    class _SpyDB:
        def table(self, name: str):
            proctor_table_calls.append(name)
            raise AssertionError("tech_ attempts must not insert into UUID-keyed proctor_events")

    stored_calls = []
    monkeypatch.setattr(round3, "get_supabase", lambda: _SpyDB())
    monkeypatch.setattr(
        round3,
        "_require_attempt_access",
        lambda *a, **k: {"id": "tech_app-r2", "application_id": "app-r2", "status": "in_progress"},
    )
    monkeypatch.setattr(round3, "_check_rate_limit", lambda *a, **k: None)
    monkeypatch.setattr(
        round3,
        "_store_proctor_events_in_round",
        lambda app_id, rows, round_number=3: stored_calls.append((app_id, round_number, rows)) or True,
    )

    res = round3.ingest_proctoring_events(
        "tech_app-r2",
        ProctorEventBatchRequest(events=[ProctorEventItem(event_type="TAB_SWITCH", kind="violation")]),
        {"id": "cand-1"},
    )
    assert res["status"] == "ok"
    assert proctor_table_calls == []
    assert stored_calls and stored_calls[0][1] == 2


# ---------------------------------------------------------------------------
# R3-04: Reconduct isolation by attempt_id (no bulk delete of server evidence)
# ---------------------------------------------------------------------------


def test_r3_04_reconduct_preserves_evidence_and_isolates_report_and_proctoring(monkeypatch):
    now = datetime.now(timezone.utc)
    old_ts = (now - timedelta(hours=1)).isoformat()

    state = {
        "application": {
            "id": "app-r3",
            "candidate_id": "cand-1",
            "job_role_id": "role-1",
            "decision_status": "Shortlisted",
            "current_stage": "Interview",
            "current_round_number": 3,
        },
        "round3": {
            "application_id": "app-r3",
            "round_number": 3,
            "round_type": "HR Interview",
            "round_status": "Under Review",
            "score": 82.0,
            "started_at": old_ts,
            "completed_at": old_ts,
            "details": {
                "answers": {"q1": {"question_id": "q1", "scores": {"overall": 82}}},
                "proctoring": {"risk_score": 45, "severity": "HIGH"},
                "proctoring_events": [
                    {"attempt_id": "att-old", "event_type": "PHONE_DETECTED", "kind": "violation", "timestamp": old_ts}
                ],
                "proctoring_evidence_incomplete": True,
                "proctoring_evidence_gap": {"attempt_id": "att-old", "reason": "glitch"},
                "served_questions": [{"id": "q1", "category": "intro", "prompt": "Intro"}],
            },
        },
        "hr_attempts": [
            {
                "id": "att-old",
                "application_id": "app-r3",
                "status": "completed",
                "started_at": old_ts,
                "completed_at": old_ts,
                "created_at": old_ts,
            }
        ],
        "proctor_events": [
            {
                "id": "ev-1",
                "attempt_id": "att-old",
                "event_type": "PHONE_DETECTED",
                "kind": "violation",
                "severity": "HIGH",
                "timestamp": old_ts,
            }
        ],
        "snapshots": {
            "att-old/snapshots": [{"name": "PHONE_DETECTED_1.jpg", "created_at": old_ts}],
            "app-r3/snapshots": [{"name": "PHONE_DETECTED_legacy.jpg", "created_at": old_ts}],
            "att-new/snapshots": [],
        },
        "deletes": [],
    }

    class _FakeStorage:
        def from_(self, bucket: str):
            class _Bucket:
                def list(self, prefix: str, opts: dict | None = None):
                    if bucket == "hr-snapshots":
                        return list(state["snapshots"].get(prefix, []))
                    return []

                def remove(self, paths):
                    state["deletes"].append(("storage", bucket, list(paths)))

            return _Bucket()

    class _FakeDB:
        def __init__(self):
            self.storage = _FakeStorage()

        def table(self, name: str):
            class _Q:
                def __init__(self):
                    self._op = "select"
                    self._payload = None
                    self._filters = []

                def select(self, *a, **k):
                    self._op = "select"
                    return self

                def update(self, payload):
                    self._op = "update"
                    self._payload = payload
                    return self

                def insert(self, payload):
                    self._op = "insert"
                    self._payload = payload
                    return self

                def delete(self):
                    self._op = "delete"
                    return self

                def eq(self, col, val):
                    self._filters.append(("eq", col, val))
                    return self

                def order(self, *a, **k):
                    return self

                def limit(self, *a, **k):
                    return self

                def execute(self):
                    if self._op == "delete":
                        state["deletes"].append(("table", name, list(self._filters)))
                        if name == "proctor_events":
                            raise AssertionError("Reconduct must NOT bulk-delete proctor_events")
                        return SimpleNamespace(data=[])
                    if name == "application_rounds":
                        if self._op == "select":
                            return SimpleNamespace(data=[dict(state["round3"])])
                        if self._op == "update":
                            state["round3"].update(self._payload)
                            return SimpleNamespace(data=[dict(state["round3"])])
                    elif name == "applications":
                        if self._op == "select":
                            return SimpleNamespace(data=[dict(state["application"])])
                        if self._op == "update":
                            state["application"].update(self._payload)
                    elif name == "hr_attempts":
                        if self._op == "select":
                            rows = list(state["hr_attempts"])
                            for _, col, val in self._filters:
                                rows = [r for r in rows if r.get(col) == val]
                            return SimpleNamespace(data=rows)
                        if self._op == "update":
                            for row in state["hr_attempts"]:
                                row.update(self._payload)
                            return SimpleNamespace(data=list(state["hr_attempts"]))
                    elif name == "proctor_events":
                        rows = list(state["proctor_events"])
                        for _, col, val in self._filters:
                            rows = [r for r in rows if r.get(col) == val]
                        return SimpleNamespace(data=rows)
                    return SimpleNamespace(data=[])

            return _Q()

    db = _FakeDB()
    monkeypatch.setattr(app_service, "get_supabase", lambda: db)
    monkeypatch.setattr(round3, "get_supabase", lambda: db)
    monkeypatch.setattr(app_service, "fetch_application", lambda app_id: dict(state["application"]))
    monkeypatch.setattr(round3, "_require_application_access", lambda *a, **k: dict(state["application"]))
    monkeypatch.setattr(round3, "create_signed_snapshot_urls", lambda paths, expires_in=3600: {p: f"https://signed/{p}" for p in paths})
    monkeypatch.setattr(round3, "create_signed_audio_urls", lambda paths, expires_in=3600: {})
    monkeypatch.setattr(round3, "load_round3_questions", lambda *a, **k: [])

    # 1. Run Round 3 reconduct
    app_service.reconduct_application_round(
        "app-r3", 3, "Mic glitch during previous run", {"user_id": "rec-1", "email": "rec@example.com"}
    )

    # Server evidence must NOT be deleted (only hr_answers rows are cleaned as before),
    # and stale proctoring evidence-gap markers must be cleared from active details.
    assert ("table", "proctor_events", [("eq", "attempt_id", "att-old")]) not in state["deletes"]
    assert not any(entry[0] == "storage" for entry in state["deletes"])
    assert "proctoring_evidence_incomplete" not in state["round3"]["details"]
    assert "proctoring_evidence_gap" not in state["round3"]["details"]

    # 2. Report immediately after reconduct (before candidate restarts) must NOT show old abandoned attempt's events/snapshots
    report_before_restart = round3.get_hr_application_report("app-r3", {"id": "rec-1", "role": "recruiter"})
    assert report_before_restart["proctoring"]["events"] == []
    assert report_before_restart["proctoring"]["snapshots"] == []
    assert report_before_restart["proctoring"]["evidence_incomplete"] is False

    # 3. Once candidate starts new attempt att-new, report and proctoring report must isolate to att-new only
    new_ts = datetime.now(timezone.utc).isoformat()
    state["hr_attempts"].insert(
        0,
        {
            "id": "att-new",
            "application_id": "app-r3",
            "status": "in_progress",
            "started_at": new_ts,
            "created_at": new_ts,
        },
    )
    state["round3"]["details"]["started_at"] = new_ts

    report_after_start = round3.get_hr_application_report("app-r3", {"id": "rec-1", "role": "recruiter"})
    assert report_after_start["proctoring"]["events"] == []
    assert report_after_start["proctoring"]["snapshots"] == []

    monkeypatch.setattr(
        round3,
        "_require_attempt_access",
        lambda *a, **k: dict(state["hr_attempts"][0]),
    )
    proc_report = asyncio.run(
        round3.get_attempt_proctoring_report("att-new", {"id": "rec-1", "role": "recruiter"})
    )
    assert proc_report["events"] == []
    assert proc_report["snapshots"] == []


# ---------------------------------------------------------------------------
# R3-05: Unserved question_id rejection & indexed worker queue RPC
# ---------------------------------------------------------------------------


def test_r3_05_submit_answer_rejects_unserved_question_id(monkeypatch):
    round_details = {
        "answers": {},
        "served_questions": [
            {"id": "q0", "category": "practice", "prompt": "Practice"},
            {"id": "q1_served", "category": "intro", "prompt": "Served intro"},
        ],
    }

    class _AnswerDB:
        def table(self, name: str):
            class _Q:
                def select(self, *a, **k):
                    return self

                def eq(self, *a, **k):
                    return self

                def limit(self, *a, **k):
                    return self

                def execute(self):
                    if name == "application_rounds":
                        return SimpleNamespace(data=[{"details": dict(round_details)}])
                    return SimpleNamespace(data=[])

            return _Q()

    monkeypatch.setattr(round3, "get_supabase", lambda: _AnswerDB())
    monkeypatch.setattr(round3, "_check_answer_rate_limit", lambda *a, **k: None)
    monkeypatch.setattr(
        round3,
        "_require_round3_write_access",
        lambda *a, **k: {"id": "att-1", "application_id": "app-1", "status": "in_progress"},
    )
    monkeypatch.setattr(round3, "upload_audio", lambda *a, **k: pytest.fail("Should not upload audio for unserved question"))

    audio = UploadFile(filename="clip.webm", file=io.BytesIO(b"webm-bytes"), headers={"content-type": "audio/webm"})
    with pytest.raises(HTTPException) as exc:
        round3.submit_hr_answer(
            attempt_id="att-1",
            question_id="q3_2",
            duration_sec=10.0,
            client_answer_id="cid-1",
            audio=audio,
            user={"id": "cand-1"},
        )
    assert exc.value.status_code == 422


def test_r3_05_compute_running_score_ignores_unserved_question_answers():
    answers_map = {
        "q1_served": {
            "question_id": "q1_served",
            "question_category": "intro",
            "scores": {"overall": 60.0},
        },
        "q_injected": {
            "question_id": "q_injected",
            "question_category": "goals",
            "scores": {"overall": 100.0},
        },
    }
    served_questions = [
        {"id": "q1_served", "category": "intro", "prompt": "Intro"},
    ]
    avg, rec = round3._compute_running_score(answers_map, served_questions=served_questions)
    assert avg == 60.0
    assert rec == "Hold"


def test_r3_05_worker_prefers_indexed_pending_rpc_without_5000_row_scan():
    calls = []

    class _RpcOnlyDB:
        def rpc(self, fn_name: str, params: dict):
            calls.append((fn_name, params))

            class _R:
                def execute(self):
                    return SimpleNamespace(
                        data=[{"application_id": "app-queued", "question_id": "q2"}]
                    )

            return _R()

        def table(self, name: str):
            raise AssertionError("Should not scan full application_rounds table when indexed RPC succeeds")

    refs = round3_worker.collect_candidate_refs(_RpcOnlyDB(), limit=5)
    assert refs == [("app-queued", "q2")]
    assert calls and calls[0][0] == "round3_list_pending_refs"


def test_r3_05_sql_017_exists_with_index_and_skip_locked():
    sql_path = REPO_ROOT / "backend" / "sql" / "017_round3_pending_queue_rpc.sql"
    assert sql_path.exists(), "New migration 017_round3_pending_queue_rpc.sql must exist"
    sql_text = sql_path.read_text(encoding="utf-8")
    assert "CREATE INDEX IF NOT EXISTS" in sql_text.upper()
    assert "FOR UPDATE" in sql_text.upper()
    assert "SKIP LOCKED" in sql_text.upper()
    assert "round3_list_pending_refs" in sql_text
