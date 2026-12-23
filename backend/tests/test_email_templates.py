"""Tests for email template escaping, tone, formatting, and OTP SMTP fallback."""

from __future__ import annotations

from backend.services import email_service


def _capture_dispatch(monkeypatch):
    sent = []
    monkeypatch.setattr(
        email_service,
        "_dispatch_email",
        lambda **kwargs: sent.append(kwargs) or True,
    )
    return sent


def test_round2_invitation_escapes_html_and_formats_expiry(monkeypatch):
    sent = _capture_dispatch(monkeypatch)
    email_service.send_round2_invitation_email(
        candidate_email="cand@example.com",
        candidate_name='<script>alert(1)</script> Alex',
        role_title='DevOps & <Cloud>',
        application_id="app-1",
        expires_at="2026-12-24T09:15:32.123456+00:00",
    )
    msg = sent[0]
    assert "<script>" not in msg["html_body"]
    assert "&lt;script&gt;" in msg["html_body"]
    assert "&lt;Cloud&gt;" in msg["html_body"]
    assert "Dec 24, 2026 at 09:15 UTC" in msg["html_body"]
    assert "Dec 24, 2026 at 09:15 UTC" in msg["text_body"]
    assert "2026-12-24T09:15:32.123456" not in msg["html_body"]


def test_final_interview_omits_missing_score_and_uses_poc_reply(monkeypatch):
    sent = _capture_dispatch(monkeypatch)
    email_service.send_final_interview_invitation_email(
        candidate_email="cand@example.com",
        candidate_name="Alex",
        role_title="Backend Engineer",
        application_id="app-1",
        composite_score=None,
        poc_email="hiring@company.com",
        notes='<img src=x onerror=alert(1)>',
    )
    msg = sent[0]
    assert "Top Tier" not in msg["html_body"]
    assert "Regional Headquarters" not in msg["html_body"]
    assert "Overall score" not in msg["html_body"]
    assert "<img" not in msg["html_body"]
    assert "Reply to" in msg["text_body"] or "reply to hiring@company.com" in msg["text_body"]
    assert "hiring@company.com" in msg["html_body"]


def test_rejection_omits_generic_fallback_bullets_and_escapes_note(monkeypatch):
    sent = _capture_dispatch(monkeypatch)
    email_service.send_constructive_rejection_email(
        candidate_email="cand@example.com",
        candidate_name="Alex",
        role_title="Backend Engineer",
        application_id="app-1",
        strengths=[],
        growth_areas=[],
        recruiter_note="Keep <b>building</b>!",
    )
    msg = sent[0]
    assert "What went well" not in msg["html_body"]
    assert "Areas to focus on" not in msg["html_body"]
    assert "Practise" not in msg["text_body"]
    assert "<b>building</b>" not in msg["html_body"]
    assert "&lt;b&gt;building&lt;/b&gt;" in msg["html_body"]


def test_round_outcome_uses_voice_hr_interview_label(monkeypatch):
    sent = _capture_dispatch(monkeypatch)
    email_service.send_round_outcome_email(
        candidate_email="cand@example.com",
        candidate_name="Alex",
        role_title="Backend Engineer",
        application_id="app-1",
        round_number=3,
        passed=True,
    )
    assert "Voice HR Interview" in sent[0]["subject"]
    assert "Spoken HR Interview" not in sent[0]["html_body"]


def test_otp_email_uses_minimal_shell_hides_code_from_subject_and_falls_back_to_smtp(monkeypatch):
    captured = {}
    monkeypatch.setattr(email_service, "_send_via_brevo_api", lambda *a, **k: False)
    monkeypatch.setattr(
        email_service,
        "_send_via_smtp",
        lambda to, subj, html_body, text_body: captured.update(
            {"to": to, "subject": subj, "html": html_body, "text": text_body}
        )
        or (True, "Dispatched live email via SMTP"),
    )
    logged = []
    monkeypatch.setattr(
        email_service,
        "_log_email_dispatch",
        lambda **kwargs: logged.append(kwargs),
    )

    assert email_service.dispatch_otp_email("u@example.com", "482913", "<b>Alex</b>") is True
    assert "482913" not in captured["subject"]
    assert "482913" in captured["text"]
    assert "482913" in captured["html"]
    assert "<b>Alex</b>" not in captured["html"]
    assert "&lt;b&gt;Alex&lt;/b&gt;" in captured["html"]
    assert "ONE-TIME PASSCODE" not in captured["html"].upper()
    assert "#faf8f4" in captured["html"]
    assert logged[0]["status"] == "SENT_SMTP"
