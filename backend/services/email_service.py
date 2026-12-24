import html
import logging
import smtplib
from datetime import datetime, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

from backend.core.config import get_settings, PROJECT_ROOT
from backend.core.logging import append_audit_log
from backend.db.client import get_supabase

logger = logging.getLogger(__name__)

EMAIL_LOG_PATH = PROJECT_ROOT / "backend" / "logs" / "email_notifications.txt"


def _log_email_dispatch(
    to_email: str,
    subject: str,
    candidate_name: str,
    role_title: str,
    expires_at: str,
    status: str,
    details: str = "",
) -> None:
    """Appends an audit record to backend/logs/email_notifications.txt."""
    try:
        EMAIL_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        entry = (
            "========================================================================================\n"
            f"[TIMESTAMP]         {timestamp}\n"
            f"[TO]                {to_email}\n"
            f"[CANDIDATE]         {candidate_name}\n"
            f"[ROLE]              {role_title}\n"
            f"[SUBJECT]           {subject}\n"
            f"[EXPIRES_AT]        {expires_at}\n"
            f"[STATUS]            {status}\n"
            f"[DETAILS]           {details}\n"
            "========================================================================================\n\n"
        )
        append_audit_log(EMAIL_LOG_PATH, entry)
    except Exception as err:
        logger.warning("Failed to write to email notifications log: %s", err)


def _send_via_brevo_api(to_email: str, subject: str, html_body: str, text_body: str) -> bool:
    settings = get_settings()
    api_key = getattr(settings, "email_api", None)
    # Never fall back to a hardcoded mailbox: an unset sender would send real
    # candidate mail from someone else's address. Without a configured sender
    # the dispatch is reported as not sent and the audit log records it.
    sender_email = (settings.email or settings.smtp_from_email or "").strip()
    if not api_key or not sender_email:
        return False
    try:
        import requests
        resp = requests.post(
            "https://api.brevo.com/v3/smtp/email",
            headers={
                "api-key": api_key,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            json={
                "sender": {"name": "HireLens", "email": sender_email},
                "to": [{"email": to_email}],
                "subject": subject,
                "htmlContent": html_body,
                "textContent": text_body,
            },
            timeout=8,
        )
        if resp.status_code in (200, 201, 202):
            logger.info("Successfully dispatched live email to %s via Brevo API", to_email)
            return True
        logger.warning("Brevo API responded with %s: %s", resp.status_code, resp.text)
    except Exception as exc:
        logger.warning("Brevo API dispatch failed: %s", exc)
    return False


def _esc(value: object) -> str:
    """Escapes untrusted text before placing it inside email HTML."""
    return html.escape(str(value if value is not None else ""), quote=True)


def _format_email_timestamp(value: str) -> str:
    """Formats ISO timestamps for humans (e.g. 'Dec 24, 2026 at 09:15 UTC')."""
    text = str(value or "").strip()
    if not text:
        return "To be confirmed"
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    utc_dt = parsed.astimezone(timezone.utc)
    return f"{utc_dt.strftime('%b')} {utc_dt.day}, {utc_dt.year} at {utc_dt.strftime('%H:%M')} UTC"


def _send_via_smtp(to_email: str, subject: str, html_body: str, text_body: str) -> tuple[bool, str]:
    """Attempts SMTP delivery when SMTP credentials are configured."""
    settings = get_settings()
    smtp_host = getattr(settings, "smtp_host", None)
    smtp_port = getattr(settings, "smtp_port", 587)
    smtp_user = getattr(settings, "smtp_user", None)
    smtp_password = getattr(settings, "smtp_password", None)
    sender = (
        getattr(settings, "smtp_from_email", None)
        or getattr(settings, "email", None)
        or "noreply@hirelens.com"
    )
    if not (smtp_host and smtp_user and smtp_password):
        return False, ""
    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = sender
        msg["To"] = to_email
        msg.attach(MIMEText(text_body, "plain"))
        msg.attach(MIMEText(html_body, "html"))

        with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as server:
            server.starttls()
            server.login(smtp_user, smtp_password)
            server.send_message(msg)
        logger.info("Successfully sent '%s' email to %s", subject, to_email)
        return True, f"Dispatched live email via SMTP {smtp_host}:{smtp_port}"
    except Exception as exc:
        logger.warning("SMTP email dispatch failed: %s. Recorded to email dispatch log.", exc)
        return False, f"SMTP dispatch failed ({exc}); logged to persistent audit dispatch queue."


def _dispatch_email(
    to_email: str,
    subject: str,
    text_body: str,
    html_body: str,
    candidate_name: str,
    role_title: str,
    application_id: str,
    action_event: str,
    metadata_extra: dict | None = None,
) -> bool:
    """Dispatches an email via Brevo API/SMTP if configured, logs to persistent audit file, and records event to Supabase."""
    sent_via_smtp = False
    status_detail = ""

    # 1. Try Brevo API first, then SMTP fallback
    if _send_via_brevo_api(to_email, subject, html_body, text_body):
        sent_via_smtp = True
        status_detail = "Dispatched live email via Brevo API"
    else:
        smtp_sent, smtp_detail = _send_via_smtp(to_email, subject, html_body, text_body)
        if smtp_sent:
            sent_via_smtp = True
            status_detail = smtp_detail
        elif smtp_detail:
            status_detail = smtp_detail
        else:
            status_detail = "Live email not dispatched; generated and logged to audit dispatch queue."
            logger.info("[EMAIL-DISPATCH] '%s' generated for %s (%s)", subject, to_email, role_title)

    _log_email_dispatch(
        to_email=to_email,
        subject=subject,
        candidate_name=candidate_name,
        role_title=role_title,
        expires_at=str((metadata_extra or {}).get("expires_at") or "N/A"),
        status="SENT_SMTP" if sent_via_smtp else "LOGGED_LOCAL",
        details=status_detail,
    )

    try:
        event_meta = {
            "to": to_email,
            "subject": subject,
            "sent_via_smtp": sent_via_smtp,
        }
        if metadata_extra:
            event_meta.update(metadata_extra)
        get_supabase().table("application_events").insert(
            {
                "application_id": application_id,
                "action": action_event,
                "metadata": event_meta,
            }
        ).execute()
    except Exception as ev_err:
        logger.debug("Could not record email event to Supabase: %s", ev_err)

    return True


def _simple_email_html(title: str, body_html: str, footer: str = "") -> str:
    """Minimal, mobile-safe email shell matching HireLens warm-neutral brand."""
    safe_title = _esc(title)
    safe_footer = _esc(footer) if footer else "Sent by HireLens."
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{safe_title}</title>
</head>
<body style="margin: 0; padding: 0; background-color: #faf8f4;">
  <div style="max-width: 520px; margin: 0 auto; padding: 28px 16px; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Arial, sans-serif; color: #1a1817; font-size: 15px; line-height: 1.6;">
    <div style="padding-bottom: 14px; font-size: 14px; font-weight: 600; color: #1a1817; letter-spacing: -0.01em;">HireLens</div>
    <div style="background-color: #ffffff; border: 1px solid #e5e0d8; border-radius: 8px; padding: 26px 24px;">
      {body_html}
    </div>
    <div style="padding-top: 14px; font-size: 12px; color: #78736b;">
      {safe_footer}
    </div>
  </div>
</body>
</html>"""


def _email_button(label: str, url: str) -> str:
    safe_label = _esc(label)
    safe_url = _esc(url)
    return (
        f'<p style="margin: 22px 0 18px;">'
        f'<a href="{safe_url}" style="display: inline-block; background-color: #1a1817; color: #faf8f4; '
        f'text-decoration: none; font-size: 14px; font-weight: 600; padding: 10px 18px; border-radius: 6px;">'
        f'{safe_label}</a></p>'
    )


def send_round2_invitation_email(
    candidate_email: str,
    candidate_name: str,
    role_title: str,
    application_id: str,
    expires_at: str,
) -> bool:
    """Dispatches a Round 2 Technical Assessment invitation email directing the candidate to their portal."""
    settings = get_settings()
    subject = f"Round 2 assessment — {role_title}"
    frontend_base = (settings.frontend_url or "").rstrip("/")
    portal_link = f"{frontend_base}/dashboard"
    readable_expiry = _format_email_timestamp(expires_at)

    text_body = f"""Hi {candidate_name},

Thanks for applying for the {role_title} role. Your resume has been shortlisted, and you're invited to the next step.

Round 2: Technical Assessment
- 20 questions (18 multiple choice, 2 coding)
- 60 minutes once you start
- Available until {readable_expiry}

Open your portal to begin:
{portal_link}

Please use a laptop or desktop with a working webcam and microphone.

HireLens Hiring Team
"""

    html_body = _simple_email_html(
        title="Round 2 invitation",
        body_html=f"""
      <h2 style="margin: 0 0 12px; font-size: 19px; color: #1a1817; font-weight: 600;">Round 2 assessment</h2>
      <p style="margin: 0 0 12px;">Hi {_esc(candidate_name)},</p>
      <p style="margin: 0 0 16px;">
        Thanks for applying for the <strong>{_esc(role_title)}</strong> role. Your resume has been shortlisted, and you're invited to the next step.
      </p>
      <ul style="margin: 0 0 4px; padding-left: 20px; color: #44403c;">
        <li>20 questions (18 multiple choice, 2 coding)</li>
        <li>60 minutes once you start</li>
        <li>Available until {_esc(readable_expiry)}</li>
      </ul>
      {_email_button('Open candidate portal', portal_link)}
      <p style="margin: 0; font-size: 13px; color: #78736b;">
        Please use a laptop or desktop with a working webcam and microphone.
      </p>
    """,
    )

    return _dispatch_email(
        to_email=candidate_email,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        candidate_name=candidate_name,
        role_title=role_title,
        application_id=application_id,
        action_event="round_2_invitation_email_sent",
        metadata_extra={"expires_at": expires_at},
    )


def send_round_outcome_email(
    candidate_email: str,
    candidate_name: str,
    role_title: str,
    application_id: str,
    round_number: int,
    passed: bool,
    reason: str = "",
) -> bool:
    """Dispatches a round result outcome email (pass or fail) directing candidate to the portal without direct test URLs."""
    settings = get_settings()
    frontend_base = (settings.frontend_url or "").rstrip("/")
    portal_link = f"{frontend_base}/dashboard"
    round_names = {
        1: "Resume Screening",
        2: "Technical Assessment",
        3: "Voice HR Interview",
        4: "Final Review",
    }
    r_name = round_names.get(round_number, f"Round {round_number}")

    if passed:
        subject = f"You passed {r_name} — {role_title}"
        action_event = f"round_{round_number}_passed_email_sent"
        headline = f"You passed {r_name}"
        intro_text = f"You passed {r_name} for the {role_title} role."
        intro_html = f"You passed {_esc(r_name)} for the <strong>{_esc(role_title)}</strong> role."
        next_step_desc = "Sign in to your portal to see your score and the next step."
    else:
        subject = f"Update on your {role_title} application"
        action_event = f"round_{round_number}_failed_email_sent"
        headline = f"Update on {r_name}"
        intro_text = f"Thank you for completing {r_name} for the {role_title} role."
        intro_html = f"Thank you for completing {_esc(r_name)} for the <strong>{_esc(role_title)}</strong> role."
        next_step_desc = (
            "We won't be moving forward with your application this time. "
            "Your scorecard and notes are available in your portal."
        )

    text_body = f"""Hi {candidate_name},

{intro_text}

{next_step_desc}

Candidate portal: {portal_link}

HireLens Hiring Team
"""

    html_body = _simple_email_html(
        title=headline,
        body_html=f"""
      <h2 style="margin: 0 0 12px; font-size: 19px; color: #1a1817; font-weight: 600;">{_esc(headline)}</h2>
      <p style="margin: 0 0 12px;">Hi {_esc(candidate_name)},</p>
      <p style="margin: 0 0 12px;">{intro_html}</p>
      <p style="margin: 0 0 4px;">{_esc(next_step_desc)}</p>
      {_email_button('Open candidate portal', portal_link)}
    """,
    )

    return _dispatch_email(
        to_email=candidate_email,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        candidate_name=candidate_name,
        role_title=role_title,
        application_id=application_id,
        action_event=action_event,
        metadata_extra={"round_number": round_number, "passed": passed, "reason": reason},
    )


def send_final_interview_invitation_email(
    candidate_email: str,
    candidate_name: str,
    role_title: str,
    application_id: str,
    composite_score: float | None = None,
    interview_date: str = "",
    interview_time: str = "",
    interview_location: str = "",
    poc_name: str = "",
    poc_email: str = "",
    notes: str = "",
) -> bool:
    """Dispatches a Final Interview invitation email to shortlisted candidates."""
    subject = f"Final interview — {role_title}"

    display_date = interview_date or "To be confirmed"
    display_time = interview_time or "To be confirmed"
    display_location = interview_location or "To be confirmed"
    display_poc = (
        f"{poc_name} ({poc_email})"
        if poc_name and poc_email
        else (poc_name or poc_email or "Hiring team")
    )
    score_line = f"Overall score: {composite_score:g}%" if composite_score is not None else ""
    reply_line = (
        f"Please reply to {poc_email} to confirm your availability."
        if poc_email
        else "Please reply to confirm your availability."
    )

    text_lines = [
        f"Hi {candidate_name},",
        "",
        f"We'd like to invite you to a final interview for the {role_title} role.",
        "",
        f"Date: {display_date}",
        f"Time: {display_time}",
        f"Location: {display_location}",
        f"Contact: {display_poc}",
    ]
    if score_line:
        text_lines.append(score_line)
    if notes:
        text_lines.extend(["", notes])
    text_lines.extend(["", reply_line, "", "HireLens Hiring Team"])
    text_body = "\n".join(text_lines) + "\n"

    notes_html = (
        f'<p style="margin: 14px 0 0; font-size: 14px; color: #44403c;">{_esc(notes)}</p>'
        if notes else ""
    )
    score_html = (
        f'<p style="margin: 12px 0 0; font-size: 14px; color: #44403c;">Overall score: <strong>{_esc(f"{composite_score:g}%")}</strong></p>'
        if composite_score is not None else ""
    )
    html_body = _simple_email_html(
        title="Final interview",
        body_html=f"""
      <h2 style="margin: 0 0 12px; font-size: 19px; color: #1a1817; font-weight: 600;">Final interview</h2>
      <p style="margin: 0 0 12px;">Hi {_esc(candidate_name)},</p>
      <p style="margin: 0 0 16px;">We'd like to invite you to a final interview for the <strong>{_esc(role_title)}</strong> role.</p>
      <div style="border-top: 1px solid #e5e0d8; border-bottom: 1px solid #e5e0d8; padding: 12px 0; font-size: 14px; color: #44403c;">
        <p style="margin: 0 0 4px;"><strong style="color: #1a1817;">Date:</strong> {_esc(display_date)}</p>
        <p style="margin: 0 0 4px;"><strong style="color: #1a1817;">Time:</strong> {_esc(display_time)}</p>
        <p style="margin: 0 0 4px;"><strong style="color: #1a1817;">Location:</strong> {_esc(display_location)}</p>
        <p style="margin: 0;"><strong style="color: #1a1817;">Contact:</strong> {_esc(display_poc)}</p>
      </div>
      {score_html}
      {notes_html}
      <p style="margin: 16px 0 0;">{_esc(reply_line)}</p>
    """,
        footer=f"Application ID: {application_id}",
    )

    return _dispatch_email(
        to_email=candidate_email,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        candidate_name=candidate_name,
        role_title=role_title,
        application_id=application_id,
        action_event="final_interview_invitation_email_sent",
        metadata_extra={
            "interview_date": display_date,
            "interview_time": display_time,
            "interview_location": display_location,
            "poc": display_poc,
            "composite_score": composite_score,
        },
    )


def send_constructive_rejection_email(
    candidate_email: str,
    candidate_name: str,
    role_title: str,
    application_id: str,
    strengths: list[str] | None = None,
    growth_areas: list[str] | None = None,
    composite_score: float | None = None,
    recruiter_note: str = "",
) -> bool:
    """Dispatches a clear, respectful rejection email with real feedback when available."""
    subject = f"Update on your {role_title} application"

    clean_strengths = [str(s).strip() for s in (strengths or []) if str(s or "").strip() and len(str(s).strip()) > 3][:3]
    clean_growth = [str(g).strip() for g in (growth_areas or []) if str(g or "").strip() and len(str(g).strip()) > 3][:3]
    score_line = f"Your overall score was {composite_score:g}%." if composite_score is not None else ""

    text_lines = [
        f"Hi {candidate_name},",
        "",
        f"Thanks for applying for the {role_title} role and taking the time to go through our assessments. We won't be moving forward with your application this time.",
    ]
    if score_line:
        text_lines.append(score_line)
    if clean_strengths:
        text_lines.extend(["", "What went well:"])
        text_lines.extend([f"- {s}" for s in clean_strengths])
    if clean_growth:
        text_lines.extend(["", "Areas to focus on:"])
        text_lines.extend([f"- {g}" for g in clean_growth])
    if recruiter_note:
        text_lines.extend(["", "Note from the hiring team:", recruiter_note])
    text_lines.extend(["", "We appreciate your interest and wish you the best in your search.", "", "HireLens Hiring Team"])
    text_body = "\n".join(text_lines) + "\n"

    strengths_html = ""
    if clean_strengths:
        items = "".join(f'<li style="margin-bottom: 4px;">{_esc(s)}</li>' for s in clean_strengths)
        strengths_html = (
            '<p style="margin: 14px 0 4px; font-weight: 600; color: #1a1817;">What went well</p>'
            f'<ul style="margin: 0; padding-left: 20px; color: #44403c;">{items}</ul>'
        )
    growth_html = ""
    if clean_growth:
        items = "".join(f'<li style="margin-bottom: 4px;">{_esc(g)}</li>' for g in clean_growth)
        growth_html = (
            '<p style="margin: 14px 0 4px; font-weight: 600; color: #1a1817;">Areas to focus on</p>'
            f'<ul style="margin: 0; padding-left: 20px; color: #44403c;">{items}</ul>'
        )
    score_html = f'<p style="margin: 0 0 12px;">{_esc(score_line)}</p>' if score_line else ""
    note_html = (
        f'<p style="margin: 16px 0 0; font-size: 14px; color: #44403c;"><strong style="color: #1a1817;">Note from the hiring team:</strong> {_esc(recruiter_note)}</p>'
        if recruiter_note else ""
    )

    html_body = _simple_email_html(
        title=f"Update on your {role_title} application",
        body_html=f"""
      <h2 style="margin: 0 0 12px; font-size: 19px; color: #1a1817; font-weight: 600;">Update on your application</h2>
      <p style="margin: 0 0 12px;">Hi {_esc(candidate_name)},</p>
      <p style="margin: 0 0 12px;">
        Thanks for applying for the <strong>{_esc(role_title)}</strong> role and taking the time to go through our assessments. We won't be moving forward with your application this time.
      </p>
      {score_html}
      {strengths_html}
      {growth_html}
      {note_html}
      <p style="margin: 16px 0 0; color: #44403c;">We appreciate your interest and wish you the best in your search.</p>
    """,
        footer=f"Application ID: {application_id}",
    )

    return _dispatch_email(
        to_email=candidate_email,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        candidate_name=candidate_name,
        role_title=role_title,
        application_id=application_id,
        action_event="constructive_rejection_email_sent",
        metadata_extra={
            "strengths_count": len(clean_strengths),
            "growth_areas_count": len(clean_growth),
            "composite_score": composite_score,
            "has_recruiter_note": bool(recruiter_note),
        },
    )


def dispatch_otp_email(to_email: str, otp_code: str, candidate_name: str = "") -> bool:
    """Dispatches a 6-digit email verification code via Brevo API or SMTP and logs to audit file."""
    name_display = candidate_name.strip() if candidate_name else to_email.split("@")[0]
    # Keep the code out of the subject line so it never lands in audit logs.
    subject = "Your HireLens email verification code"

    text_body = f"""Hi {name_display},

Your HireLens verification code is: {otp_code}

Enter this code on the signup page to confirm your email address. It expires in 10 minutes.

If you didn't request this, you can ignore this email.

HireLens
"""

    html_body = _simple_email_html(
        title="Verify your email",
        body_html=f"""
      <h2 style="margin: 0 0 12px; font-size: 19px; color: #1a1817; font-weight: 600;">Confirm your email</h2>
      <p style="margin: 0 0 16px;">Hi {_esc(name_display)}, use this code to finish setting up your HireLens account:</p>
      <div style="background-color: #faf8f4; border: 1px solid #e5e0d8; border-radius: 6px; padding: 16px; text-align: center; margin: 16px 0;">
        <span style="font-family: ui-monospace, SFMono-Regular, Consolas, Menlo, monospace; font-size: 28px; font-weight: 700; letter-spacing: 0.3em; color: #1a1817;">{_esc(otp_code)}</span>
      </div>
      <p style="margin: 0; font-size: 13px; color: #78736b;">
        This code expires in 10 minutes. Don't share it with anyone.
      </p>
    """,
        footer="If you didn't sign up for HireLens, you can ignore this email.",
    )

    if _send_via_brevo_api(to_email, subject, html_body, text_body):
        status = "SENT_LIVE"
        status_detail = "Dispatched live email via Brevo API"
    else:
        smtp_sent, smtp_detail = _send_via_smtp(to_email, subject, html_body, text_body)
        if smtp_sent:
            status = "SENT_SMTP"
            status_detail = smtp_detail
        else:
            status = "LOGGED_LOCAL"
            status_detail = smtp_detail or "Logged to audit dispatch file"

    _log_email_dispatch(
        to_email=to_email,
        subject=subject,
        candidate_name=name_display,
        role_title="Signup Email Verification",
        expires_at="10m",
        status=status,
        details=status_detail,
    )
    return True


def send_recruiter_progress_email(
    *,
    round_number: int,
    application_id: str,
    candidate_name: str,
    role_title: str,
    candidate_email: str = "",
    score: float | None = None,
    status_label: str = "",
    summary_items: list[tuple[str, str]] | None = None,
    note: str = "",
    recipient_emails: list[str] | None = None,
) -> int:
    """Sends a concise progress notification to configured recruiter inbox(es).

    Never attaches resumes, audio, or transcripts — only summary metrics and a
    direct link to the authenticated recruiter application page. Returns the
    number of recipients dispatched to (0 when RECRUITER_NOTIFICATION_EMAIL is
    unset).
    """
    settings = get_settings()
    recipients = (
        [r.strip() for r in recipient_emails if r and r.strip()]
        if recipient_emails is not None
        else settings.recruiter_notification_emails
    )
    if not recipients:
        return 0

    frontend_base = (settings.frontend_url or "").rstrip("/")
    review_link = f"{frontend_base}/recruiter/applications/{application_id}"
    safe_name = candidate_name or "Candidate"
    safe_role = role_title or "Open Role"

    round_meta = {
        1: ("Round 1 · ATS Scored", "New application", "Review application"),
        2: ("Round 2 · Technical Assessment", "Round 2 completed", "View Round 2 report"),
        3: ("Round 3 · Voice HR Interview", "Round 3 evaluated", "Open HR report"),
    }
    heading, subject_prefix, cta_label = round_meta.get(
        round_number,
        (f"Round {round_number} update", f"Round {round_number} update", "Open application"),
    )

    score_str = f"{score:.1f}" if isinstance(score, (int, float)) else "Pending"
    subject = f"{subject_prefix} — {safe_role} ({safe_name})"
    if isinstance(score, (int, float)):
        subject = f"{subject_prefix} — {safe_role} ({score_str})"

    rows: list[tuple[str, str]] = [
        ("Candidate", safe_name),
        ("Role", safe_role),
    ]
    if candidate_email:
        rows.append(("Email", candidate_email))
    rows.append(("Score", score_str if score_str == "Pending" else f"{score_str}%"))
    if status_label:
        rows.append(("Status", status_label))
    if summary_items:
        for k, v in summary_items:
            if k and v:
                rows.append((str(k), str(v)))

    text_lines = [
        f"{heading}",
        "",
        *[f"- {k}: {v}" for k, v in rows],
    ]
    if note:
        text_lines.extend(["", note])
    text_lines.extend(["", f"{cta_label}: {review_link}"])
    text_body = "\n".join(text_lines) + "\n"

    rows_html = "".join(
        f'<tr><td style="padding: 5px 12px 5px 0; color: #78736b; font-size: 13px; vertical-align: top; white-space: nowrap;">{_esc(k)}</td>'
        f'<td style="padding: 5px 0; color: #1a1817; font-size: 14px; font-weight: 500;">{_esc(v)}</td></tr>'
        for k, v in rows
    )
    note_html = (
        f'<p style="margin: 14px 0 0; padding: 10px 12px; background-color: #faf8f4; '
        f'border: 1px solid #e5e0d8; border-radius: 6px; font-size: 13px; color: #44403c;">'
        f'{_esc(note)}</p>'
        if note
        else ""
    )

    html_body = _simple_email_html(
        title=heading,
        body_html=f"""
      <h2 style="margin: 0 0 14px; font-size: 19px; color: #1a1817; font-weight: 600;">{_esc(heading)}</h2>
      <table style="width: 100%; border-collapse: collapse; margin: 0 0 4px;">
        {rows_html}
      </table>
      {note_html}
      {_email_button(cta_label, review_link)}
      <p style="margin: 0; font-size: 12px; color: #78736b;">
        Sign in to your recruiter workspace to view the full report, resume, and integrity evidence.
      </p>
    """,
        footer="Recruiter progress alert from HireLens.",
    )

    sent_count = 0
    for recipient in recipients:
        ok = _dispatch_email(
            to_email=recipient,
            subject=subject,
            text_body=text_body,
            html_body=html_body,
            candidate_name=safe_name,
            role_title=safe_role,
            application_id=application_id,
            action_event=f"recruiter_round_{round_number}_notification_sent",
            metadata_extra={
                "round_number": round_number,
                "score": score,
                "status_label": status_label,
            },
        )
        if ok:
            sent_count += 1
    return sent_count



