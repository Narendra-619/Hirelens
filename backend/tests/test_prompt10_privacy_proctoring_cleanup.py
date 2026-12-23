"""Prompt 10 tests: R3-10..R3-15, CROSS-13, CROSS-14."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from backend.prompts import SpokenHREvaluationOutput, SpokenHRScores
from backend.routers import round3
from backend.services import storage, stt
from backend.utils.llm_client import LLMResult


# ---------------------------------------------------------------------------
# R3-10: Candidates see status and summary only
# ---------------------------------------------------------------------------


def _make_report_supabase():
    class _Q:
        def __init__(self, table_name):
            self.table_name = table_name

        def select(self, *a, **k):
            return self

        def eq(self, *a, **k):
            return self

        def limit(self, *a, **k):
            return self

        def order(self, *a, **k):
            return self

        def execute(self):
            if self.table_name == "application_rounds":
                return SimpleNamespace(
                    data=[
                        {
                            "score": 82.0,
                            "completed_at": "2026-12-01T10:00:00+00:00",
                            "round_status": "Passed",
                            "details": {
                                "final_decision": "Passed",
                                "finalized_by": "recruiter@company.com",
                                "finalized_at": "2026-12-02T10:00:00+00:00",
                                "ai_summary": "Strong interview performance.",
                                "answers": {
                                    "q1": {
                                        "question_id": "q1",
                                        "question_category": "intro",
                                        "evaluation_status": "completed",
                                        "scores": {"overall": 82.0},
                                        "transcript": "Secret verbatim transcript.",
                                        "ai_reasoning": "Internal AI reasoning.",
                                        "evidence_quotes": ["secret quote"],
                                    }
                                },
                                "proctoring": {"risk_score": 35, "severity": "LOW"},
                            },
                        }
                    ]
                )
            if self.table_name == "hr_attempts":
                return SimpleNamespace(data=[{"id": "att-1"}])
            return SimpleNamespace(data=[])

    class _SB:
        class _Storage:
            def from_(self, _name):
                return self

            def list(self, *_a, **_k):
                return []

        storage = _Storage()

        def table(self, name):
            return _Q(name)

    return _SB()


def test_r3_10_candidate_report_is_status_and_summary_only(monkeypatch):
    sb = _make_report_supabase()
    monkeypatch.setattr(round3, "get_supabase", lambda: sb)
    monkeypatch.setattr(
        round3,
        "_require_application_access",
        lambda *_a, **_k: {"id": "app-1", "job_roles": {"title": "Backend Engineer"}},
    )
    monkeypatch.setattr(
        round3,
        "_load_proctor_events",
        lambda *_a, **_k: [{"event_type": "TAB_SWITCH", "kind": "direct"}],
    )
    monkeypatch.setattr(round3, "create_signed_audio_urls", lambda *_a, **_k: {})

    cand_report = round3.get_hr_application_report(
        "app-1", {"id": "cand-1", "role": "candidate"}
    )
    assert cand_report["round_status"] == "Passed"
    assert cand_report["overall_score"] == 82.0
    assert cand_report["ai_summary"] == "Strong interview performance."
    assert "answers" not in cand_report
    assert "proctoring" not in cand_report
    assert "proctoring_risk_score" not in cand_report
    assert "proctoring_severity" not in cand_report
    assert "proctoring_evidence_incomplete" not in cand_report
    assert "proctoring_evidence_gap" not in cand_report
    assert "finalized_by" not in cand_report
    assert "finalized_at" not in cand_report
    assert "proctoring" not in cand_report["review_summary"]

    rec_report = round3.get_hr_application_report(
        "app-1", {"id": "rec-1", "role": "recruiter"}
    )
    assert rec_report["finalized_by"] == "recruiter@company.com"
    assert "proctoring" in rec_report
    assert "answers" in rec_report
    assert "proctoring" in rec_report["review_summary"]


# ---------------------------------------------------------------------------
# R3-11: Server-side consent gate, local/paginated purge, 90-day dry-run purge
# ---------------------------------------------------------------------------


def _make_submit_supabase(details):
    class _Q:
        def __init__(self, name):
            self.name = name

        def select(self, *a, **k):
            return self

        def eq(self, *a, **k):
            return self

        def limit(self, *a, **k):
            return self

        def update(self, *a, **k):
            return self

        def upsert(self, *a, **k):
            return self

        def insert(self, *a, **k):
            return self

        def execute(self):
            if self.name == "application_rounds":
                return SimpleNamespace(
                    data=[{"round_status": "In Progress", "details": dict(details)}]
                )
            return SimpleNamespace(data=[])

    class _SB:
        def table(self, name):
            return _Q(name)

        def rpc(self, *a, **k):
            return self

        def execute(self):
            return SimpleNamespace(data=None)

    return _SB()


def test_r3_11_submit_rejects_missing_or_invalid_consent_at(monkeypatch):
    sb = _make_submit_supabase(
        {
            "answers": {},
            "served_questions": [{"id": "q0", "category": "practice", "is_practice": True}],
        }
    )
    monkeypatch.setattr(round3, "get_supabase", lambda: sb)
    monkeypatch.setattr(
        round3,
        "_require_attempt_access",
        lambda *_a, **_k: {
            "id": "att-1",
            "application_id": "app-1",
            "status": "in_progress",
        },
    )
    monkeypatch.setattr(round3, "_load_proctor_events", lambda *_a, **_k: [])

    for bad_consent in (None, "", "not-a-timestamp"):
        payload = round3.AttemptSubmitPayload(consent_at=bad_consent)
        with pytest.raises(HTTPException) as exc:
            asyncio.run(
                round3.submit_hr_attempt(
                    "att-1", payload, {"id": "cand-1", "role": "candidate"}
                )
            )
        assert exc.value.status_code == 400
        assert "consent" in str(exc.value.detail).lower()


def test_r3_11_delete_media_file_removes_local_and_blocks_traversal(tmp_path, monkeypatch):
    audio_root = tmp_path / "audio"
    target = audio_root / "app-1" / "q1.webm"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"audio-bytes")

    outside = tmp_path / "secret.txt"
    outside.write_text("keep", encoding="utf-8")

    monkeypatch.chdir(tmp_path)
    # Place under backend/storage/audio relative to tmp_path
    real_root = tmp_path / "backend" / "storage" / "audio"
    real_target = real_root / "app-1" / "q1.webm"
    real_target.parent.mkdir(parents=True, exist_ok=True)
    real_target.write_bytes(b"audio-bytes")

    assert storage.delete_media_file("local:app-1/q1.webm") is True
    assert not real_target.exists()

    assert storage.delete_media_file("local:../../secret.txt") is False
    assert outside.exists()


def test_r3_11_purge_candidate_biometric_snapshots_paginates_and_cleans_local(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    local_dir = tmp_path / "backend" / "storage" / "audio" / "att-99"
    local_dir.mkdir(parents=True, exist_ok=True)
    local_file = local_dir / "q1.webm"
    local_file.write_bytes(b"bytes")

    removed: list[tuple[str, list[str]]] = []

    class _Bucket:
        def __init__(self, name):
            self.name = name

        def list(self, prefix, options=None):
            if self.name != "hr-snapshots" or prefix != "att-99/snapshots":
                return []
            offset = (options or {}).get("offset", 0)
            if offset == 0:
                return [{"name": f"img_{i}.jpg"} for i in range(100)]
            if offset == 100:
                return [{"name": f"img_{i}.jpg"} for i in range(100, 125)]
            return []

        def remove(self, paths):
            removed.append((self.name, list(paths)))

    class _Storage:
        def from_(self, name):
            return _Bucket(name)

    class _SB:
        storage = _Storage()

    monkeypatch.setattr(storage, "get_supabase", lambda: _SB())
    monkeypatch.setattr(
        storage,
        "get_settings",
        lambda: SimpleNamespace(
            hr_snapshots_bucket="hr-snapshots",
            hr_audio_bucket="hr-audio",
            resume_bucket="resumes",
        ),
    )

    count = storage.purge_candidate_biometric_snapshots("app-99", attempt_ids=["att-99"])
    assert count == 126  # 125 remote snapshots + 1 local disk file
    assert not local_file.exists()
    assert sum(len(p) for _, p in removed) == 125


def test_r3_11_retention_purge_script_dry_run_deletes_nothing(tmp_path, monkeypatch):
    from backend.scripts import purge_expired_media

    old_ts = (datetime.now(timezone.utc) - timedelta(days=120)).isoformat()
    recent_ts = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()

    class _Q:
        def __init__(self, data):
            self._data = data

        def select(self, *a, **k):
            return self

        def lt(self, *a, **k):
            return self

        def range(self, *a, **k):
            return self

        def execute(self):
            return SimpleNamespace(data=self._data)

    class _SB:
        def table(self, name):
            if name == "hr_attempts":
                return _Q(
                    [
                        {"id": "att-old", "application_id": "app-old", "completed_at": old_ts},
                    ]
                )
            if name == "application_rounds":
                return _Q(
                    [
                        {
                            "application_id": "app-old",
                            "completed_at": old_ts,
                            "details": {
                                "answers": {"q1": {"audio_storage_path": "local:app-old/q1.webm"}}
                            },
                        },
                        {
                            "application_id": "app-new",
                            "completed_at": recent_ts,
                            "details": {
                                "answers": {"q1": {"audio_storage_path": "local:app-new/q1.webm"}}
                            },
                        },
                    ]
                )
            return _Q([])

    purged_calls = []
    deleted_calls = []
    monkeypatch.setattr(purge_expired_media, "get_supabase", lambda: _SB())
    monkeypatch.setattr(
        purge_expired_media,
        "purge_candidate_biometric_snapshots",
        lambda app_id, attempt_ids=None: purged_calls.append((app_id, attempt_ids)) or 1,
    )
    monkeypatch.setattr(
        purge_expired_media,
        "delete_media_file",
        lambda path: deleted_calls.append(path) or True,
    )

    summary = purge_expired_media.run_purge(days=90, apply=False)
    assert summary["dry_run"] is True
    assert summary["expired_applications"] == 1
    assert "app-old" in summary["application_ids"]
    assert "app-new" not in summary["application_ids"]
    assert "local:app-old/q1.webm" in summary["audio_paths"]
    assert purged_calls == []
    assert deleted_calls == []


# ---------------------------------------------------------------------------
# R3-12: Speech-span WPM, configurable fillers/language, no hardcoded 85.0
# ---------------------------------------------------------------------------


def test_r3_12_stt_uses_spoken_span_wpm_and_omits_filler_words_by_default(monkeypatch):
    captured = {}

    def _fake_post(audio_bytes, params, headers, timeout):
        captured["params"] = dict(params)
        return SimpleNamespace(
            status_code=200,
            text="",
            json=lambda: {
                "metadata": {"duration": 60.0, "request_id": "req-1"},
                "results": {
                    "channels": [
                        {
                            "detected_language": "en",
                            "alternatives": [
                                {
                                    "transcript": "one two three four five six seven eight nine ten",
                                    "confidence": 0.91,
                                    "words": [
                                        {"word": f"w{i}", "confidence": 0.9, "start": 20.0 + i * 0.5, "end": 20.4 + i * 0.5}
                                        for i in range(10)
                                    ],
                                }
                            ],
                        }
                    ]
                },
            },
        )

    monkeypatch.setattr(stt, "_post_to_deepgram", _fake_post)
    monkeypatch.setattr(
        stt,
        "get_settings",
        lambda: SimpleNamespace(
            deepgram_api_key="test-key",
            stt_model="nova-3",
            stt_language="en",
            stt_detect_language=True,
            stt_filler_words=False,
            stt_timeout_seconds=10.0,
            stt_max_attempts=1,
            stt_low_word_confidence=0.55,
        ),
    )

    res = stt.transcribe_audio(b"x" * 1000)
    # Spoken span is ~4.9s (20.0 -> 24.9), NOT 60.0s total duration with silence!
    assert res.wpm > 100.0
    assert captured["params"].get("filler_words") != "true"
    assert captured["params"].get("detect_language") == "true"
    assert "language" not in captured["params"]


def test_r3_12_no_hardcoded_85_confidence_score():
    parsed = {
        "transcript": "I led the database migration with careful planning and automated rollback checks across all environments.",
        "audible": True,
        "evidence_quotes": ["led the database migration"],
        "scores": {"relevance": 80, "clarity": 80, "behavioral": 80},
        "injection_attempt": False,
    }
    res_no_stt = round3._process_hr_evaluation_output(parsed, duration_sec=20.0)
    assert res_no_stt["delivery_metrics"]["confidence_score"] is None

    res_with_stt = round3._process_hr_evaluation_output(
        parsed, duration_sec=20.0, stt_confidence=0.734, stt_wpm=132.5
    )
    assert res_with_stt["delivery_metrics"]["confidence_score"] == 73.4
    assert res_with_stt["delivery_metrics"]["wpm"] == 132.5


# ---------------------------------------------------------------------------
# R3-13: No cross-event snapshot_path_map fallback by event type
# ---------------------------------------------------------------------------


def test_r3_13_report_does_not_attach_other_events_snapshot_by_type(monkeypatch):
    class _Q:
        def __init__(self, name):
            self.name = name

        def select(self, *a, **k):
            return self

        def eq(self, *a, **k):
            return self

        def limit(self, *a, **k):
            return self

        def order(self, *a, **k):
            return self

        def execute(self):
            if self.name == "application_rounds":
                return SimpleNamespace(
                    data=[
                        {
                            "score": 70.0,
                            "completed_at": "2026-12-01T10:00:00+00:00",
                            "round_status": "Under Review",
                            "details": {"answers": {}},
                        }
                    ]
                )
            if self.name == "hr_attempts":
                return SimpleNamespace(data=[{"id": "att-1"}])
            return SimpleNamespace(data=[])

    class _SB:
        class _Storage:
            def from_(self, _name):
                return self

            def list(self, *_a, **_k):
                return [{"name": "PHONE_DETECTED_1.jpg"}]

        storage = _Storage()

        def table(self, name):
            return _Q(name)

    monkeypatch.setattr(round3, "get_supabase", lambda: _SB())
    monkeypatch.setattr(
        round3,
        "_require_application_access",
        lambda *_a, **_k: {"id": "app-1", "job_roles": {"title": "Eng"}},
    )
    monkeypatch.setattr(
        round3,
        "_load_proctor_events",
        lambda *_a, **_k: [
            {
                "id": "ev-1",
                "event_type": "PHONE_DETECTED",
                "snapshot_storage_path": "att-1/snapshots/PHONE_DETECTED_1.jpg",
            },
            {
                "id": "ev-2",
                "event_type": "PHONE_DETECTED",
                "snapshot_storage_path": None,
            },
        ],
    )
    monkeypatch.setattr(
        round3,
        "create_signed_snapshot_urls",
        lambda paths, expires_in=3600: {p: f"https://signed/{p}" for p in paths},
    )

    report = round3.get_hr_application_report(
        "app-1", {"id": "rec-1", "role": "recruiter"}
    )
    events = report["proctoring"]["events"]
    assert events[0]["snapshot_url"] == "https://signed/att-1/snapshots/PHONE_DETECTED_1.jpg"
    assert not events[1].get("snapshot_url")


# ---------------------------------------------------------------------------
# R3-14: /start raises 503 if application_rounds initialization fails
# ---------------------------------------------------------------------------


def test_r3_14_start_raises_503_when_application_rounds_write_fails(monkeypatch):
    class _Q:
        def __init__(self, name):
            self.name = name
            self.op = "select"

        def select(self, *a, **k):
            self.op = "select"
            return self

        def eq(self, *a, **k):
            return self

        def limit(self, *a, **k):
            return self

        def update(self, *a, **k):
            self.op = "update"
            return self

        def insert(self, *a, **k):
            self.op = "insert"
            return self

        def execute(self):
            if self.name == "application_rounds" and self.op in {"insert", "update"}:
                raise RuntimeError("DB write timeout")
            return SimpleNamespace(data=[])

    class _SB:
        def table(self, name):
            return _Q(name)

    monkeypatch.setattr(round3, "get_supabase", lambda: _SB())
    monkeypatch.setattr(
        round3,
        "_require_application_access",
        lambda *_a, **_k: {
            "id": "app-1",
            "candidate_id": "cand-1",
            "decision_status": "Shortlisted",
            "current_stage": "Interview",
        },
    )
    monkeypatch.setattr(round3, "_find_latest_hr_attempt", lambda *_a, **_k: None)
    monkeypatch.setattr(
        round3,
        "_ensure_round3_question_set",
        lambda _sb, _app_id, d=None: ([{"id": "q0", "category": "practice"}], dict(d or {})),
    )

    with pytest.raises(HTTPException) as exc:
        round3.start_or_get_hr_attempt("app-1", {"id": "cand-1", "role": "candidate"})
    assert exc.value.status_code == 503


# ---------------------------------------------------------------------------
# R3-15: rubric_criteria wired into evaluator prompt without leaking to candidate
# ---------------------------------------------------------------------------


def test_r3_15_rubric_criteria_included_in_eval_prompt():
    captured_prompt = {}
    transcript = "I implemented blue green deployments to reduce downtime during major database upgrades."
    out = SpokenHREvaluationOutput(
        transcript=transcript,
        audible=True,
        evidence_quotes=["implemented blue green deployments"],
        reasoning="Good answer.",
        scores=SpokenHRScores(relevance=80, clarity=80, behavioral=80, overall=80),
        injection_attempt=False,
        strengths=[],
        improvements=[],
    )
    fake_res = LLMResult(
        parsed=out,
        model_used="gemini-2.5-flash",
        prompt_version="v1",
        raw_text="{}",
        latency_ms=10.0,
        attempt_count=1,
    )

    def _fake_call_llm(prompt, **kwargs):
        captured_prompt["prompt"] = prompt
        return fake_res

    with patch("backend.utils.llm_client.call_llm", side_effect=_fake_call_llm):
        round3.evaluate_hr_answer_transcript(
            transcript,
            "Tell me about a deployment improvement.",
            "situational",
            duration_sec=20.0,
            api_key="fake-key",
            rubric_criteria="Must mention rollback strategy and zero-downtime metrics.",
        )

    assert "Must mention rollback strategy and zero-downtime metrics." in captured_prompt["prompt"]


def test_round3_proctoring_route_registered_once():
    paths = [
        r.path
        for r in round3.router.routes
        if getattr(r, "path", None) == "/round3/attempts/{attempt_id}/proctoring"
    ]
    assert len(paths) == 1


def test_purge_expired_media_reports_errors_and_exits_nonzero(monkeypatch):
    from backend.scripts import purge_expired_media

    class _FailSB:
        def table(self, _name):
            raise RuntimeError("supabase offline")

    monkeypatch.setattr(purge_expired_media, "get_supabase", lambda: _FailSB())
    summary = purge_expired_media.run_purge(days=90, apply=False)
    assert summary["dry_run"] is True
    assert len(summary["errors"]) == 2
    assert purge_expired_media.main(["--days", "90"]) == 1


def test_sql_018_fixes_round3_pending_queue_rpc_column():
    sql_path = Path("backend/sql/018_fix_round3_pending_queue_rpc.sql")
    code_lines = [
        line
        for line in sql_path.read_text(encoding="utf-8").splitlines()
        if not line.strip().startswith("--")
    ]
    code_text = "\n".join(code_lines)
    assert "CREATE OR REPLACE FUNCTION public.round3_list_pending_refs" in code_text
    assert "ar.updated_at" not in code_text
    assert "COALESCE(ar.started_at, ar.created_at)" in code_text


def test_r3_11_start_validates_and_persists_optional_consent_at(monkeypatch):
    saved_updates = []

    class _Q:
        def __init__(self, name):
            self.name = name
            self.op = "select"
            self.payload = None

        def select(self, *a, **k):
            self.op = "select"
            return self

        def eq(self, *a, **k):
            return self

        def limit(self, *a, **k):
            return self

        def update(self, payload):
            self.op = "update"
            self.payload = payload
            return self

        def insert(self, payload):
            self.op = "insert"
            self.payload = payload
            return self

        def execute(self):
            if self.op in {"insert", "update"}:
                saved_updates.append((self.name, self.op, self.payload))
            if self.name == "application_rounds" and self.op == "select":
                return SimpleNamespace(
                    data=[{"round_status": "Pending", "details": {"served_questions": []}}]
                )
            return SimpleNamespace(data=[])

    class _SB:
        def table(self, name):
            return _Q(name)

    monkeypatch.setattr(round3, "get_supabase", lambda: _SB())
    monkeypatch.setattr(
        round3,
        "_require_application_access",
        lambda *_a, **_k: {
            "id": "app-1",
            "candidate_id": "cand-1",
            "decision_status": "Shortlisted",
            "current_stage": "Interview",
        },
    )
    monkeypatch.setattr(round3, "_find_latest_hr_attempt", lambda *_a, **_k: None)
    monkeypatch.setattr(
        round3,
        "_find_active_hr_attempt",
        lambda *_a, **_k: {"id": "att-1", "application_id": "app-1", "status": "in_progress"},
    )
    monkeypatch.setattr(
        round3,
        "_ensure_round3_question_set",
        lambda _sb, _app_id, d=None: ([{"id": "q0", "category": "practice"}], dict(d or {})),
    )

    with pytest.raises(HTTPException) as exc:
        round3.start_or_get_hr_attempt(
            "app-1",
            {"id": "cand-1", "role": "candidate"},
            round3.StartAttemptPayload(consent_at="not-a-timestamp"),
        )
    assert exc.value.status_code == 400

    res = round3.start_or_get_hr_attempt(
        "app-1",
        {"id": "cand-1", "role": "candidate"},
        round3.StartAttemptPayload(consent_at="2026-12-23T06:00:00Z"),
    )
    assert res["consent_at"] == "2026-12-23T06:00:00+00:00"
    assert any(
        t == "application_rounds" and (p.get("details") or {}).get("consent_at") == "2026-12-23T06:00:00+00:00"
        for t, _op, p in saved_updates
    )


def test_r3_12_evaluate_answer_with_ai_forwards_stt_confidence_and_wpm(monkeypatch):
    captured = {}

    monkeypatch.setattr(
        round3,
        "transcribe_spoken_audio",
        lambda *_a, **_k: {
            "status": "ok",
            "provider": "deepgram",
            "model": "nova-3",
            "transcript": "I built a resilient distributed queue with automated retry policies and dead letter handling.",
            "audible": True,
            "confidence": 0.876,
            "duration_sec": 22.0,
            "word_count": 13,
            "wpm": 141.2,
            "unclear_ratio": 0.0,
            "audio_quality": "good",
            "language": "en",
        },
    )

    def _fake_eval(*args, **kwargs):
        captured["kwargs"] = dict(kwargs)
        return {
            "evaluation_status": "completed",
            "scores": {"overall": 82.0},
            "delivery_metrics": {"confidence_score": 87.6, "wpm": 141.2},
            "transcript": args[0],
        }

    monkeypatch.setattr(round3, "evaluate_hr_answer_transcript", _fake_eval)
    round3._evaluate_answer_with_ai(
        b"x" * 2000,
        "audio/webm",
        "Tell me about a system you built.",
        "behavioral",
        22.0,
        rubric_criteria="Mention retry safety.",
    )
    assert captured["kwargs"]["stt_confidence"] == 0.876
    assert captured["kwargs"]["stt_wpm"] == 141.2
    assert captured["kwargs"]["rubric_criteria"] == "Mention retry safety."


def test_r3_13_attempt_proctoring_report_has_no_cross_event_snapshot_fallback(monkeypatch):
    class _Storage:
        def from_(self, _name):
            return self

        def list(self, *_a, **_k):
            return [{"name": "PHONE_DETECTED_1.jpg"}]

    class _Q:
        def __init__(self, name):
            self.name = name

        def select(self, *a, **k):
            return self

        def eq(self, *a, **k):
            return self

        def order(self, *a, **k):
            return self

        def limit(self, *a, **k):
            return self

        def execute(self):
            if self.name == "proctor_events":
                return SimpleNamespace(
                    data=[
                        {
                            "id": "ev-1",
                            "event_type": "PHONE_DETECTED",
                            "snapshot_storage_path": "att-1/snapshots/PHONE_DETECTED_1.jpg",
                        },
                        {
                            "id": "ev-2",
                            "event_type": "PHONE_DETECTED",
                            "snapshot_storage_path": None,
                        },
                    ]
                )
            return SimpleNamespace(data=[])

    class _SB:
        storage = _Storage()

        def table(self, name):
            return _Q(name)

    monkeypatch.setattr(round3, "get_supabase", lambda: _SB())
    monkeypatch.setattr(
        round3,
        "_require_attempt_access",
        lambda *_a, **_k: {
            "id": "att-1",
            "application_id": "app-1",
            "status": "completed",
            "started_at": "2026-12-23T06:00:00+00:00",
        },
    )
    monkeypatch.setattr(
        round3,
        "_load_proctor_events",
        lambda *_a, **_k: [
            {
                "id": "ev-1",
                "event_type": "PHONE_DETECTED",
                "snapshot_storage_path": "att-1/snapshots/PHONE_DETECTED_1.jpg",
            },
            {
                "id": "ev-2",
                "event_type": "PHONE_DETECTED",
                "snapshot_storage_path": None,
            },
        ],
    )
    monkeypatch.setattr(
        round3,
        "create_signed_snapshot_urls",
        lambda paths, expires_in=3600: {p: f"https://signed/{p}" for p in paths},
    )

    report = round3._get_attempt_proctoring_report_sync(
        "att-1", {"id": "rec-1", "role": "recruiter"}
    )
    assert report["events"][0]["snapshot_url"] == "https://signed/att-1/snapshots/PHONE_DETECTED_1.jpg"
    assert not report["events"][1].get("snapshot_url")
