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
    settings = get_settings()
    smtp_host = getattr(settings, "smtp_host", None)
    smtp_port = getattr(settings, "smtp_port", 587)
    smtp_user = getattr(settings, "smtp_user", None)
    smtp_password = getattr(settings, "smtp_password", None)
    sender = getattr(settings, "smtp_from_email", "noreply@hirelens.com")

    sent_via_smtp = False
    status_detail = ""

    # 1. Try Brevo API first
    if _send_via_brevo_api(to_email, subject, html_body, text_body):
        sent_via_smtp = True
        status_detail = "Dispatched live email via Brevo API"
    elif smtp_host and smtp_user and smtp_password:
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
            sent_via_smtp = True
            status_detail = f"Dispatched live email via SMTP {smtp_host}:{smtp_port}"
            logger.info("Successfully sent '%s' email to %s", subject, to_email)
        except Exception as exc:
            logger.warning("SMTP email dispatch failed: %s. Recorded to email dispatch log.", exc)
            status_detail = f"SMTP dispatch failed ({exc}); logged to persistent audit dispatch queue."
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
    """Minimal, mobile-safe email shell: single column, fluid width, viewport meta."""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title}</title>
</head>
<body style="margin: 0; padding: 0; background-color: #f6f7f9;">
  <div style="max-width: 520px; margin: 0 auto; padding: 24px 16px; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Arial, sans-serif; color: #1e293b; font-size: 15px; line-height: 1.6;">
    <div style="padding-bottom: 14px; font-size: 13px; font-weight: 600; color: #475569;">HireLens</div>
    <div style="background-color: #ffffff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 24px;">
      {body_html}
    </div>
    <div style="padding-top: 14px; font-size: 12px; color: #64748b;">
      {footer or 'This is an automated message from HireLens.'}
    </div>
  </div>
</body>
</html>"""


def _email_button(label: str, url: str) -> str:
    return (
        f'<p style="margin: 20px 0;">'
        f'<a href="{url}" style="display: inline-block; background-color: #0f172a; color: #ffffff; '
        f'text-decoration: none; font-size: 14px; font-weight: 600; padding: 10px 18px; border-radius: 6px;">'
        f'{label}</a></p>'
    )


def send_round2_invitation_email(
    candidate_email: str,
    candidate_name: str,
    role_title: str,
    application_id: str,
    expires_at: str,
) -> bool:
    """Dispatches a formal Round 2 Technical Assessment invitation email directing the candidate to their portal."""
    settings = get_settings()
    subject = f"Round 2 assessment - {role_title}"
    frontend_base = (settings.frontend_url or "").rstrip("/")
    portal_link = f"{frontend_base}/dashboard"

    text_body = f"""Hello {candidate_name},

Thanks for applying for the {role_title} role. Your resume has been shortlisted, and we would like you to take the next step.

Round 2: Technical Assessment
- 20 questions (18 multiple choice, 2 coding)
- 60 minutes
- Available until {expires_at}

Start the assessment from your candidate portal:
{portal_link}

Please use a desktop or laptop with a working webcam and microphone.

HireLens Hiring Team
"""

    html_body = _simple_email_html(
        title="Round 2 invitation",
        body_html=f"""
      <h2 style="margin: 0 0 12px; font-size: 20px; color: #0f172a;">You're invited to Round 2</h2>
      <p style="margin: 0 0 12px;">Hello {candidate_name},</p>
      <p style="margin: 0 0 16px;">
        Thanks for applying for the <strong>{role_title}</strong> role. Your resume has been shortlisted, and we would like you to take the next step.
      </p>
      <p style="margin: 0 0 6px; font-weight: 600; color: #0f172a;">Technical Assessment</p>
      <ul style="margin: 0 0 4px; padding-left: 20px;">
        <li>20 questions: 18 multiple choice, 2 coding</li>
        <li>60 minutes</li>
        <li>Available until {expires_at}</li>
      </ul>
      {_email_button('Open candidate portal', portal_link)}
      <p style="margin: 0; font-size: 13px; color: #64748b;">
        Please use a desktop or laptop with a working webcam and microphone.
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
        1: "Resume Screening (ATS)",
        2: "Technical Assessment",
        3: "Spoken HR Interview",
        4: "Final Review",
    }
    r_name = round_names.get(round_number, f"Round {round_number}")

    if passed:
        subject = f"You Passed {r_name} - {role_title}"
        action_event = f"round_{round_number}_passed_email_sent"
        headline = f"You passed {r_name}"
        intro = f"Good news, {candidate_name}. You passed {r_name} for the {role_title} role."
        next_step_desc = "Log in to your candidate portal to see your score and what happens next."
    else:
        subject = f"Update on your {role_title} application"
        action_event = f"round_{round_number}_failed_email_sent"
        headline = f"Update on {r_name}"
        intro = f"Hello {candidate_name}. Thank you for completing {r_name} for the {role_title} role."
        next_step_desc = (
            "We won't be moving forward with your application this time. "
            "You can view your scorecard and feedback in your candidate portal."
        )

    text_body = f"""Hello {candidate_name},

{intro}

{next_step_desc}

Candidate portal: {portal_link}

HireLens Hiring Team
"""

    html_body = _simple_email_html(
        title=headline,
        body_html=f"""
      <h2 style="margin: 0 0 12px; font-size: 20px; color: #0f172a;">{headline}</h2>
      <p style="margin: 0 0 12px;">{intro}</p>
      <p style="margin: 0 0 4px;">{next_step_desc}</p>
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
    """Dispatches a formal Final In-Person / Partner Interview invitation email to successful candidates."""
    subject = f"Final interview invitation - {role_title}"

    display_date = interview_date or "To be mutually scheduled"
    display_time = interview_time or "Morning session"
    display_location = interview_location or "HireLens Regional Headquarters / Virtual Partner Room"
    display_poc = f"{poc_name} ({poc_email})" if poc_name and poc_email else (poc_name or poc_email or "Recruitment Coordination Team")
    score_display = f"{composite_score:g}%" if composite_score is not None else "Top Tier"

    text_body = f"""Hello {candidate_name},

We would like to invite you to the final interview for the {role_title} role.

Date: {display_date}
Time: {display_time}
Location: {display_location}
Contact: {display_poc}

{notes or "Please bring a valid photo ID."}

Please reply to this email to confirm your availability.

HireLens Hiring Team
"""

    notes_html = (
        f'<p style="margin: 12px 0 0; font-size: 13px; color: #475569;">{notes}</p>' if notes else ""
    )
    html_body = _simple_email_html(
        title="Final interview invitation",
        body_html=f"""
      <h2 style="margin: 0 0 12px; font-size: 20px; color: #0f172a;">Final interview invitation</h2>
      <p style="margin: 0 0 16px;">Hello {candidate_name}, we would like to invite you to the final interview for the <strong>{role_title}</strong> role.</p>
      <p style="margin: 0 0 6px; font-weight: 600; color: #0f172a;">Interview details</p>
      <p style="margin: 0;">Date: {display_date}</p>
      <p style="margin: 0;">Time: {display_time}</p>
      <p style="margin: 0;">Location: {display_location}</p>
      <p style="margin: 0;">Contact: {display_poc}</p>
      {notes_html}
      <p style="margin: 16px 0 0;">Your overall score: <strong>{score_display}</strong></p>
      <p style="margin: 16px 0 0;">Please reply to this email to confirm your availability.</p>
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
    """Dispatches an empathetic, constructive feedback email to candidates who completed all rounds but were not selected."""
    subject = f"Update on your {role_title} application"

    clean_strengths = [s for s in (strengths or []) if s and len(s) > 3][:3]
    clean_growth = [g for g in (growth_areas or []) if g and len(g) > 3][:3]

    if not clean_strengths:
        clean_strengths = [
            "You completed every stage of the hiring process.",
            "You showed solid core computer science fundamentals.",
        ]
    if not clean_growth:
        clean_growth = [
            "Practise more timed algorithm problems.",
            "Add more depth to your hands-on project work.",
        ]

    score_line = f"Your overall score was {composite_score:g}%." if composite_score is not None else ""

    text_body = f"""Hello {candidate_name},

Thank you for applying for the {role_title} role and for completing our assessments. We won't be moving forward with your application this time.
{score_line}

What went well:
"""
    for s in clean_strengths:
        text_body += f"- {s}\n"

    text_body += "\nAreas to work on:\n"
    for g in clean_growth:
        text_body += f"- {g}\n"

    if recruiter_note:
        text_body += f"\nNote from the hiring team:\n{recruiter_note}\n"

    text_body += """
We'll keep your profile on file and encourage you to apply again in the future.

HireLens Hiring Team
"""

    strengths_html = "".join([f"<li style=\"margin-bottom: 4px;\">{s}</li>" for s in clean_strengths])
    growth_html = "".join([f"<li style=\"margin-bottom: 4px;\">{g}</li>" for g in clean_growth])
    score_html = f"<p style=\"margin: 0 0 12px;\">{score_line}</p>" if score_line else ""
    note_html = (
        f'<p style="margin: 16px 0 0; font-size: 14px;"><strong>Note from the hiring team:</strong> {recruiter_note}</p>'
        if recruiter_note else ""
    )

    html_body = _simple_email_html(
        title=f"Update on your {role_title} application",
        body_html=f"""
      <h2 style="margin: 0 0 12px; font-size: 20px; color: #0f172a;">Update on your application</h2>
      <p style="margin: 0 0 12px;">Hello {candidate_name},</p>
      <p style="margin: 0 0 12px;">
        Thank you for applying for the <strong>{role_title}</strong> role and for completing our assessments. We won't be moving forward with your application this time.
      </p>
      {score_html}
      <p style="margin: 0 0 4px; font-weight: 600; color: #0f172a;">What went well</p>
      <ul style="margin: 0 0 12px; padding-left: 20px;">{strengths_html}</ul>
      <p style="margin: 0 0 4px; font-weight: 600; color: #0f172a;">Areas to work on</p>
      <ul style="margin: 0; padding-left: 20px;">{growth_html}</ul>
      {note_html}
      <p style="margin: 16px 0 0; color: #475569;">We'll keep your profile on file and encourage you to apply again in the future.</p>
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
    """Dispatches a 6-digit email verification code via Brevo API/SMTP and logs to audit file."""
    name_display = candidate_name.strip() if candidate_name else to_email.split("@")[0]
    # The code stays out of the subject line: subjects are written to the
    # audit log file and to provider dashboards, where it would outlive the
    # 10-minute validity window.
    subject = "Your HireLens email verification code"

    text_body = f"""Hello {name_display},

Your HireLens email verification code is: {otp_code}

Please enter this 6-digit code on the signup screen to verify your email address and activate your candidate account.

This code expires in 10 minutes. If you did not request this verification, you can safely ignore this email.

Best regards,
HireLens Talent Team
"""

    html_body = f"""<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <title>Your HireLens Verification Code</title>
</head>
<body style="margin: 0; padding: 24px; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; background-color: #f8fafc; color: #0f172a;">
  <div style="max-width: 500px; margin: 0 auto; background: #ffffff; border-radius: 14px; border: 1px solid #e2e8f0; padding: 32px; box-shadow: 0 4px 12px rgba(15, 23, 42, 0.05);">
    <div style="margin-bottom: 20px;">
      <span style="font-weight: 800; font-size: 13px; color: #2563eb; letter-spacing: 0.07em; text-transform: uppercase;">HireLens Verification</span>
    </div>
    <h2 style="margin: 0 0 12px; font-size: 22px; font-weight: 700; color: #0f172a;">Confirm your email address</h2>
    <p style="margin: 0 0 20px; font-size: 15px; line-height: 1.5; color: #475569;">
      Hello <strong>{name_display}</strong>, use the 6-digit verification code below to verify your email and activate your candidate account:
    </p>
    <div style="background: #f1f5f9; border: 1px solid #cbd5e1; border-radius: 12px; padding: 20px; text-align: center; margin: 24px 0;">
      <div style="font-size: 12px; font-weight: 600; color: #64748b; letter-spacing: 0.08em; text-transform: uppercase; margin-bottom: 6px;">One-Time Passcode</div>
      <span style="font-family: 'SFMono-Regular', Consolas, 'Liberation Mono', Menlo, monospace; font-size: 34px; font-weight: 800; letter-spacing: 0.35em; color: #0f172a; display: inline-block;">
        {otp_code}
      </span>
    </div>
    <p style="margin: 0 0 16px; font-size: 13.5px; color: #64748b; line-height: 1.5;">
      This code is valid for <strong>10 minutes</strong>. Never share your verification code with anyone.
    </p>
    <hr style="border: none; border-top: 1px solid #e2e8f0; margin: 24px 0;" />
    <p style="margin: 0; font-size: 12px; color: #94a3b8;">
      If you did not attempt to sign up on HireLens, please ignore this email.
    </p>
  </div>
</body>
</html>"""

    sent_live = _send_via_brevo_api(to_email, subject, html_body, text_body)
    status_detail = "Dispatched live email via Brevo API" if sent_live else "Logged to audit dispatch file"

    _log_email_dispatch(
        to_email=to_email,
        subject=subject,
        candidate_name=name_display,
        role_title="Signup Email Verification",
        expires_at="10m",
        status="SENT_LIVE" if sent_live else "LOGGED_LOCAL",
        details=status_detail,
    )
    return True



