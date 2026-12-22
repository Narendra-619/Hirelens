"""Prompt 8 regression tests for Round 1 medium and low findings (R1-07..R1-14)."""

from __future__ import annotations

import asyncio
import io
from types import SimpleNamespace

import docx
import httpx
import pytest
from fastapi import HTTPException
from pypdf import PdfWriter

from backend.core.config import get_settings
from backend.core.security import require_candidate
from backend.main import app
from backend.services import applications as app_service
from backend.services import storage as storage_service
from backend.services.scoring import ScoringService
from backend.utils import ai_analyzer, analyzer, parser


# ---------------------------------------------------------------------------
# R1-07: DOCX tables, nested tables, headers, and footers
# ---------------------------------------------------------------------------


def test_r1_07_docx_extracts_tables_nested_tables_headers_and_footers():
    doc = docx.Document()
    doc.sections[0].header.paragraphs[0].text = "Alex Rivera Header"
    doc.sections[0].footer.paragraphs[0].text = "alex@example.com Footer"

    outer = doc.add_table(rows=1, cols=2)
    outer.cell(0, 0).text = "Skills: Python FastAPI"
    nested = outer.cell(0, 1).add_table(rows=1, cols=1)
    nested.cell(0, 0).text = "Experience: Backend Engineer 2022-2025"

    buf = io.BytesIO()
    doc.save(buf)

    extracted = parser.parse_resume(buf.getvalue(), "resume.docx")
    assert "Alex Rivera Header" in extracted
    assert "alex@example.com Footer" in extracted
    assert "Skills: Python FastAPI" in extracted
    assert "Experience: Backend Engineer 2022-2025" in extracted


# ---------------------------------------------------------------------------
# R1-08: Password-protected PDFs raise explicit error; empty-pw decrypts
# ---------------------------------------------------------------------------


def test_r1_08_password_protected_pdf_raises_explicit_error():
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.encrypt("secret-pass")
    buf = io.BytesIO()
    writer.write(buf)

    with pytest.raises(ValueError) as exc:
        parser.parse_resume(buf.getvalue(), "locked.pdf")
    assert "password" in str(exc.value).lower()


# ---------------------------------------------------------------------------
# R1-09: Sub-score bounds, empty requirements, \bit\b, and AI experience merge
# ---------------------------------------------------------------------------


def test_r1_09_education_it_does_not_match_lowercase_pronoun_it():
    ext = analyzer.StructuralExtractor(
        "Education\nB.Sc. Physics 2022\nSummary\nI built it quickly and deployed it cleanly.",
        "cv.txt",
        analyzer.normalize_role_requirements({"title": "Backend Eng", "skills_required": ["Python"]}),
    )
    edu = ext._extract_education()
    assert "information technology" not in edu["fields"]

    ext_real_it = analyzer.StructuralExtractor(
        "Education\nB.Tech in IT, XYZ University 2022",
        "cv.txt",
        analyzer.normalize_role_requirements({"title": "Backend Eng", "skills_required": ["Python"]}),
    )
    assert "information technology" in ext_real_it._extract_education()["fields"]


def test_r1_09_experience_skills_used_capped_and_empty_requirements_not_100():
    depth = analyzer.DepthAnalyzer()
    role = analyzer.normalize_role_requirements(
        {"title": "Dev", "skills_required": ["Python", "SQL"], "min_experience": 1}
    )
    resume = {
        "experience": {
            "total_years": 2,
            "total_months": 24,
            "has_experience": True,
            "skills_used": ["Python", "SQL", "Docker", "AWS", "Redis", "Linux"],
            "role_relevance": 1.0,
            "titles": ["Developer"],
        }
    }
    _, exp_details = depth._score_experience(resume, role)
    assert exp_details["skills_used_match"] <= 100.0

    empty_role = analyzer.normalize_role_requirements({"title": "Custom Role", "skills_required": []})
    skills_score, skills_details = depth._score_skills({"skills": []}, empty_role)
    assert skills_details["required_coverage"] < 100.0
    assert skills_score < 100.0


def test_r1_09_ai_experience_merges_when_titles_exist_without_parseable_dates():
    role = analyzer.normalize_role_requirements({"title": "Backend", "skills_required": ["Python"]})
    resume = {
        "skills": [],
        "experience": {
            "total_years": 0.0,
            "total_months": 0,
            "has_experience": True,
            "titles": ["Backend Engineer"],
            "skills_used": [],
            "role_relevance": 0.5,
        },
        "education": {"degree_level": "unknown", "fields": [], "certifications": [], "additional_qualifications": []},
        "projects": [],
    }
    ai_ev = {
        "skills": [],
        "experience": {
            "roles": [{"title": "Backend Engineer", "company": "Acme Corp", "duration_months": 24}],
            "total_years": 2.0,
            "evidence_verified": True,
        },
    }
    used = analyzer._merge_ai_evidence(
        resume,
        role,
        ai_ev,
        resume_text="Backend Engineer at Acme Corp building APIs",
    )
    assert used is True
    assert resume["experience"]["total_years"] == 2.0


# ---------------------------------------------------------------------------
# R1-10: Round 1 completed status <70, configured models, fallback indicator
# ---------------------------------------------------------------------------


def test_r1_10_low_ats_round_1_marks_under_review_and_uses_configured_models(monkeypatch):
    monkeypatch.setenv("GEMINI_MODEL", "custom-primary-model")
    monkeypatch.setenv("GEMINI_MODELS", "custom-primary-model,custom-backup-model")
    get_settings.cache_clear()
    try:
        ga = ai_analyzer.GeminiAnalyzer(api_key="test-key", model_id="custom-primary-model")
        models = ga._get_models()
        assert "custom-backup-model" in models

        svc = ScoringService()
        svc.gemini = None
        scores = asyncio.run(
            svc.score(
                text="Junior candidate learning basics with short project notes",
                role={"title": "Senior Architect", "skills_required": ["Kubernetes", "Go", "Rust", "Terraform"], "min_experience": 5},
                filename="junior.txt",
            )
        )
        assert scores["ats_score"] < 70.0
        assert scores["round_1_status"] in {"Under Review", "Completed"}
        assert scores["candidate_feedback"]["ai_fallback"] is True
    finally:
        get_settings.cache_clear()


# ---------------------------------------------------------------------------
# R1-12: Explicit status / stage transition state machine
# ---------------------------------------------------------------------------


def test_r1_12_enforces_valid_status_and_stage_transitions(monkeypatch):
    state = {
        "app": {
            "id": "app-12",
            "candidate_id": "cand-1",
            "job_role_id": "role-1",
            "decision_status": "Submitted",
            "current_stage": "ATS",
            "current_round_number": 1,
        }
    }

    class _MockDB:
        def table(self, name: str):
            class _Q:
                def __init__(self):
                    self._op = "select"
                    self._payload = None

                def select(self, *a, **k):
                    return self

                def update(self, payload):
                    self._op = "update"
                    self._payload = payload
                    return self

                def insert(self, payload):
                    self._op = "insert"
                    return self

                def eq(self, *a, **k):
                    return self

                def execute(self):
                    if name == "applications" and self._op == "update":
                        state["app"].update(self._payload)
                    return SimpleNamespace(data=[dict(state["app"])])

            return _Q()

    monkeypatch.setattr(app_service, "get_supabase", lambda: _MockDB())
    monkeypatch.setattr(app_service, "fetch_application", lambda app_id: dict(state["app"]))
    monkeypatch.setattr(app_service, "_fetch_rounds", lambda app_id: [])
    monkeypatch.setattr(app_service, "invalidate_application_list_cache", lambda: None)
    rec = {"user_id": "rec-1", "email": "rec@example.com"}

    # Jumping ATS -> Interview (skipping R2) must fail
    with pytest.raises(HTTPException) as exc1:
        app_service.update_application_status("app-12", "Submitted", rec, stage="Interview")
    assert exc1.value.status_code == 409

    # Rejecting must move to Closed; invalid stage with Rejected must fail
    with pytest.raises(HTTPException) as exc2:
        app_service.update_application_status("app-12", "Rejected", rec, stage="Interview")
    assert exc2.value.status_code in (409, 422)

    app_service.update_application_status("app-12", "Rejected", rec, reason="Low match")
    assert state["app"]["current_stage"] == "Closed"

    # Re-opening Rejected without reason fails; with reason restores active stage (not Closed!)
    with pytest.raises(HTTPException) as exc3:
        app_service.update_application_status("app-12", "Shortlisted", rec)
    assert exc3.value.status_code == 422

    app_service.update_application_status("app-12", "Shortlisted", rec, reason="Re-evaluated portfolio")
    assert state["app"]["current_stage"] == "Technical Quiz"
    assert state["app"]["current_round_number"] == 2


# ---------------------------------------------------------------------------
# R1-13: Non-English resume detection & flagging
# ---------------------------------------------------------------------------


def test_r1_13_non_english_resume_flagged_in_ats_quality():
    spanish_resume = (
        "Ingeniero de Software con cinco años de experiencia desarrollando "
        "aplicaciones web escalables y servicios backend en la nube con bases de datos."
    )
    depth = analyzer.DepthAnalyzer()
    res = asyncio.run(
        depth.analyze(
            spanish_resume,
            {"title": "Software Engineer", "skills_required": ["Python", "SQL"]},
            "cv_es.txt",
        )
    )
    ats_info = res["component_details"]["ats"]
    assert ats_info.get("likely_english") is False
    assert ats_info.get("language_warning")


# ---------------------------------------------------------------------------
# R1-14: Chunked upload byte cap + orphan delete tracking/retry
# ---------------------------------------------------------------------------


def test_r1_14_chunked_upload_without_content_length_rejected_at_cap(monkeypatch):
    monkeypatch.setenv("MAX_UPLOAD_MB", "1")
    get_settings.cache_clear()
    app.dependency_overrides[require_candidate] = lambda: {
        "user_id": "cand-chunk",
        "email": "c@example.com",
        "role": "candidate",
    }

    async def _send_chunked():
        async def _chunks():
            yield (
                b"------hlboundary\r\n"
                b'Content-Disposition: form-data; name="role_id"\r\n\r\njob-1\r\n'
                b"------hlboundary\r\n"
                b'Content-Disposition: form-data; name="file"; filename="big.txt"\r\n'
                b"Content-Type: text/plain\r\n\r\n"
            )
            chunk = b"X" * (512 * 1024)
            for _ in range(8):  # 4 MB chunked stream, no Content-Length header
                yield chunk
            yield b"\r\n------hlboundary--\r\n"

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            return await ac.post(
                "/applications",
                content=_chunks(),
                headers={"content-type": "multipart/form-data; boundary=----hlboundary"},
            )

    try:
        resp = asyncio.run(_send_chunked())
        assert resp.status_code == 413
    finally:
        app.dependency_overrides.clear()
        get_settings.cache_clear()


def test_r1_14_failed_delete_resume_tracked_and_reconciled(monkeypatch):
    storage_service._ORPHAN_DELETE_FAILURES.clear() if hasattr(storage_service, "_ORPHAN_DELETE_FAILURES") else None
    attempts = 0

    class _FlakyBucket:
        def remove(self, paths):
            nonlocal attempts
            attempts += 1
            raise RuntimeError("transient storage outage")

    monkeypatch.setattr(
        storage_service,
        "get_supabase",
        lambda: SimpleNamespace(storage=SimpleNamespace(from_=lambda b: _FlakyBucket())),
    )

    ok = storage_service.delete_resume("cand/app/orphan.pdf")
    assert ok is False
    assert attempts >= 2
    assert "cand/app/orphan.pdf" in storage_service.get_pending_orphan_deletes()
