"""Security regressions for Round 3 access control, questions and storage signing.

Covers Prompt 1 findings:
* CROSS-01: /answers and /submit must require ownership, Interview/Offer stage,
  non-Rejected/Withdrawn status, and a started Round 3 attempt.
* CROSS-03: GET /round3/questions must verify application ownership/stage.
* R3-01: snapshot_path is validated under the caller's attempt prefix, and
  snapshot/audio signers never fall back to the resumes bucket.
"""

import asyncio
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.routers import round3
from backend.schemas.round3 import ProctorEventBatchRequest, ProctorEventItem
from backend.services import storage as storage_service

CANDIDATE = {"id": "cand-1", "role": "candidate"}


class _FakeQuery:
    def __init__(self, client, table):
        self.client = client
        self.table = table
        self.operation = "select"
        self.filters = {}
        self.payload = None

    def select(self, *args, **kwargs):
        self.operation = "select"
        return self

    def eq(self, column, value):
        self.filters.setdefault(column, []).append(value)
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

    def _matches(self, row):
        return all(
            row.get(column) == value
            for column, values in self.filters.items()
            for value in values
        )

    def execute(self):
        if self.operation == "select":
            if self.table == "applications":
                rows = [
                    dict(row)
                    for row in self.client.applications.values()
                    if self._matches(row)
                ]
            elif self.table == "application_rounds":
                rows = [dict(row) for row in self.client.rounds if self._matches(row)]
            elif self.table == "hr_attempts":
                rows = [
                    dict(row)
                    for row in self.client.hr_attempts
                    if self._matches(row)
                ]
            else:
                rows = []
            return SimpleNamespace(data=rows)

        if (
            self.table == "proctor_events"
            and self.operation == "insert"
            and self.client.fail_proctor_events
        ):
            raise RuntimeError("proctor_events unavailable")
        self.client.writes.append(
            (self.operation, self.table, self.payload, dict(self.filters))
        )
        data = self.payload if isinstance(self.payload, list) else [self.payload]
        return SimpleNamespace(data=data)


class _FakeSupabase:
    def __init__(
        self,
        *,
        applications=None,
        rounds=None,
        hr_attempts=None,
        fail_proctor_events=False,
    ):
        self.applications = applications or {}
        self.rounds = rounds or []
        self.hr_attempts = hr_attempts or []
        self.fail_proctor_events = fail_proctor_events
        self.writes = []

    def table(self, table_name):
        return _FakeQuery(self, table_name)


def _app(
    app_id="app-1",
    candidate_id="cand-1",
    stage="Interview",
    decision_status="Shortlisted",
):
    return {
        "id": app_id,
        "candidate_id": candidate_id,
        "current_stage": stage,
        "decision_status": decision_status,
        "job_role_id": "role-1",
    }


def _started_round(application_id="app-1"):
    return {
        "application_id": application_id,
        "round_number": 3,
        "round_status": "In Progress",
        "started_at": "2026-12-22T10:00:00+00:00",
        "details": {
            "started_at": "2026-12-22T10:00:00+00:00",
            "answers": {},
            "served_questions": [
                {"id": "q0", "category": "practice", "prompt": "Practice"},
                {"id": "q1", "category": "intro", "prompt": "Intro"},
            ],
        },
    }


def _pending_round(application_id="app-1"):
    return {
        "application_id": application_id,
        "round_number": 3,
        "round_status": "Pending",
        "details": {"note": "Candidate advanced to Round 3 by recruiter review."},
    }


def _saved_questions(prefix="saved"):
    return [
        {"id": f"{prefix}_q0", "category": "practice", "prompt": "Practice"},
        {"id": f"{prefix}_q1", "category": "intro", "prompt": "Saved question"},
    ]


def _audio():
    return SimpleNamespace(file=BytesIO(b"x" * 1000), content_type="audio/webm")


def _prepare_answer_downstream(monkeypatch):
    uploads = []

    def must_not_upload(path, *_args, **_kwargs):
        uploads.append(path)
        raise AssertionError("answer upload must not run for an ineligible attempt")

    monkeypatch.setattr(round3, "_check_answer_rate_limit", lambda *_a, **_k: None)
    monkeypatch.setattr(
        round3,
        "_resolve_round3_question_for_answer",
        lambda *_a, **_k: ("Prompt", "intro", False),
    )
    monkeypatch.setattr(round3, "_find_stored_answer", lambda *_a, **_k: None)
    monkeypatch.setattr(round3, "upload_audio", must_not_upload)
    return uploads


# ---------------------------------------------------------------------------
# CROSS-01: /answers and /submit eligibility and started-session checks
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "stage,decision_status",
    [
        ("ATS", "Submitted"),
        ("Technical Quiz", "Shortlisted"),
        ("Interview", "Rejected"),
        ("Interview", "Withdrawn"),
    ],
)
def test_answer_ingest_rejects_ineligible_application(
    monkeypatch, stage, decision_status
):
    client = _FakeSupabase(
        applications={
            "app-1": _app(stage=stage, decision_status=decision_status),
        },
        rounds=[_started_round()],
    )
    uploads = _prepare_answer_downstream(monkeypatch)
    monkeypatch.setattr(round3, "get_supabase", lambda: client)

    with pytest.raises(HTTPException) as exc_info:
        round3.submit_hr_answer(
            "app-1",
            question_id="q1",
            duration_sec=30.0,
            audio=_audio(),
            user=CANDIDATE,
        )

    assert exc_info.value.status_code == 403
    assert uploads == []
    assert client.writes == []


def test_answer_ingest_rejects_another_candidates_application(monkeypatch):
    client = _FakeSupabase(
        applications={
            "app-1": _app(),
            "app-2": _app(app_id="app-2", candidate_id="cand-2"),
        },
        rounds=[_started_round("app-2")],
    )
    uploads = _prepare_answer_downstream(monkeypatch)
    monkeypatch.setattr(round3, "get_supabase", lambda: client)

    with pytest.raises(HTTPException) as exc_info:
        round3.submit_hr_answer(
            "app-2",
            question_id="q1",
            duration_sec=30.0,
            audio=_audio(),
            user=CANDIDATE,
        )

    assert exc_info.value.status_code == 403
    assert uploads == []
    assert client.writes == []


@pytest.mark.parametrize(
    "round_rows",
    [[_pending_round()], []],
    ids=["pending-placeholder", "missing-round-row"],
)
def test_answer_ingest_rejects_attempt_never_started(monkeypatch, round_rows):
    client = _FakeSupabase(
        applications={"app-1": _app()},
        rounds=round_rows,
    )
    uploads = _prepare_answer_downstream(monkeypatch)
    monkeypatch.setattr(round3, "get_supabase", lambda: client)

    with pytest.raises(HTTPException) as exc_info:
        round3.submit_hr_answer(
            "app-1",
            question_id="q1",
            duration_sec=30.0,
            audio=_audio(),
            user=CANDIDATE,
        )

    assert exc_info.value.status_code == 403
    assert uploads == []
    assert client.writes == []


def test_answer_ingest_rejects_round2_tech_attempt_as_round3(monkeypatch):
    client = _FakeSupabase(
        applications={"app-1": _app()},
        rounds=[
            {
                "application_id": "app-1",
                "round_number": 2,
                "round_status": "Passed",
                "completed_at": "2026-12-21T10:00:00+00:00",
                "details": {},
            }
        ],
    )
    uploads = _prepare_answer_downstream(monkeypatch)
    monkeypatch.setattr(round3, "get_supabase", lambda: client)

    with pytest.raises(HTTPException) as exc_info:
        round3.submit_hr_answer(
            "tech_app-1",
            question_id="q1",
            duration_sec=30.0,
            audio=_audio(),
            user=CANDIDATE,
        )

    assert exc_info.value.status_code == 403
    assert uploads == []
    assert client.writes == []


@pytest.mark.parametrize("leave_early", [True, False])
@pytest.mark.parametrize(
    "stage,decision_status,round_rows",
    [
        ("Interview", "Shortlisted", [_pending_round()]),
        ("Interview", "Shortlisted", []),
        ("ATS", "Submitted", [_started_round()]),
        ("Technical Quiz", "Shortlisted", [_started_round()]),
        ("Interview", "Rejected", [_started_round()]),
        ("Interview", "Withdrawn", [_started_round()]),
    ],
)
def test_submit_rejects_ineligible_or_unstarted_application(
    monkeypatch, leave_early, stage, decision_status, round_rows
):
    client = _FakeSupabase(
        applications={
            "app-1": _app(stage=stage, decision_status=decision_status),
        },
        rounds=round_rows,
    )
    monkeypatch.setattr(round3, "get_supabase", lambda: client)

    def must_not_load(*_args, **_kwargs):
        raise AssertionError("submit must not proceed past access checks")

    monkeypatch.setattr(round3, "_load_proctor_events", must_not_load)
    payload = round3.AttemptSubmitPayload(leave_early=leave_early)

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(
            round3.submit_hr_attempt("app-1", payload, user=CANDIDATE)
        )

    assert exc_info.value.status_code == 403
    assert client.writes == []


@pytest.mark.parametrize("started_via", ["hr_attempts", "fallback"])
def test_started_attempt_access_check_accepts_valid_round3(monkeypatch, started_via):
    if started_via == "hr_attempts":
        client = _FakeSupabase(
            applications={"app-1": _app()},
            rounds=[_started_round()],
            hr_attempts=[
                {
                    "id": "att-1",
                    "application_id": "app-1",
                    "status": "in_progress",
                }
            ],
        )
        attempt_ref = "att-1"
    else:
        client = _FakeSupabase(
            applications={"app-1": _app()},
            rounds=[_started_round()],
        )
        attempt_ref = "app-1"
    monkeypatch.setattr(round3, "get_supabase", lambda: client)

    attempt = round3._require_attempt_access(
        attempt_ref, CANDIDATE, recruiter_ok=False, require_started=True
    )

    assert attempt["application_id"] == "app-1"
    assert attempt["status"] == "in_progress"
    assert "_from_hr_attempts" not in attempt
    assert "_app_row" not in attempt


def test_started_fallback_attempt_still_ingests_answer(monkeypatch):
    client = _FakeSupabase(
        applications={"app-1": _app()},
        rounds=[_started_round()],
    )
    monkeypatch.setattr(round3, "get_supabase", lambda: client)
    monkeypatch.setattr(round3, "_check_answer_rate_limit", lambda *_a, **_k: None)
    monkeypatch.setattr(
        round3,
        "_resolve_round3_question_for_answer",
        lambda *_a, **_k: ("Prompt", "intro", False),
    )
    monkeypatch.setattr(round3, "_find_stored_answer", lambda *_a, **_k: None)
    monkeypatch.setattr(
        round3, "upload_audio", lambda *_a, **_k: "app-1/audio/q1.webm"
    )
    monkeypatch.setattr(
        round3, "_persist_answer_record_strict", lambda *_a, **_k: {}
    )
    monkeypatch.setattr(round3, "_apply_answer_side_effects", lambda *_a, **_k: None)

    result = round3.submit_hr_answer(
        "app-1",
        question_id="q1",
        duration_sec=30.0,
        audio=_audio(),
        user=CANDIDATE,
    )

    assert result["status"] == "accepted"
    assert result["evaluation"]["evaluation_status"] == "received"
    assert result["evaluation"]["recording_saved"] is True


# ---------------------------------------------------------------------------
# CROSS-03: GET /round3/questions access control
# ---------------------------------------------------------------------------


def test_questions_rejects_another_candidates_application(monkeypatch):
    client = _FakeSupabase(
        applications={
            "app-1": _app(),
            "app-2": _app(app_id="app-2", candidate_id="cand-2"),
        },
        rounds=[
            {
                "application_id": "app-2",
                "round_number": 3,
                "details": {"served_questions": _saved_questions("other")},
            }
        ],
    )
    monkeypatch.setattr(round3, "get_supabase", lambda: client)

    with pytest.raises(HTTPException) as exc_info:
        round3.get_hr_questions(application_id="app-2", user=CANDIDATE)

    assert exc_info.value.status_code == 403


@pytest.mark.parametrize(
    "stage,decision_status",
    [
        ("ATS", "Submitted"),
        ("Technical Quiz", "Shortlisted"),
        ("Interview", "Rejected"),
        ("Interview", "Withdrawn"),
    ],
)
def test_questions_rejects_candidate_before_round3(
    monkeypatch, stage, decision_status
):
    client = _FakeSupabase(
        applications={
            "app-1": _app(stage=stage, decision_status=decision_status),
        },
        rounds=[
            {
                "application_id": "app-1",
                "round_number": 3,
                "details": {"served_questions": _saved_questions("own")},
            }
        ],
    )
    monkeypatch.setattr(round3, "get_supabase", lambda: client)

    with pytest.raises(HTTPException) as exc_info:
        round3.get_hr_questions(application_id="app-1", user=CANDIDATE)

    assert exc_info.value.status_code == 403


def test_questions_allows_own_interview_and_recruiter_access(monkeypatch):
    saved = _saved_questions("saved")
    client = _FakeSupabase(
        applications={
            "app-1": _app(),
            "app-2": _app(
                app_id="app-2",
                candidate_id="cand-2",
                stage="ATS",
                decision_status="Rejected",
            ),
        },
        rounds=[
            {
                "application_id": "app-1",
                "round_number": 3,
                "details": {"served_questions": saved},
            },
            {
                "application_id": "app-2",
                "round_number": 3,
                "details": {"served_questions": _saved_questions("other")},
            },
        ],
    )
    monkeypatch.setattr(round3, "get_supabase", lambda: client)

    own = round3.get_hr_questions(application_id="app-1", user=CANDIDATE)
    recruiter_view = round3.get_hr_questions(
        application_id="app-2",
        user={"id": "rec-1", "role": "recruiter"},
    )

    assert own == saved
    assert recruiter_view == _saved_questions("other")


# ---------------------------------------------------------------------------
# R3-01: snapshot path validation and bucket signer isolation
# ---------------------------------------------------------------------------


def _run_event_ingest(monkeypatch, client, attempt, event):
    monkeypatch.setattr(round3, "_check_rate_limit", lambda *_a, **_k: None)
    monkeypatch.setattr(
        round3, "_require_attempt_access", lambda *_a, **_k: dict(attempt)
    )
    monkeypatch.setattr(round3, "get_supabase", lambda: client)
    batch = ProctorEventBatchRequest(events=[event])
    return round3.ingest_proctoring_events(
        str(attempt["id"]), batch, {"id": "cand-1", "role": "candidate"}
    )


def test_event_ingest_accepts_own_snapshot_path(monkeypatch):
    client = _FakeSupabase()
    attempt = {"id": "att-1", "application_id": "app-1", "status": "in_progress"}
    path = "att-1/snapshots/FACE_MISSING_1.jpg"

    result = _run_event_ingest(
        monkeypatch,
        client,
        attempt,
        ProctorEventItem(
            event_type="FACE_MISSING",
            kind="violation",
            snapshot_path=path,
        ),
    )

    assert result["status"] == "ok"
    inserted = [w for w in client.writes if w[0] == "insert" and w[1] == "proctor_events"]
    assert len(inserted) == 1
    assert inserted[0][2][0]["snapshot_storage_path"] == path
    assert inserted[0][2][0]["attempt_id"] == "att-1"


@pytest.mark.parametrize(
    "path",
    [
        "att-2/snapshots/FACE_MISSING_1.jpg",
        "att-1/snapshots/../att-2/snapshots/FACE_MISSING_1.jpg",
        "att-1/snapshots/../../resumes/cand-1/app-1/resume.pdf",
        "att-1/snapshots/%2e%2e/%2e%2e/resumes/cand-1/app-1/resume.pdf",
        "cand-1/app-1/resume.pdf",
        "att-1/snapshots/",
        "att-1/snapshots//frame.jpg",
        "att-1\\snapshots\\frame.jpg",
        "/att-1/snapshots/frame.jpg",
    ],
)
def test_event_ingest_rejects_foreign_or_traversal_snapshot_path(monkeypatch, path):
    client = _FakeSupabase()
    attempt = {"id": "att-1", "application_id": "app-1", "status": "in_progress"}

    with pytest.raises(HTTPException) as exc_info:
        _run_event_ingest(
            monkeypatch,
            client,
            attempt,
            ProctorEventItem(
                event_type="FACE_MISSING",
                kind="violation",
                snapshot_path=path,
            ),
        )

    assert exc_info.value.status_code == 400
    assert client.writes == []


def test_event_ingest_accepts_round2_tech_attempt_snapshot_and_round_fallback(
    monkeypatch,
):
    client = _FakeSupabase(fail_proctor_events=True)
    attempt = {
        "id": "tech_app-1",
        "application_id": "app-1",
        "status": "in_progress",
    }
    stored_rounds = []

    def fake_store(app_id, rows, round_number=3):
        stored_rounds.append((app_id, round_number, rows))
        return True

    monkeypatch.setattr(round3, "_store_proctor_events_in_round", fake_store)

    result = _run_event_ingest(
        monkeypatch,
        client,
        attempt,
        ProctorEventItem(
            event_type="PHONE_DETECTED",
            kind="violation",
            snapshot_path="tech_app-1/snapshots/PHONE_DETECTED_1.jpg",
        ),
    )

    assert result["status"] == "ok"
    assert len(stored_rounds) == 1
    app_id, round_number, rows = stored_rounds[0]
    assert app_id == "app-1"
    assert round_number == 2
    assert rows[0]["attempt_id"] == "tech_app-1"
    assert rows[0]["snapshot_storage_path"] == (
        "tech_app-1/snapshots/PHONE_DETECTED_1.jpg"
    )


class _FakeBucket:
    def __init__(self, storage, name):
        self.storage = storage
        self.name = name

    def create_signed_url(self, path, expires_in):
        self.storage.signed_calls.append((self.name, path))
        if self.name in self.storage.fail_signed:
            raise RuntimeError(f"{self.name} unavailable")
        if self.name in self.storage.empty_signed:
            return {}
        return {"signedURL": f"https://signed.test/{self.name}/{path}"}

    def create_signed_urls(self, paths, expires_in):
        self.storage.batch_calls.append((self.name, list(paths)))
        if self.name in self.storage.fail_signed or self.name in self.storage.fail_batch:
            raise RuntimeError(f"{self.name} unavailable")
        return [
            {
                "path": path,
                "signedURL": f"https://signed.test/{self.name}/{path}",
            }
            for path in paths
        ]

    def upload(self, path, data, options):
        self.storage.upload_calls.append((self.name, path))
        if self.name in self.storage.fail_upload:
            raise RuntimeError(f"{self.name} unavailable")
        return {"path": path}


class _FakeStorage:
    def __init__(self, fail_signed=(), fail_batch=(), fail_upload=(), empty_signed=()):
        self.fail_signed = set(fail_signed)
        self.fail_batch = set(fail_batch)
        self.fail_upload = set(fail_upload)
        self.empty_signed = set(empty_signed)
        self.calls = []
        self.signed_calls = []
        self.batch_calls = []
        self.upload_calls = []

    def from_(self, bucket):
        self.calls.append(bucket)
        return _FakeBucket(self, bucket)


def _patch_storage(monkeypatch, fake_storage):
    monkeypatch.setattr(
        storage_service,
        "get_supabase",
        lambda: SimpleNamespace(
            storage=SimpleNamespace(from_=fake_storage.from_)
        ),
    )


def test_snapshot_signer_uses_only_hr_snapshots_and_never_resumes(monkeypatch):
    fake_storage = _FakeStorage(fail_signed={"hr-snapshots"})
    _patch_storage(monkeypatch, fake_storage)

    assert storage_service.create_signed_snapshot_url(
        "att-1/snapshots/frame.jpg"
    ) == ""
    assert "resumes" not in fake_storage.calls
    assert fake_storage.calls == ["hr-snapshots"]

    fake_storage = _FakeStorage()
    _patch_storage(monkeypatch, fake_storage)
    url = storage_service.create_signed_snapshot_url("att-1/snapshots/frame.jpg")
    assert url == "https://signed.test/hr-snapshots/att-1/snapshots/frame.jpg"
    assert "resumes" not in fake_storage.calls

    # Batch signing falls back per path without touching resumes.
    fake_storage = _FakeStorage(fail_batch={"hr-snapshots"}, fail_signed={"hr-snapshots"})
    _patch_storage(monkeypatch, fake_storage)
    assert storage_service.create_signed_snapshot_urls(
        ["att-1/snapshots/frame.jpg"]
    ) == {}
    assert set(fake_storage.calls) == {"hr-snapshots"}
    assert fake_storage.batch_calls == [
        ("hr-snapshots", ["att-1/snapshots/frame.jpg"])
    ]
    assert fake_storage.signed_calls == [
        ("hr-snapshots", "att-1/snapshots/frame.jpg")
    ]


def test_audio_signer_never_falls_back_to_resumes_and_keeps_valid_paths(monkeypatch):
    # Primary hr-audio fails, hr-snapshots fallback still works.
    fake_storage = _FakeStorage(fail_signed={"hr-audio"})
    _patch_storage(monkeypatch, fake_storage)
    url = storage_service.create_signed_audio_url("att-1/audio/q1.webm")
    assert url == "https://signed.test/hr-snapshots/att-1/audio/q1.webm"
    assert "resumes" not in fake_storage.calls

    # Both interview buckets fail: the old resumes fallback must not sign it.
    fake_storage = _FakeStorage(fail_signed={"hr-audio", "hr-snapshots"})
    _patch_storage(monkeypatch, fake_storage)
    assert storage_service.create_signed_audio_url("att-1/audio/q1.webm") == ""
    assert "resumes" not in fake_storage.calls
    assert fake_storage.calls == ["hr-audio", "hr-snapshots"]

    # Local and remote audio paths keep working without any bucket call.
    fake_storage = _FakeStorage()
    _patch_storage(monkeypatch, fake_storage)
    assert (
        storage_service.create_signed_audio_url("local:att-1/audio/q1.webm")
        == "/round3/audio/att-1/audio/q1.webm"
    )
    assert (
        storage_service.create_signed_audio_url("https://cdn.test/q1.webm")
        == "https://cdn.test/q1.webm"
    )
    assert fake_storage.calls == []


def test_batch_audio_signer_keeps_local_remote_and_fallback_without_resumes(
    monkeypatch,
):
    fake_storage = _FakeStorage(fail_signed={"hr-audio"}, fail_batch={"hr-audio"})
    _patch_storage(monkeypatch, fake_storage)

    urls = storage_service.create_signed_audio_urls(
        [
            "local:att-1/audio/q0.webm",
            "https://cdn.test/q1.webm",
            "att-1/audio/q2.webm",
        ]
    )

    assert urls["local:att-1/audio/q0.webm"] == "/round3/audio/att-1/audio/q0.webm"
    assert urls["https://cdn.test/q1.webm"] == "https://cdn.test/q1.webm"
    assert urls["att-1/audio/q2.webm"] == (
        "https://signed.test/hr-snapshots/att-1/audio/q2.webm"
    )
    assert "resumes" not in fake_storage.calls


def test_upload_fallback_storage_paths_are_preserved(monkeypatch):
    fake_storage = _FakeStorage()
    _patch_storage(monkeypatch, fake_storage)
    monkeypatch.setattr(storage_service.time, "sleep", lambda _seconds: None)

    # Audio falls back from hr-audio to hr-snapshots and remains signable.
    fake_storage.fail_upload = {"hr-audio"}
    path = storage_service.upload_audio(
        "att-1/audio/q1.webm", b"audio-bytes", "audio/webm"
    )
    assert path == "audio/att-1/audio/q1.webm"
    assert fake_storage.upload_calls[-1] == ("hr-snapshots", path)

    fake_storage.fail_signed = {"hr-audio"}
    signed = storage_service.create_signed_audio_url(path)
    assert signed == (
        "https://signed.test/hr-snapshots/audio/att-1/audio/q1.webm"
    )

    # Snapshot upload fallback path remains available for service-role writes.
    fake_storage.fail_upload = {"hr-snapshots"}
    snapshot_path = storage_service.upload_snapshot(
        "att-1/snapshots/frame.jpg", b"jpeg-bytes", "image/jpeg"
    )
    assert snapshot_path == "snapshots/att-1/snapshots/frame.jpg"
    assert fake_storage.upload_calls[-1] == ("resumes", snapshot_path)


def test_storage_policy_migration_restricts_interview_buckets():
    sql_path = (
        Path(__file__).resolve().parents[1]
        / "sql"
        / "010_round3_storage_policies.sql"
    )
    sql = sql_path.read_text(encoding="utf-8").lower()
    assert "storage.objects" in sql
    assert "as restrictive" in sql
    for bucket in ("resumes", "hr-audio", "hr-snapshots"):
        assert f"'{bucket}'" in sql
