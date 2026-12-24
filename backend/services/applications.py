import asyncio
import hashlib
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

# pyrefly: ignore[missing-import]
from fastapi import HTTPException, status

from backend.config import ATS_SHORTLIST_MIN
from backend.core.config import get_settings
from backend.core.logging import get_logger
from backend.db.client import get_supabase
from backend.scoring_config import (
    ROUND3_PASS_MARK,
    classify_ats_band,
    derive_round3_recommendation,
    normalize_round3_status,
    screening_config,
)
from backend.services.proctoring_config import resolve_severity
from backend.services.scoring import get_scoring_service
from backend.services.storage import (
    build_resume_storage_path,
    create_signed_resume_url,
    delete_media_file,
    delete_resume,
    delete_resume_if_present,
    upload_resume,
)
from backend.utils.parser import parse_resume

logger = get_logger(__name__)

ACTIVE_APPLICATION_FILTER = ("deleted_at", "null")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _first(data):
    return data[0] if data else None


# Dashboard list endpoints are polled, and every Supabase round-trip from this
# deployment costs 1-2s. A very short TTL collapses burst reads (navigation +
# focus + poll) into one query without making mutations feel stale.
_LIST_CACHE_TTL_SECONDS = 5.0
_list_cache: dict[tuple, tuple[float, Any]] = {}
_list_cache_lock = threading.Lock()
_hr_attempts_available: bool | None = None


def _cache_get(key: tuple):
    with _list_cache_lock:
        entry = _list_cache.get(key)
        if not entry:
            return None
        stored_at, value = entry
        if time.monotonic() - stored_at > _LIST_CACHE_TTL_SECONDS:
            _list_cache.pop(key, None)
            return None
        return value


def _cache_set(key: tuple, value) -> None:
    with _list_cache_lock:
        _list_cache[key] = (time.monotonic(), value)


def _paginate_items(items: list, page: int = 1, page_size: int = 25) -> dict:
    """Slices a filtered list into a bounded page payload.

    Long candidate pools used to be returned in one response. The page size is
    clamped server-side so a client cannot request the whole table again.
    """
    try:
        page = max(1, int(page))
    except (TypeError, ValueError):
        page = 1
    try:
        page_size = max(1, min(100, int(page_size)))
    except (TypeError, ValueError):
        page_size = 25

    total = len(items)
    total_pages = (total + page_size - 1) // page_size if total else 0
    page = min(page, total_pages) if total_pages else 1
    start = (page - 1) * page_size
    return {
        "items": items[start : start + page_size],
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
    }


def invalidate_application_list_cache() -> None:
    """Drop cached dashboard reads after a write."""
    with _list_cache_lock:
        _list_cache.clear()


def _is_missing_relation_error(exc: BaseException) -> bool:
    code = getattr(exc, "code", None)
    if code == "42P01":
        return True
    text = str(exc).lower()
    return (
        "42p01" in text
        or ("relation" in text and "does not exist" in text)
        or "undefined table" in text
    )


def _fetch_hr_attempts_for_apps(app_ids: list[str]) -> dict:
    """Fetch Round 3 proctoring summaries, tolerating an older schema.

    The hr_attempts table does not exist in every deployment. Only a missing
    relation is sticky: transient network/database failures must not poison
    later reads for the lifetime of the process.
    """
    global _hr_attempts_available
    if not app_ids or _hr_attempts_available is False:
        return {}
    try:
        rows = (
            get_supabase()
            .table("hr_attempts")
            .select("id, application_id, status, proctoring_risk_score, proctoring_severity")
            .in_("application_id", app_ids)
            .execute()
        ).data or []
        _hr_attempts_available = True
        return {row["application_id"]: row for row in rows if row.get("application_id")}
    except Exception as exc:
        if _is_missing_relation_error(exc):
            _hr_attempts_available = False
        return {}


def _float(value):
    if value is None:
        return None
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return None


# The single source of truth for the multi-round composite. Round 1 is the ATS
# evaluation, Round 2 the technical assessment, Round 3 the HR interview.
COMPOSITE_WEIGHTS = {1: 0.20, 2: 0.45, 3: 0.35}
COMPOSITE_BREAKDOWN_KEYS = {
    1: "round_1_ats",
    2: "round_2_tech",
    3: "round_3_hr",
}


def _round_score_for_composite(
    round_row: dict | None,
    application: dict,
    round_number: int,
) -> float | None:
    row = round_row if isinstance(round_row, dict) else {}
    details = row.get("details") or {}
    score = _float(row.get("score"))

    if round_number == 1:
        # Round 1 is the resume/ATS evaluation stored on the application.
        score = score if score is not None else _float(application.get("overall_score"))
    elif round_number == 2:
        if score is None:
            score = _float(details.get("score"))
        if score is None and details.get("total_points"):
            try:
                score = round(
                    (
                        float(details.get("earned_points", 0))
                        / float(details["total_points"])
                    )
                    * 100,
                    1,
                )
            except (TypeError, ValueError, ZeroDivisionError):
                score = None
    elif round_number == 3:
        if score is None:
            score = _float(details.get("overall_score"))
        if score is None:
            score = _float(details.get("score"))

    return score


def compute_composite(
    rounds: list[dict] | None,
    application: dict | None,
) -> dict:
    """Computes the weighted composite without treating missing rounds as zero.

    Only observed rounds contribute to the numerator and denominator. A
    two-round composite is therefore an average over the weights that actually
    exist, and is marked ``provisional`` until Round 3 is present.
    """
    application = application or {}
    round_rows = [row for row in (rounds or []) if isinstance(row, dict)]
    r_map = {
        row.get("round_number"): row
        for row in round_rows
        if isinstance(row.get("round_number"), int)
    }

    scores: dict[int, float | None] = {
        number: _round_score_for_composite(r_map.get(number), application, number)
        for number in COMPOSITE_WEIGHTS
    }

    weight_sum = 0.0
    weighted_acc = 0.0
    rounds_present: list[int] = []
    missing_rounds: list[int] = []
    for number, weight in COMPOSITE_WEIGHTS.items():
        score = scores[number]
        if score is None:
            missing_rounds.append(number)
            continue
        rounds_present.append(number)
        weight_sum += weight
        weighted_acc += score * weight

    composite_score = (
        round(weighted_acc / weight_sum, 1) if weight_sum > 0 else None
    )
    provisional = bool(missing_rounds)

    breakdown = {
        COMPOSITE_BREAKDOWN_KEYS[number]: {
            "score": scores[number],
            "weight_pct": int(COMPOSITE_WEIGHTS[number] * 100),
        }
        for number in COMPOSITE_WEIGHTS
    }

    return {
        "score": composite_score,
        "provisional": provisional,
        "label": "Provisional" if provisional else "Final",
        "rounds_present": rounds_present,
        "missing_rounds": missing_rounds,
        "weight_coverage_pct": int(round(weight_sum * 100)),
        "breakdown": breakdown,
    }


ROUND3_REVIEW_SEVERITIES = {"HIGH", "CRITICAL"}
_ROUND3_COMPLETED_STATUSES = {"Completed", "Under Review", "Passed", "Failed"}


def _round3_row_completed(round_row: dict | None) -> bool:
    if not isinstance(round_row, dict):
        return False
    details = round_row.get("details") or {}
    return bool(
        round_row.get("completed_at")
        or details.get("completed_at")
        or round_row.get("round_status") in _ROUND3_COMPLETED_STATUSES
        or details.get("round_status") in _ROUND3_COMPLETED_STATUSES
    )


def _round3_row_score(round_row: dict | None) -> float | None:
    if not isinstance(round_row, dict):
        return None
    details = round_row.get("details") or {}
    score = _float(round_row.get("score"))
    if score is None:
        score = _float(details.get("overall_score"))
    if score is None:
        score = _float(details.get("score"))
    return score


def _round3_row_risk(round_row: dict | None) -> tuple[float | None, str]:
    if not isinstance(round_row, dict):
        return None, ""
    details = round_row.get("details") or {}
    proctoring = details.get("proctoring") or {}
    risk = _float(proctoring.get("risk_score"))
    if risk is None:
        risk = _float(details.get("proctoring_risk_score"))
    severity = str(
        proctoring.get("severity") or details.get("proctoring_severity") or ""
    ).upper()
    if risk is not None:
        derived = resolve_severity(int(max(0, min(100, risk))))
        if derived in ROUND3_REVIEW_SEVERITIES:
            severity = derived
    return risk, severity


def _round3_has_injection_flag(round_row: dict | None) -> bool:
    details = (round_row or {}).get("details") or {}
    reasons = details.get("review_reasons")
    if isinstance(reasons, list) and any(
        str(r or "").strip().lower() == "injection_attempt" for r in reasons
    ):
        return True
    answers = details.get("answers")
    if isinstance(answers, dict):
        for ans in answers.values():
            if not isinstance(ans, dict) or ans.get("is_practice"):
                continue
            if str(ans.get("question_category") or "").lower() == "practice":
                continue
            if bool(ans.get("injection_attempt")):
                return True
    return False


def _round3_offer_override_required(round_row: dict | None) -> bool:
    """True when the Round 3 result needs a written offer override."""
    details = (round_row or {}).get("details") or {}
    score = _round3_row_score(round_row)
    _risk, severity = _round3_row_risk(round_row)
    decision = str(details.get("final_decision") or "").strip()
    return (
        score is None
        or score < ROUND3_PASS_MARK
        or severity in ROUND3_REVIEW_SEVERITIES
        or decision == "Failed"
        or _round3_has_injection_flag(round_row)
    )


def _round3_offer_gate_reason(
    round_row: dict | None,
    override_reason: str | None,
) -> str | None:
    """Returns a blocking message when an offer needs more than completion.

    Round 3 completion is mandatory. A failing or missing score, a recorded
    Failed decision, HIGH/CRITICAL proctoring risk, and spoken prompt-injection
    flags are allowed only with a written override reason.
    """
    if not _round3_row_completed(round_row):
        return "An offer cannot be extended until the Round 3 HR interview is complete."

    if _round3_offer_override_required(round_row) and not str(override_reason or "").strip():
        return (
            "A written override reason is required when the Round 3 score is "
            "failing or missing, the recruiter recorded a Failed decision, "
            "a spoken prompt-injection flag is present, or proctoring risk is HIGH/CRITICAL."
        )
    return None


def _round3_decision_payload(
    decision: str,
    recruiter: dict,
    reason: str | None,
    override_reason: str | None,
    *,
    now_str: str,
) -> dict:
    details = {
        "final_decision": decision,
        "finalized_by": recruiter.get("email") or recruiter.get("user_id") or "Recruiter",
        "finalized_at": now_str,
        "decision_reason": (reason or "").strip(),
        "round_status": decision,
    }
    override = (override_reason or "").strip()
    if override:
        details["recruiter_override_reason"] = override
    return details


def _write_round3_decision(
    application_id: str,
    round_row: dict,
    decision: str,
    recruiter: dict,
    reason: str | None = None,
    override_reason: str | None = None,
) -> dict:
    """Writes a recruiter decision into the Round 3 row and its attempt."""
    now_str = _now()
    details = dict(round_row.get("details") or {})
    details.update(
        _round3_decision_payload(
            decision,
            recruiter,
            reason,
            override_reason,
            now_str=now_str,
        )
    )
    get_supabase().table("application_rounds").update(
        {
            "round_status": decision,
            "details": details,
        }
    ).eq("application_id", application_id).eq("round_number", 3).execute()

    # The optional table is the canonical attempt record once migration 004 is
    # applied. Preserve the same decision there when it exists.
    try:
        get_supabase().table("hr_attempts").update(
            {
                "recruiter_override": {
                    "decision": decision,
                    "reason": (reason or "").strip(),
                    "override_reason": (override_reason or "").strip(),
                    "finalized_by": details["finalized_by"],
                    "finalized_at": now_str,
                }
            }
        ).eq("application_id", application_id).execute()
    except Exception as attempt_err:
        logger.debug("Could not write recruiter decision to hr_attempts: %s", attempt_err)

    return details


def record_round3_decision(
    application_id: str,
    recruiter: dict,
    decision: str,
    reason: str | None = None,
    override_reason: str | None = None,
) -> dict:
    """Records a recruiter-only Round 3 Passed/Failed decision.

    A passing decision on a failing/missing score or HIGH/CRITICAL risk needs a
    written override. The reason accepted here is the same reason stored on the
    Round 3 row and the eventual offer gate.
    """
    normalized = str(decision or "").strip().title()
    if normalized not in {"Passed", "Failed"}:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Round 3 decision must be 'Passed' or 'Failed'.",
        )

    fetch_application(application_id)
    rounds = _fetch_rounds(application_id)
    round_row = next(
        (row for row in rounds if isinstance(row, dict) and row.get("round_number") == 3),
        None,
    )
    if not _round3_row_completed(round_row):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A decision can only be recorded after the Round 3 interview is complete.",
        )

    override = (override_reason or "").strip()
    if normalized == "Passed" and _round3_offer_override_required(round_row):
        override = override or (reason or "").strip()
        if not override:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    "A written override reason is required when the Round 3 "
                    "score is failing or missing, or proctoring risk is "
                    "HIGH/CRITICAL."
                ),
            )

    details = _write_round3_decision(
        application_id,
        round_row,
        normalized,
        recruiter,
        reason=reason,
        override_reason=override or None,
    )

    try:
        get_supabase().table("application_events").insert(
            {
                "application_id": application_id,
                "actor_id": recruiter.get("user_id"),
                "action": "round3_decision_recorded",
                "to_status": normalized,
                "metadata": {
                    "decision": normalized,
                    "reason": (reason or "").strip(),
                    "override_reason": (override or "").strip(),
                },
            }
        ).execute()
    except Exception as event_err:
        logger.warning("Could not record Round 3 decision event for %s: %s", application_id, event_err)

    invalidate_application_list_cache()
    return {
        "id": application_id,
        "final_decision": normalized,
        "round_status": normalized,
        "finalized_by": details["finalized_by"],
        "finalized_at": details["finalized_at"],
    }


def _normalize_round3_row(round_row: dict) -> dict:
    """Applies the current Round 3 pass policy to a stored round row.

    Existing rows can predate a threshold change or carry a legacy
    "In Progress" status because an older database constraint rejected
    "Under Review". Normalizing at read time keeps every surface consistent
    without rewriting historical rows.
    """
    if not isinstance(round_row, dict) or round_row.get("round_number") != 3:
        return round_row

    cleaned = dict(round_row)
    details = dict(cleaned.get("details") or {})
    score = _float(cleaned.get("score"))
    if score is None:
        score = _float(details.get("score"))

    completed = bool(
        cleaned.get("completed_at")
        or details.get("completed_at")
    )
    stored_status = details.get("round_status") or cleaned.get("round_status")
    if stored_status in {"Completed", "Under Review", "Passed", "Failed"}:
        completed = True
    normalized_status = normalize_round3_status(
        score,
        completed,
        stored_status,
        final_decision=details.get("final_decision"),
    )
    cleaned["round_status"] = normalized_status
    # Keep the nested status consistent for recruiters because the UI reads
    # details.first in several places. This is response normalization only; the
    # stored row is not rewritten.
    if "round_status" in details or completed:
        details["round_status"] = normalized_status
    # A round row with no start marker, no answers and no result was never
    # attended. Older telemetry writes could create such a Round 3 row as
    # "In Progress" for candidates who only ever took Round 2.
    if (
        cleaned.get("round_status") == "In Progress"
        and score is None
        and not completed
        and not (cleaned.get("started_at") or details.get("started_at"))
        and not details.get("answers")
    ):
        cleaned["round_status"] = "Pending"
    cleaned["pass_mark"] = ROUND3_PASS_MARK

    if completed:
        details["ai_recommendation"] = derive_round3_recommendation(
            score, details.get("answers")
        )
    details["pass_mark"] = ROUND3_PASS_MARK
    cleaned["details"] = details
    return cleaned


ROUND_TERMINAL_STATUSES = {"Passed", "Failed", "Completed", "Under Review"}


def _round_has_activity(round_row) -> bool:
    """True once a round row holds any real candidate/recruiter activity."""
    if not isinstance(round_row, dict):
        return False
    details = round_row.get("details") or {}
    return bool(
        round_row.get("completed_at")
        or details.get("completed_at")
        or round_row.get("score") is not None
        or details.get("score") is not None
        or round_row.get("round_status") in ROUND_TERMINAL_STATUSES
        or details.get("round_status") in ROUND_TERMINAL_STATUSES
        or details.get("started_at")
    )


def _normalize_round_sequence(rounds: list[dict], application: dict | None = None) -> list[dict]:
    """Marks earlier rounds cleared once the candidate progressed past them.

    Round rows are written incrementally, so a candidate who was promoted can
    still carry a stale "Pending" (Round 1) or "Under Review" (Round 2) status
    in the timeline even though a later round already ran. Progression is
    authoritative: a candidate only reaches a round after clearing it (or after
    an explicit recruiter promotion), so the earlier round is shown as Passed.
    A Failed status is always preserved.
    """
    rows = [row for row in (rounds or []) if isinstance(row, dict)]
    by_number = {row.get("round_number"): row for row in rows}

    def _mark_passed(
        round_number: int,
        progressed: bool,
        *,
        normalize_decision: bool = False,
    ) -> None:
        row = by_number.get(round_number)
        if not row or not progressed:
            return
        details = dict(row.get("details") or {})
        stored = details.get("round_status") or row.get("round_status")
        if stored == "Failed":
            return
        if stored != "Passed":
            row["round_status"] = "Passed"
            if "round_status" in details:
                details["round_status"] = "Passed"
        if normalize_decision:
            # Reaching Round 3 is authoritative: clear the stale auto-review
            # flags that used to leave a promoted candidate shown as "Under
            # Review" after the recruiter override.
            details["final_decision"] = details.get("final_decision") or "Passed"
            details["passed"] = True
            details["review_needed"] = False
            details["in_progress"] = False
            details["db_round_status"] = "Passed"
            label = str(details.get("decision_label") or "")
            if not label or any(
                word in label.lower()
                for word in ("review", "held", "progress", "pending")
            ):
                details["decision_label"] = "Passed (Recruiter Review)"
        row["details"] = details

    r2_row = by_number.get(2)
    r3_row = by_number.get(3)

    # The application's stage is authoritative when available: a candidate who
    # was sent back to Round 2 (reconduct) must not inherit a stale Round 3 row.
    current_round = None
    stage = None
    if isinstance(application, dict):
        try:
            current_round = int(application.get("current_round_number") or 0) or None
        except (TypeError, ValueError):
            current_round = None
        stage = application.get("current_stage")

    reached_round_2 = bool(current_round and current_round >= 2) or stage in {
        "Technical Quiz",
        "Interview",
        "Offer",
        "Closed",
    }
    reached_round_3 = bool(current_round and current_round >= 3) or stage in {
        "Interview",
        "Offer",
    }

    if current_round is None and stage is None:
        # No stage context: fall back to row evidence.
        reached_round_2 = bool(r2_row) and _round_has_activity(r2_row)
        reached_round_3 = bool(r3_row)

    # Drop a Round 3 row that only exists because telemetry was misrouted
    # (no start marker, no answers, no score) while the application never
    # reached the interview. Real promoted placeholders keep their note and
    # are protected by the stage check above.
    if r3_row and not reached_round_3 and not _round_has_activity(r3_row):
        rows = [row for row in rows if row.get("round_number") != 3]
        by_number.pop(3, None)

    # Reaching Round 2 means screening was cleared.
    _mark_passed(1, reached_round_2)
    # A Round 3 row (even a Pending placeholder created on promotion) means the
    # candidate was cleared through or explicitly promoted past Round 2.
    _mark_passed(2, reached_round_3, normalize_decision=True)
    return rows


def fetch_role(role_id: str) -> dict:
    result = (
        get_supabase()
        .table("job_roles")
        .select("*")
        .eq("id", role_id)
        .eq("is_active", True)
        .limit(1)
        .execute()
    )
    role = _first(result.data)
    if not role:
        raise HTTPException(status_code=404, detail="Job role not found.")
    return role


def list_job_roles() -> list[dict]:
    result = (
        get_supabase()
        .table("job_roles")
        .select(
            "id, slug, title, description, skills_required, "
            "min_experience, education_required"
        )
        .eq("is_active", True)
        .order("title")
        .execute()
    )
    return result.data or []


def fetch_application(application_id: str, include_deleted: bool = False) -> dict:
    query = get_supabase().table("applications").select("*").eq("id", application_id)
    if not include_deleted:
        query = query.is_(*ACTIVE_APPLICATION_FILTER)
    result = query.limit(1).execute()
    application = _first(result.data)
    if not application:
        raise HTTPException(status_code=404, detail="Application not found.")
    return application


def _fetch_analysis(application_id: str) -> dict | None:
    result = (
        get_supabase()
        .table("resume_analyses")
        .select("*")
        .eq("application_id", application_id)
        .limit(1)
        .execute()
    )
    return _first(result.data)


def _fetch_resume(application_id: str) -> dict | None:
    result = (
        get_supabase()
        .table("resumes")
        .select("*")
        .eq("application_id", application_id)
        .limit(1)
        .execute()
    )
    return _first(result.data)


def _fetch_rounds(application_id: str) -> list[dict]:
    result = (
        get_supabase()
        .table("application_rounds")
        .select("*")
        .eq("application_id", application_id)
        .order("round_number")
        .execute()
    )
    return result.data or []


def _fetch_events(application_id: str) -> list[dict]:
    result = (
        get_supabase()
        .table("application_events")
        .select("*")
        .eq("application_id", application_id)
        .order("created_at", desc=True)
        .limit(50)
        .execute()
    )
    return result.data or []


def _fetch_notes(application_id: str) -> list[dict]:
    result = (
        get_supabase()
        .table("recruiter_notes")
        .select("*")
        .eq("application_id", application_id)
        .order("created_at", desc=True)
        .execute()
    )
    notes = result.data or []
    recruiter_ids = sorted({note["recruiter_id"] for note in notes if note.get("recruiter_id")})
    names: dict[str, str] = {}
    if recruiter_ids:
        profiles = (
            get_supabase()
            .table("profiles")
            .select("id, full_name, email")
            .in_("id", recruiter_ids)
            .execute()
        )
        names = {
            row["id"]: row.get("full_name") or row.get("email") or "Recruiter"
            for row in (profiles.data or [])
        }
    for note in notes:
        note["recruiter_name"] = names.get(note.get("recruiter_id"), "Recruiter")
    return notes


def _fetch_profile(user_id: str | None) -> dict | None:
    if not user_id:
        return None
    result = (
        get_supabase()
        .table("profiles")
        .select("id, email, full_name, role, is_active")
        .eq("id", user_id)
        .limit(1)
        .execute()
    )
    return _first(result.data)


def _sanitize_analysis(analysis: dict | None) -> dict | None:
    if not analysis:
        return None
    cleaned = dict(analysis)
    cleaned.pop("raw_ai", None)
    cleaned.pop("rule_feedback", None)
    for key in (
        "ats_score",
        "ai_score",
        "skills_score",
        "experience_score",
        "education_score",
        "projects_score",
        "presentation_score",
    ):
        cleaned[key] = _float(cleaned.get(key))
    return cleaned


def _sanitize_round_for_candidate(round_row: dict) -> dict:
    """Strips answer keys, hidden tests, and internal grading data.

    Round 2 details intentionally retain `questions` and `solutions` so the
    locked package can be audited and resumed server-side. Those fields must
    never be returned to a candidate.
    """
    cleaned = _normalize_round3_row(round_row)
    details = dict(cleaned.get("details") or {})
    has_round2_package = bool(details.get("questions") and details.get("solutions"))
    details.pop("solutions", None)
    details.pop("questions", None)

    if cleaned.get("round_number") == 2:
        if has_round2_package and not details.get("generation_status"):
            details["generation_status"] = "ready"
        details["is_ready"] = bool(
            has_round2_package and details.get("generation_status") == "ready"
        )

    # Normalize display status if DB column stored 'In Progress' for completed review band
    r_status = details.get("round_status") or cleaned.get("round_status")
    if r_status == "In Progress" and (cleaned.get("completed_at") or cleaned.get("score") is not None):
        cleaned["round_status"] = "Under Review"
    elif r_status:
        cleaned["round_status"] = r_status

    breakdown = details.get("breakdown")
    if isinstance(breakdown, list):
        safe_breakdown = []
        for item in breakdown:
            if not isinstance(item, dict):
                continue
            safe_breakdown.append({
                key: value
                for key, value in item.items()
                if key not in {"correct_index", "explanation", "hidden_test_cases", "test_cases"}
            })
        details["breakdown"] = safe_breakdown

    cleaned["details"] = details
    cleaned.pop("solutions", None)
    cleaned.pop("questions", None)
    return cleaned


def _sanitize_hr_attempt_for_candidate(attempt: dict | None) -> dict | None:
    if not attempt:
        return None
    cleaned = dict(attempt)
    for key in ("recruiter_override", "recruiter_notes", "integrity_score"):
        cleaned.pop(key, None)
    return cleaned


def _candidate_visible_hr_attempt(attempt: dict | None) -> dict | None:
    """Hides terminal stale attempts from the candidate detail payload.

    The candidate interview page must resolve its session through /start. An
    abandoned or disqualified row is historical state, not an active session;
    exposing its id caused the page to reuse it and receive 409s on every
    answer. Recruiters still receive the full attempt history.
    """
    if attempt and str(attempt.get("status") or "") in {"abandoned", "disqualified"}:
        return None
    return _sanitize_hr_attempt_for_candidate(attempt)


_CANDIDATE_SAFE_EVENT_METADATA_KEYS = {"reason", "stage", "note", "message"}


def _sanitize_event_for_candidate(event: dict) -> dict:
    """Keeps candidate-relevant event context without internal scoring data.

    Metadata is allow-listed. Legacy non-object values cannot be filtered, so
    they are dropped rather than passed through.
    """
    cleaned = dict(event)
    metadata = cleaned.get("metadata")
    if isinstance(metadata, dict):
        cleaned["metadata"] = {
            key: value
            for key, value in metadata.items()
            if key in _CANDIDATE_SAFE_EVENT_METADATA_KEYS
        }
    else:
        cleaned.pop("metadata", None)
    return cleaned


def _application_summary(application: dict, role: dict | None, analysis: dict | None, rounds: list[dict] | None = None) -> dict:
    overall_score = _float(application.get("overall_score"))
    rounds = _normalize_round_sequence(
        [_normalize_round3_row(row) for row in (rounds or []) if isinstance(row, dict)],
        application,
    )

    # The composite is computed in one place so every surface agrees and a
    # missing round is excluded rather than scored as zero.
    composite = compute_composite(rounds, application)

    return {
        "id": application["id"],
        "job_role_id": application["job_role_id"],
        "role_title": (role or {}).get("title", "Unknown role"),
        "role_slug": (role or {}).get("slug"),
        "decision_status": application["decision_status"],
        "current_stage": application["current_stage"],
        "current_round_number": application["current_round_number"],
        "overall_score": overall_score,
        "composite_score": composite["score"],
        "composite_provisional": composite["provisional"],
        "composite_label": composite["label"],
        "composite_rounds_present": composite["rounds_present"],
        "composite_missing_rounds": composite["missing_rounds"],
        "composite_weight_coverage_pct": composite["weight_coverage_pct"],
        "composite_breakdown": composite["breakdown"],
        "ai_score": None,
        "ats_band": classify_ats_band(overall_score),
        "recommendation": (analysis or {}).get("recommendation"),
        # Summaries are candidate-facing on the dashboard. Never include the
        # locked assessment package or answer keys, even inside nested rounds.
        "rounds": [_sanitize_round_for_candidate(row) for row in rounds],
        "created_at": application["created_at"],
        "updated_at": application["updated_at"],
    }


def list_candidate_applications(candidate_id: str) -> list[dict]:
    cache_key = ("candidate", candidate_id)
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    # One embedded select replaces the previous four sequential round-trips
    # (applications -> roles -> analyses -> rounds).
    result = (
        get_supabase()
        .table("applications")
        .select(
            "*,"
            "job_roles(id,title,slug),"
            "resume_analyses(application_id,recommendation,ats_score,ai_score),"
            "application_rounds(application_id,round_number,round_type,round_status,score,pass_mark,details,completed_at)"
        )
        .eq("candidate_id", candidate_id)
        .is_(*ACTIVE_APPLICATION_FILTER)
        .order("created_at", desc=True)
        .execute()
    )
    applications = result.data or []

    items = []
    for app in applications:
        role = app.get("job_roles") if isinstance(app.get("job_roles"), dict) else None
        analysis = app.get("resume_analyses") if isinstance(app.get("resume_analyses"), dict) else None
        rounds = app.get("application_rounds") or []
        if isinstance(rounds, dict):
            rounds = [rounds]
        rounds = sorted(
            [row for row in rounds if isinstance(row, dict)],
            key=lambda row: row.get("round_number") or 0,
        )
        items.append(_application_summary(app, role, analysis, rounds))

    _cache_set(cache_key, items)
    return items


def _is_owner(application: dict, user: dict) -> bool:
    return application.get("candidate_id") == user.get("user_id")


def get_application_detail(application_id: str, user: dict, recruiter_view: bool = False) -> dict:
    # Optimized Single Relational Join to eliminate cross-network round-trip latency
    app_data = None
    try:
        query = (
            get_supabase()
            .table("applications")
            .select("""
                *,
                job_roles (*),
                resumes (*),
                resume_analyses (*),
                application_rounds (*),
                application_events (*)
            """)
            .eq("id", application_id)
            .is_(*ACTIVE_APPLICATION_FILTER)
            .limit(1)
            .execute()
        )
        app_data = _first(query.data)
    except Exception as exc:
        logger.warning("Fast relational join failed (%s), falling back to individual queries", exc)
        app_data = None

    if app_data:
        application = app_data
        role = app_data.get("job_roles")
        analysis_raw = app_data.get("resume_analyses")
        # In PostgREST 1-to-1 relationships can return a single dict or a 1-element list
        if isinstance(analysis_raw, list):
            analysis_raw = _first(analysis_raw)
        resume_raw = app_data.get("resumes")
        if isinstance(resume_raw, list):
            resume_raw = _first(resume_raw)
        resume = resume_raw
        rounds = app_data.get("application_rounds") or []
        events = app_data.get("application_events") or []
        rounds = sorted(rounds, key=lambda r: r.get("round_number", 0))
        events = sorted(events, key=lambda e: e.get("created_at", ""), reverse=True)
    else:
        application = fetch_application(application_id)
        role = None
        if application.get("job_role_id"):
            try:
                role = fetch_role(application["job_role_id"])
            except HTTPException:
                role = None
        analysis_raw = _fetch_analysis(application_id)
        resume = _fetch_resume(application_id)
        rounds = _fetch_rounds(application_id)
        events = _fetch_events(application_id)

    rounds = _normalize_round_sequence(
        [_normalize_round3_row(row) for row in rounds if isinstance(row, dict)],
        application,
    )

    if not recruiter_view and not _is_owner(application, user):
        raise HTTPException(status_code=403, detail="You cannot view this application.")

    analysis = _sanitize_analysis(analysis_raw)

    # Baseline synthesis fallback: if resume_analyses row is missing but overall_score exists,
    # generate a baseline report so the candidate and recruiter report cards load smoothly.
    if not analysis and application.get("overall_score") is not None:
        try:
            score = float(application["overall_score"])
        except (ValueError, TypeError):
            score = 70.0
        band = classify_ats_band(score)
        role_title = (role or {}).get("title", "the role")
        analysis = {
            "application_id": application_id,
            "is_baseline": True,
            "ats_score": score,
            "ai_score": None,
            "skills_score": score,
            "experience_score": score,
            "education_score": score,
            "projects_score": score,
            "presentation_score": score,
            "matched_skills": (role or {}).get("skills_required") or [],
            "missing_skills": [],
            "strengths": [
                f"Evaluated ATS score of {round(score)}/100 matches qualification baseline.",
                f"Candidate profile aligns with {role_title} requirements.",
            ],
            "weaknesses": [
                "Detailed parameter breakdown was synthesized from primary evaluation record."
            ],
            "improvements": [
                "Keep hands-on technical projects and measurable impact prominently highlighted."
            ],
            "candidate_feedback": {
                "summary": f"Resume evaluated with an ATS score of {round(score)}/100 ({band or 'In Review'}).",
                "top_strengths": [
                    f"Overall ATS score of {round(score)}/100 aligns with {role_title} expectations."
                ],
                "biggest_gaps": [],
                "missing_skills": [],
                "improvements": [
                    "Highlight quantifiable achievements and direct technical competencies."
                ],
            },
            "recommendation": band or "In Review",
            "recommendation_reasoning": f"Application recorded ATS score of {round(score)}/100 ({band or 'In Review'}).",
            "final_report": None,
            "ai_succeeded": False,
            "ai_model": "Rules engine baseline",
        }

    if not app_data:
        resume = _fetch_resume(application_id)
        rounds = _fetch_rounds(application_id)
        events = _fetch_events(application_id)

    candidate_rounds = rounds if recruiter_view else [
        _sanitize_round_for_candidate(row) for row in rounds if isinstance(row, dict)
    ]
    candidate_events = events if recruiter_view else [
        _sanitize_event_for_candidate(row) for row in events if isinstance(row, dict)
    ]

    detail = {
        "application": _application_summary(application, role, analysis, rounds),
        "job": role,
        "resume": {
            "original_filename": resume.get("original_filename") if resume else None,
            "size_bytes": resume.get("size_bytes") if resume else None,
            "uploaded_at": resume.get("uploaded_at") if resume else None,
        },
        "analysis": analysis,
        "rounds": candidate_rounds,
        "events": candidate_events,
        "screening": screening_config(),
    }

    if recruiter_view:
        detail["candidate"] = _fetch_profile(application.get("candidate_id"))
        detail["notes"] = _fetch_notes(application_id)

    try:
        hr_att_rows = (
            get_supabase()
            .table("hr_attempts")
            .select("*")
            .eq("application_id", application_id)
            .order("created_at", desc=True)
            .limit(1)
            .execute()
        ).data or []
        hr_attempt = hr_att_rows[0] if hr_att_rows else None
        detail["hr_attempt"] = hr_attempt if recruiter_view else _candidate_visible_hr_attempt(hr_attempt)
    except Exception:
        detail["hr_attempt"] = None

    return detail


def _is_duplicate_application_error(exc: BaseException) -> bool:
    """True when Postgres rejected an insert on the active-application index.

    ``sql/005`` adds a partial unique index on ``(candidate_id, job_role_id)``
    so two simultaneous submissions cannot both create an application. The
    pre-insert check handles the ordinary case; this handles the race, where
    the loser must be told it already applied instead of getting a 502.
    """
    code = str(getattr(exc, "code", "") or "")
    if code == "23505":
        return True
    text = " ".join(
        str(part)
        for part in (exc, getattr(exc, "message", ""), getattr(exc, "args", ""))
    ).lower()
    return (
        "23505" in text
        or "duplicate key value violates unique constraint" in text
        or "idx_active_app_candidate_role" in text
    )


def _reapply_cooldown_days() -> int:
    try:
        return max(0, int(getattr(get_settings(), "reapply_cooldown_days", 90) or 0))
    except (TypeError, ValueError):
        return 90


def _parse_iso_utc(raw: object) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _record_application_cooldown(candidate_id: str, job_role_id: str, reason: str) -> None:
    """Records a per-role re-apply cooldown so withdraw/delete cannot reset eligibility."""
    days = _reapply_cooldown_days()
    if days <= 0 or not candidate_id or not job_role_id:
        return
    now_dt = datetime.now(timezone.utc)
    cooldown_until = (now_dt + timedelta(days=days)).isoformat()
    try:
        get_supabase().table("application_cooldowns").insert(
            {
                "candidate_id": candidate_id,
                "job_role_id": job_role_id,
                "reason": reason,
                "cooldown_until": cooldown_until,
                "created_at": now_dt.isoformat(),
            }
        ).execute()
    except Exception as exc:
        logger.warning(
            "Could not record application cooldown for candidate=%s role=%s: %s",
            candidate_id,
            job_role_id,
            exc,
        )


def _clear_application_cooldown(candidate_id: str, job_role_id: str) -> None:
    """Clears cooldown entries on explicit admin reset."""
    if not candidate_id or not job_role_id:
        return
    try:
        (
            get_supabase()
            .table("application_cooldowns")
            .delete()
            .eq("candidate_id", candidate_id)
            .eq("job_role_id", job_role_id)
            .execute()
        )
    except Exception as exc:
        logger.debug(
            "Could not clear application cooldown for candidate=%s role=%s: %s",
            candidate_id,
            job_role_id,
            exc,
        )


def _enforce_reapply_cooldown(candidate_id: str, job_role_id: str) -> None:
    """Blocks re-applying to the same role while inside the cooldown window."""
    days = _reapply_cooldown_days()
    if days <= 0 or not candidate_id or not job_role_id:
        return
    now_dt = datetime.now(timezone.utc)
    sb = get_supabase()

    # 1. Dedicated cooldown ledger (catches candidate-deleted applications).
    try:
        cd_rows = (
            sb.table("application_cooldowns")
            .select("cooldown_until, reason")
            .eq("candidate_id", candidate_id)
            .eq("job_role_id", job_role_id)
            .gt("cooldown_until", now_dt.isoformat())
            .order("cooldown_until", desc=True)
            .limit(1)
            .execute()
        ).data or []
    except Exception as exc:
        logger.debug("Cooldown ledger lookup skipped: %s", exc)
        cd_rows = []

    if cd_rows and isinstance(cd_rows[0], dict):
        until_dt = _parse_iso_utc(cd_rows[0].get("cooldown_until"))
        if until_dt and until_dt > now_dt:
            until_label = until_dt.strftime("%Y-%m-%d")
            raise HTTPException(
                status_code=409,
                detail=(
                    f"You recently withdrew or deleted an application for this role. "
                    f"You can re-apply after {until_label} ({days}-day cooldown)."
                ),
            )

    # 2. Existing Withdrawn / Rejected application rows (fallback even without migration 019).
    cutoff_dt = now_dt - timedelta(days=days)
    try:
        prior_rows = (
            sb.table("applications")
            .select("decision_status, withdrawn_at, updated_at, created_at")
            .eq("candidate_id", candidate_id)
            .eq("job_role_id", job_role_id)
            .in_("decision_status", ["Withdrawn", "Rejected"])
            .order("created_at", desc=True)
            .limit(5)
            .execute()
        ).data or []
    except Exception as exc:
        logger.debug("Prior withdrawn/rejected cooldown check skipped: %s", exc)
        prior_rows = []

    for row in prior_rows:
        if not isinstance(row, dict):
            continue
        status_label = str(row.get("decision_status") or "").strip().lower()
        anchor_raw = (
            row.get("withdrawn_at")
            if status_label == "withdrawn"
            else None
        ) or row.get("updated_at") or row.get("created_at")
        anchor_dt = _parse_iso_utc(anchor_raw)
        if anchor_dt and anchor_dt > cutoff_dt:
            until_label = (anchor_dt + timedelta(days=days)).strftime("%Y-%m-%d")
            raise HTTPException(
                status_code=409,
                detail=(
                    f"You have a recent {status_label or 'closed'} application for this role. "
                    f"You can re-apply after {until_label} ({days}-day cooldown)."
                ),
            )


async def create_application(
    candidate: dict,
    role_id: str,
    filename: str,
    file_bytes: bytes,
    content_type: str,
) -> dict:
    role = await asyncio.to_thread(fetch_role, role_id)
    try:
        text = await asyncio.wait_for(
            asyncio.to_thread(parse_resume, file_bytes, filename),
            timeout=15.0,
        )
    except asyncio.TimeoutError as exc:
        raise HTTPException(
            status_code=422,
            detail="Resume parsing timed out. Please upload a simpler PDF, DOCX, or TXT file.",
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if len(text.strip()) < 20:
        raise HTTPException(
            status_code=422,
            detail=(
                "We could not extract readable text from this resume. "
                "It may be scanned or image-based. Please upload a text-based PDF, DOCX, or TXT file."
            ),
        )

    def _check_existing_and_insert() -> tuple[str, str, dict]:
        existing = (
            get_supabase()
            .table("applications")
            .select("id, decision_status, current_stage")
            .eq("candidate_id", candidate["user_id"])
            .eq("job_role_id", role_id)
            .is_("deleted_at", "null")
            .neq("decision_status", "Withdrawn")
            .limit(1)
            .execute()
        )
        if existing.data:
            raise HTTPException(
                status_code=409,
                detail="You already have an active application for this role.",
            )

        _enforce_reapply_cooldown(candidate["user_id"], role_id)

        app_id = str(uuid.uuid4())
        logger.info(
            "Application %s upload: role=%s file=%s size=%s chars=%s",
            app_id,
            role["slug"],
            filename,
            len(file_bytes),
            len(text),
        )
        uploaded_at = datetime.now(timezone.utc)
        spath = build_resume_storage_path(
            candidate["user_id"],
            app_id,
            candidate.get("full_name"),
            filename,
            uploaded_at,
        )
        sha256 = hashlib.sha256(file_bytes).hexdigest()

        try:
            inserted = (
                get_supabase()
                .table("applications")
                .insert(
                    {
                        "id": app_id,
                        "candidate_id": candidate["user_id"],
                        "job_role_id": role_id,
                        "decision_status": "Submitted",
                        "current_stage": "ATS",
                        "current_round_number": 1,
                    }
                )
                .execute()
            )
        except Exception as exc:
            if _is_duplicate_application_error(exc):
                logger.info(
                    "Duplicate application blocked by the unique index for candidate %s role %s",
                    candidate["user_id"],
                    role_id,
                )
                raise HTTPException(
                    status_code=409,
                    detail="You already have an active application for this role.",
                ) from exc
            raise
        app_row = _first(inserted.data)
        try:
            upload_resume(spath, file_bytes, content_type)
            get_supabase().table("resumes").insert(
                {
                    "application_id": app_id,
                    "storage_path": spath,
                    "original_filename": filename,
                    "mime_type": content_type,
                    "size_bytes": len(file_bytes),
                    "sha256": sha256,
                    "uploaded_at": uploaded_at.isoformat(),
                }
            ).execute()

            get_supabase().table("application_events").insert(
                {
                    "application_id": app_id,
                    "actor_id": candidate["user_id"],
                    "action": "application_submitted",
                    "to_status": "Submitted",
                    "metadata": {"filename": filename, "role": role["title"]},
                }
            ).execute()
        except Exception as inner_exc:
            if app_row:
                _cleanup_application(app_id, spath)
            if isinstance(inner_exc, HTTPException):
                raise
            logger.exception("Application creation failed for candidate %s", candidate["user_id"])
            raise HTTPException(
                status_code=502,
                detail="We could not process this application. Please try again.",
            ) from inner_exc
        return app_id, spath, app_row

    application_id, storage_path, application = await asyncio.to_thread(
        _check_existing_and_insert
    )

    try:
        scores = await run_analysis(
            application_id=application_id,
            text=text,
            role=role,
            filename=filename,
            required_skills=role.get("skills_required") or [],
            actor_id=candidate["user_id"],
        )
        invalidate_application_list_cache()
        return {
            "id": application_id,
            "decision_status": scores["decision_status"],
            "current_stage": scores["current_stage"],
            "overall_score": scores["ats_score"],
            "ai_score": None,
            "ats_band": scores["ats_band"],
        }
    except HTTPException:
        if application:
            await asyncio.to_thread(_cleanup_application, application_id, storage_path)
        raise
    except asyncio.CancelledError:
        logger.warning("Application creation cancelled for candidate %s, cleaning up", candidate["user_id"])
        if application:
            await asyncio.to_thread(_cleanup_application, application_id, storage_path)
        raise
    except Exception as exc:
        logger.exception("Application creation failed for candidate %s", candidate["user_id"])
        if application:
            await asyncio.to_thread(_cleanup_application, application_id, storage_path)
        raise HTTPException(
            status_code=502,
            detail="We could not process this application. Please try again.",
        ) from exc


def _cleanup_application(application_id: str, storage_path: str = "") -> None:
    if not storage_path:
        try:
            resume_record = _fetch_resume(application_id)
            if resume_record and resume_record.get("storage_path"):
                storage_path = resume_record["storage_path"]
        except Exception:
            pass
    if storage_path:
        delete_resume(storage_path)
    try:
        get_supabase().table("applications").delete().eq("id", application_id).execute()
    except Exception:
        logger.warning("Could not roll back application %s", application_id, exc_info=True)


async def run_analysis(
    application_id: str,
    text: str,
    role: dict,
    filename: str,
    required_skills: list[str],
    actor_id: str | None = None,
) -> dict:
    started = time.perf_counter()
    current = fetch_application(application_id)
    candidate_name = None
    college_name = None
    if isinstance(current, dict):
        candidate_name = current.get("full_name") or current.get("name")
        cand_meta = current.get("candidate") or {}
        if isinstance(cand_meta, dict):
            candidate_name = candidate_name or cand_meta.get("full_name") or cand_meta.get("name")
            college_name = cand_meta.get("college") or cand_meta.get("university")
        college_name = college_name or current.get("college") or current.get("university")
        if not candidate_name:
            prof = _fetch_profile(current.get("candidate_id") or actor_id)
            if isinstance(prof, dict):
                candidate_name = prof.get("full_name") or prof.get("name")
                college_name = college_name or prof.get("college") or prof.get("university")

    scores = await get_scoring_service().score(
        text=text,
        role=role,
        filename=filename,
        required_skills=required_skills or role.get("skills_required") or [],
        role_display=role["title"],
        candidate_name=candidate_name,
        college_name=college_name,
    )

    analysis_payload = {
        "application_id": application_id,
        "ats_score": scores["ats_score"],
        "ai_score": None,
        "skills_score": scores["parameter_scores"]["skills"],
        "experience_score": scores["parameter_scores"]["experience"],
        "education_score": scores["parameter_scores"]["education"],
        "projects_score": scores["parameter_scores"]["projects"],
        "presentation_score": scores["parameter_scores"]["presentation"],
        "matched_skills": scores["matched_skills"],
        "missing_skills": scores["missing_skills"],
        "strengths": scores["strengths"],
        "weaknesses": scores["weaknesses"],
        "improvements": scores["improvements"],
        "candidate_feedback": scores["candidate_feedback"],
        "recommendation": scores["ats_band"],
        "recommendation_reasoning": scores["recommendation_reasoning"],
        "final_report": scores["final_report"],
        "ai_succeeded": scores["ai_succeeded"],
        "ai_model": scores["ai_model"],
        "prompt_version": scores["prompt_version"],
        "rule_version": scores["rule_version"],
        "raw_ai": scores["raw_ai"],
    }
    get_supabase().table("resume_analyses").upsert(
        analysis_payload, on_conflict="application_id"
    ).execute()

    # ATS is advisory until a recruiter makes a decision. Never auto-reject.
    get_supabase().table("applications").update(
        {
            "overall_score": scores["ats_score"],
            "ai_score": None,
        }
    ).eq("id", application_id).execute()

    round_one = {
        "application_id": application_id,
        "round_number": 1,
        "round_type": "ATS",
        "round_status": scores["round_1_status"],
        "score": scores["ats_score"],
        "pass_mark": ATS_SHORTLIST_MIN,
        "details": {
            "ats_band": scores["ats_band"],
            "parameter_scores": scores["parameter_scores"],
            "ai_score": None,
            "ai_confidence": scores.get("ai_confidence"),
            "recommendation": scores["ats_band"],
            "evidence": scores.get("evidence", {}),
            "component_details": scores.get("component_details", {}),
            "scoring_config_version": scores.get("scoring_config_version"),
        },
        "started_at": _now(),
        "completed_at": (
            _now()
            if scores["round_1_status"] in {"Passed", "Failed", "Under Review", "Completed"}
            else None
        ),
    }
    get_supabase().table("application_rounds").upsert(
        round_one, on_conflict="application_id,round_number"
    ).execute()

    duration_ms = round((time.perf_counter() - started) * 1000, 2)
    get_supabase().table("application_events").insert(
        {
            "application_id": application_id,
            "actor_id": actor_id,
            "action": "analysis_completed",
            "from_status": current["decision_status"],
            "to_status": current["decision_status"],
            "metadata": {
                "ats_score": scores["ats_score"],
                "ats_band": scores["ats_band"],
                "ai_score": None,
                "ai_confidence": scores.get("ai_confidence"),
                "ai_succeeded": scores["ai_succeeded"],
                "ai_model": scores["ai_model"],
                "prompt_version": scores["prompt_version"],
                "rule_version": scores["rule_version"],
                "scoring_config_version": scores.get("scoring_config_version"),
                "parameter_scores": scores["parameter_scores"],
                "timings": scores["timings"],
                "duration_ms": duration_ms,
            },
        }
    ).execute()

    scores["decision_status"] = current["decision_status"]
    scores["current_stage"] = current["current_stage"]
    scores["current_round_number"] = current["current_round_number"]

    try:
        from backend.services.email_service import send_recruiter_progress_email
        cand_prof = _fetch_profile(current.get("candidate_id") or actor_id) if isinstance(current, dict) else {}
        send_recruiter_progress_email(
            round_number=1,
            application_id=application_id,
            candidate_name=candidate_name or (cand_prof.get("full_name") if isinstance(cand_prof, dict) else "") or "Candidate",
            role_title=(role or {}).get("title") or "Open Role",
            candidate_email=(cand_prof.get("email") if isinstance(cand_prof, dict) else "") or "",
            score=float(scores["ats_score"]) if scores.get("ats_score") is not None else None,
            status_label=str(scores.get("ats_band") or "Under Review"),
            summary_items=[("Stage", "ATS Screening · Awaiting shortlist")],
        )
    except Exception as notify_err:
        logger.warning("Could not send Round 1 recruiter notification for %s: %s", application_id, notify_err)

    logger.info(
        "Analysis %s completed: ats=%s band=%s ai_evidence=%s ai_model=%s "
        "duration_ms=%s",
        application_id,
        scores["ats_score"],
        scores["ats_band"],
        scores["ai_succeeded"],
        scores["ai_model"],
        duration_ms,
    )

    return scores


def withdraw_application(application_id: str, candidate: dict) -> dict:
    application = fetch_application(application_id)
    if not _is_owner(application, candidate):
        raise HTTPException(status_code=403, detail="You cannot withdraw this application.")
    if application["decision_status"] == "Withdrawn":
        raise HTTPException(status_code=409, detail="This application was already withdrawn.")
    if application["current_stage"] == "Offer":
        raise HTTPException(
            status_code=409,
            detail="An offer is already in progress. Please contact the recruiter.",
        )

    get_supabase().table("applications").update(
        {
            "decision_status": "Withdrawn",
            "current_stage": "Closed",
            "withdrawn_at": _now(),
        }
    ).eq("id", application_id).execute()
    get_supabase().table("application_events").insert(
        {
            "application_id": application_id,
            "actor_id": candidate["user_id"],
            "action": "application_withdrawn",
            "from_status": application["decision_status"],
            "to_status": "Withdrawn",
        }
    ).execute()
    _record_application_cooldown(
        str(application.get("candidate_id") or candidate["user_id"]),
        str(application.get("job_role_id") or ""),
        "withdrawn",
    )
    invalidate_application_list_cache()
    return {"id": application_id, "decision_status": "Withdrawn", "current_stage": "Closed"}


def _collect_interview_media_paths(application_id: str) -> list[str]:
    """Reads stored audio/snapshot object paths for all attempts (read-only)."""
    supabase = get_supabase()
    attempt_ids = []
    try:
        attempts = (
            supabase.table("hr_attempts")
            .select("id")
            .eq("application_id", application_id)
            .execute()
        ).data or []
        attempt_ids = [str(row["id"]) for row in attempts if row.get("id")]
    except Exception:
        attempt_ids = []

    # Legacy fallback stores attempt data under the application id.
    if not attempt_ids:
        attempt_ids = [application_id]

    paths = set()
    for attempt_id in attempt_ids:
        try:
            media_rows = (
                supabase.table("media")
                .select("storage_path")
                .eq("attempt_id", attempt_id)
                .execute()
            ).data or []
            paths.update(row.get("storage_path") for row in media_rows if row.get("storage_path"))
        except Exception:
            pass
        try:
            answer_rows = (
                supabase.table("hr_answers")
                .select("audio_storage_path")
                .eq("attempt_id", attempt_id)
                .execute()
            ).data or []
            paths.update(row.get("audio_storage_path") for row in answer_rows if row.get("audio_storage_path"))
        except Exception:
            pass
        try:
            event_rows = (
                supabase.table("proctor_events")
                .select("snapshot_storage_path")
                .eq("attempt_id", attempt_id)
                .execute()
            ).data or []
            paths.update(row.get("snapshot_storage_path") for row in event_rows if row.get("snapshot_storage_path"))
        except Exception:
            pass

    return sorted(path for path in paths if path)


def _cleanup_interview_media(application_id: str) -> None:
    """Removes stored audio/snapshot objects for all attempts on an application."""
    for path in _collect_interview_media_paths(application_id):
        try:
            delete_media_file(path)
        except Exception as exc:
            logger.warning("Could not delete interview media %s: %s", path, exc)


def _round_has_malpractice_flag(round_row: dict) -> bool:
    if not isinstance(round_row, dict):
        return False
    details = round_row.get("details")
    if not isinstance(details, dict):
        details = {}

    if details.get("evicted"):
        return True

    proctoring = details.get("proctoring")
    if not isinstance(proctoring, dict):
        proctoring = {}

    if proctoring.get("integrity_flag"):
        return True

    for key in ("severity",):
        if str(proctoring.get(key) or "").strip().upper() in ROUND3_REVIEW_SEVERITIES:
            return True
    if str(details.get("proctoring_severity") or "").strip().upper() in ROUND3_REVIEW_SEVERITIES:
        return True

    risk = _float(proctoring.get("risk_score"))
    if risk is None:
        risk = _float(details.get("proctoring_risk_score"))
    if risk is not None and resolve_severity(int(max(0, min(100, risk)))) in ROUND3_REVIEW_SEVERITIES:
        return True

    if (_float(proctoring.get("phone_detected_count")) or 0) > 0:
        return True
    if (_float(proctoring.get("multiple_persons_count")) or 0) > 0:
        return True
    if (_float(proctoring.get("tab_switches")) or 0) >= 3:
        return True

    events = details.get("proctoring_events")
    if isinstance(events, list):
        for ev in events:
            if not isinstance(ev, dict):
                continue
            ev_kind = str(ev.get("kind") or "").strip().lower()
            ev_sev = str(ev.get("severity") or "").strip().upper()
            if ev_kind == "violation" and ev_sev in ROUND3_REVIEW_SEVERITIES:
                return True
    return False


def _ensure_candidate_can_delete(application_id: str, application: dict) -> None:
    """Restricts candidate hard-deletion strictly to clean early-stage ATS applications."""
    decision_status = str(application.get("decision_status") or "Submitted").strip()
    current_stage = str(application.get("current_stage") or "ATS").strip()
    raw_round = application.get("current_round_number")
    try:
        current_round = int(raw_round) if raw_round is not None else 1
    except (TypeError, ValueError):
        current_round = 1

    if decision_status in {"Rejected", "Withdrawn"} or current_stage == "Closed":
        raise HTTPException(
            status_code=409,
            detail="Rejected or closed applications cannot be deleted.",
        )
    if current_stage == "Offer" or current_round >= 4:
        raise HTTPException(
            status_code=409,
            detail="Applications at the Offer stage cannot be deleted.",
        )
    if decision_status != "Submitted" or current_stage != "ATS" or current_round > 1:
        raise HTTPException(
            status_code=409,
            detail="Only early-stage applications at the ATS screening stage can be deleted. Use Withdraw instead.",
        )

    sb = get_supabase()
    try:
        rounds = (
            sb.table("application_rounds")
            .select("*")
            .eq("application_id", application_id)
            .execute()
        ).data or []
    except AssertionError:
        rounds = []

    for row in rounds:
        if not isinstance(row, dict):
            continue
        if _round_has_malpractice_flag(row):
            raise HTTPException(
                status_code=409,
                detail="Applications with proctoring integrity flags cannot be deleted.",
            )
        rnum = row.get("round_number")
        if isinstance(rnum, int) and rnum >= 2:
            rstatus = str(row.get("round_status") or "").strip()
            if (
                row.get("started_at")
                or row.get("completed_at")
                or (rstatus and rstatus != "Pending")
            ):
                raise HTTPException(
                    status_code=409,
                    detail="Applications that have started Round 2 or Round 3 cannot be deleted.",
                )

    try:
        attempts = (
            sb.table("hr_attempts")
            .select("id,status,proctoring_severity,proctoring_risk_score")
            .eq("application_id", application_id)
            .execute()
        ).data or []
    except AssertionError:
        attempts = []
    except Exception as exc:
        if _is_missing_hr_attempts_error(exc):
            attempts = []
        else:
            raise HTTPException(
                status_code=503,
                detail="Could not verify application status. Please try again.",
            ) from exc

    for att in attempts:
        if not isinstance(att, dict):
            continue
        att_status = str(att.get("status") or "").strip().lower()
        att_sev = str(att.get("proctoring_severity") or "").strip().upper()
        att_risk = _float(att.get("proctoring_risk_score"))
        if (
            att_status == "disqualified"
            or att_sev in ROUND3_REVIEW_SEVERITIES
            or (att_risk is not None and resolve_severity(int(max(0, min(100, att_risk)))) in ROUND3_REVIEW_SEVERITIES)
        ):
            raise HTTPException(
                status_code=409,
                detail="Applications with proctoring disqualification or high-risk flags cannot be deleted.",
            )


def delete_application(application_id: str, actor: dict, allow_any: bool = False) -> dict:
    application = fetch_application(application_id)
    if not allow_any and not _is_owner(application, actor):
        raise HTTPException(status_code=403, detail="You cannot delete this application.")
    if not allow_any:
        _ensure_candidate_can_delete(application_id, application)

    resume = _fetch_resume(application_id)
    storage_path = resume.get("storage_path") if resume else None
    # Collect object paths before the rows disappear; deletes happen only after
    # the database transaction commits so a DB failure never orphans storage.
    media_paths = _collect_interview_media_paths(application_id)

    try:
        sb = get_supabase()
        rpc = getattr(sb, "rpc", None)
        if callable(rpc):
            rpc("delete_application_atomic", {"p_application_id": application_id}).execute()
        else:
            # Legacy fallback for deployments/clients without the RPC.
            for tbl in ["application_events", "application_rounds", "recruiter_notes", "resume_analyses", "resumes"]:
                try:
                    sb.table(tbl).delete().eq("application_id", application_id).execute()
                except Exception as child_err:
                    logger.debug("Child cleanup for table %s: %s", tbl, child_err)
            sb.table("applications").delete().eq("id", application_id).execute()
    except Exception as exc:
        logger.exception("Application deletion failed for %s", application_id)
        raise HTTPException(
            status_code=502,
            detail=(
                "The application record could not be deleted from the database. Please try again."
            ),
        ) from exc

    cand_id = str(application.get("candidate_id") or "")
    role_id = str(application.get("job_role_id") or "")
    if allow_any:
        _clear_application_cooldown(cand_id, role_id)
    else:
        _record_application_cooldown(cand_id, role_id, "deleted")

    resume_removed = False
    if storage_path:
        try:
            resume_removed = bool(delete_resume_if_present(storage_path))
        except Exception as exc:
            logger.warning(
                "Application %s was deleted but resume cleanup failed: %s",
                application_id,
                exc,
            )
            resume_removed = False

    for path in media_paths:
        try:
            delete_media_file(path)
        except Exception as exc:
            logger.warning(
                "Application %s was deleted but media cleanup failed for %s: %s",
                application_id,
                path,
                exc,
            )

    invalidate_application_list_cache()
    return {
        "id": application_id,
        "deleted": True,
        "resume_removed": resume_removed,
    }


def resume_signed_url(application_id: str, user: dict, recruiter_view: bool = False) -> dict:
    application = fetch_application(application_id)
    if not recruiter_view and not _is_owner(application, user):
        raise HTTPException(status_code=403, detail="You cannot view this resume.")
    resume = _fetch_resume(application_id)
    if not resume:
        raise HTTPException(status_code=404, detail="Resume not found.")
    return {
        "url": create_signed_resume_url(resume["storage_path"]),
        "filename": resume.get("original_filename"),
        "expires_in": 3600,
    }


REJECTED_EXPIRY_DAYS = 2.0


def _get_rejection_purge_meta(app: dict) -> tuple[bool, float | None]:
    """Returns (is_expired, purge_in_hours) for a rejected application.

    Applications with decision_status == 'Rejected' remain in the recruiter
    dashboard for up to 2 days (48 hours) from rejection/update before being auto-removed.
    """
    if app.get("decision_status") != "Rejected":
        return False, None
    ts_str = app.get("updated_at") or app.get("created_at")
    if not ts_str:
        return False, None
    try:
        clean_ts = str(ts_str).replace("Z", "+00:00")
        ts = datetime.fromisoformat(clean_ts)
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        elapsed_seconds = (now - ts).total_seconds()
        total_seconds = REJECTED_EXPIRY_DAYS * 86400.0
        remaining_seconds = total_seconds - elapsed_seconds
        if remaining_seconds <= 0:
            return True, 0.0
        return False, round(remaining_seconds / 3600.0, 1)
    except Exception:
        return False, None


def list_recruiter_applications(
    role_id: str | None = None,
    decision_status: str | None = None,
    current_stage: str | None = None,
    search: str | None = None,
    proctor_severity: str | None = None,
    ats_band: str | None = None,
    page: int = 1,
    page_size: int = 25,
) -> dict:
    cache_key = (
        "recruiter",
        role_id,
        decision_status,
        current_stage,
        search,
        proctor_severity,
        ats_band,
    )
    cached = _cache_get(cache_key)
    if cached is not None:
        return _paginate_items(cached, page, page_size)

    # One embedded select replaces the previous five sequential round-trips
    # (applications -> roles -> profiles -> analyses -> rounds -> hr_attempts).
    query = (
        get_supabase()
        .table("applications")
        .select(
            "*,"
            "profiles(id,email,full_name),"
            "job_roles(id,title,slug),"
            "resume_analyses(application_id,recommendation,ats_score,ai_score,missing_skills),"
            "application_rounds(application_id,round_number,round_type,round_status,score,pass_mark,details,completed_at)"
        )
        .is_(*ACTIVE_APPLICATION_FILTER)
        .order("overall_score", desc=True, nullsfirst=False)
    )
    if role_id:
        query = query.eq("job_role_id", role_id)
    if decision_status:
        query = query.eq("decision_status", decision_status)
    if current_stage:
        query = query.eq("current_stage", current_stage)
    applications = query.execute().data or []

    # Filter out rejected candidates who have exceeded the 2-day retention window
    # unless an explicit search is performed by the recruiter
    has_active_search = bool(search and search.strip())
    if not has_active_search:
        applications = [app for app in applications if not _get_rejection_purge_meta(app)[0]]

    if not applications:
        _cache_set(cache_key, [])
        return _paginate_items([], page, page_size)

    app_ids = [app["id"] for app in applications if app.get("id")]
    hr_attempts_data = _fetch_hr_attempts_for_apps(app_ids)

    search_value = (search or "").strip().lower()
    severity_filter = (proctor_severity or "").strip().upper()
    items = []
    for app in applications:
        candidate = app.get("profiles") if isinstance(app.get("profiles"), dict) else {}
        if not candidate and app.get("candidate_id"):
            try:
                candidate = _fetch_profile(app["candidate_id"]) or {}
            except Exception:
                pass

        role = app.get("job_roles") if isinstance(app.get("job_roles"), dict) else {}
        if not role and app.get("job_role_id"):
            try:
                role = fetch_role(app["job_role_id"]) or {}
            except Exception:
                pass
        analysis = app.get("resume_analyses") if isinstance(app.get("resume_analyses"), dict) else {}
        hr_attempt = hr_attempts_data.get(app.get("id"))

        rounds = app.get("application_rounds") or []
        if isinstance(rounds, dict):
            rounds = [rounds]
        rounds = _normalize_round_sequence(
            [_normalize_round3_row(row) for row in rounds if isinstance(row, dict)],
            app,
        )
        r2 = next((row for row in rounds if row.get("round_number") == 2), None)
        r3 = next((row for row in rounds if row.get("round_number") == 3), None)

        if severity_filter:
            cand_sev = (hr_attempt.get("proctoring_severity") if hr_attempt else "SAFE").upper()
            if cand_sev != severity_filter:
                continue

        haystack = " ".join(
            str(part or "")
            for part in (
                candidate.get("full_name"),
                candidate.get("email"),
                role.get("title"),
            )
        ).lower()
        if search_value and search_value not in haystack:
            continue
        summary = _application_summary(app, role, analysis, rounds)
        if ats_band and summary.get("ats_band") != ats_band:
            continue
        summary["candidate"] = {
            "id": candidate.get("id"),
            "full_name": candidate.get("full_name"),
            "email": candidate.get("email"),
        }
        summary["missing_skills_count"] = len(analysis.get("missing_skills") or [])
        _, purge_hours = _get_rejection_purge_meta(app)
        summary["purge_in_hours"] = purge_hours
        if r2:
            r2_details = r2.get("details") or {}
            r2_score = _float(r2.get("score"))
            if r2_score is None and r2_details:
                r2_score = _float(r2_details.get("score"))
                if r2_score is None and r2_details.get("total_points"):
                    try:
                        r2_score = round((float(r2_details.get("earned_points", 0)) / float(r2_details["total_points"])) * 100, 1)
                    except Exception:
                        pass
            r2_status = r2_details.get("round_status") or r2.get("round_status")
            if r2_status == "In Progress" and (r2.get("completed_at") or r2_score is not None):
                r2_status = "Under Review"

            summary["round_2"] = {
                "round_status": r2_status,
                "score": r2_score,
                "all_coding_passed": (r2_details.get("coding_stats") or {}).get("all_passed", False),
                "criteria_tags": r2_details.get("criteria_tags", []),
                "review_needed": r2_details.get("review_needed", False),
            }
        else:
            summary["round_2"] = None

        if r3:
            r3_details = r3.get("details") or {}
            r3_score = _float(r3.get("score"))
            if r3_score is None and r3_details:
                r3_score = _float(r3_details.get("score"))
            r3_completed = bool(
                r3.get("completed_at")
                or r3.get("round_status") in {"Completed", "Under Review", "Passed", "Failed"}
                or r3_details.get("completed_at")
            )
            r3_status = r3.get("round_status") or r3_details.get("round_status")
            if r3_completed:
                r3_status = normalize_round3_status(
                    r3_score,
                    True,
                    r3_status,
                    final_decision=r3_details.get("final_decision"),
                )

            summary["round_3"] = {
                "round_status": r3_status,
                "score": r3_score,
                "pass_mark": ROUND3_PASS_MARK,
                "review_status": r3_details.get("review_status") or ("Under Review" if r3_completed else None),
                "ai_recommendation": r3_details.get("ai_recommendation"),
                "final_decision": r3_details.get("final_decision"),
                "finalized_by": r3_details.get("finalized_by"),
                "finalized_at": r3_details.get("finalized_at"),
            }
        else:
            summary["round_3"] = None

        if hr_attempt:
            summary["proctoring"] = {
                "attempt_id": hr_attempt.get("id"),
                "risk_score": hr_attempt.get("proctoring_risk_score", 0),
                "severity": hr_attempt.get("proctoring_severity", "SAFE"),
                "status": hr_attempt.get("status"),
            }
        else:
            summary["proctoring"] = None

        items.append(summary)

    # Cache the filtered list once; each request paginates a cheap slice so
    # switching pages does not re-run the join/filter pipeline.
    _cache_set(cache_key, items)
    return _paginate_items(items, page, page_size)


def recruiter_stats() -> dict:
    cached = _cache_get(("recruiter_stats",))
    if cached is not None:
        return cached

    applications = (
        get_supabase()
        .table("applications")
        .select("decision_status, current_stage, overall_score, updated_at, created_at")
        .is_(*ACTIVE_APPLICATION_FILTER)
        .execute()
    ).data or []

    # Exclude rejected candidates who were rejected more than 2 days ago
    applications = [app for app in applications if not _get_rejection_purge_meta(app)[0]]

    counts: dict[str, int] = {}
    band_counts: dict[str, int] = {}
    scores: list[float] = []
    for app in applications:
        status = app.get("decision_status") or "Submitted"
        counts[status] = counts.get(status, 0) + 1
        score_val = None
        if app.get("overall_score") is not None:
            try:
                score_val = float(app["overall_score"])
            except (ValueError, TypeError):
                score_val = None
        band = classify_ats_band(score_val)
        if band:
            band_counts[band] = band_counts.get(band, 0) + 1
        if score_val is not None:
            scores.append(score_val)
    payload = {
        "total": len(applications),
        "submitted": counts.get("Submitted", 0),
        "shortlisted": counts.get("Shortlisted", 0),
        "on_hold": counts.get("On Hold", 0),
        "rejected": counts.get("Rejected", 0),
        "withdrawn": counts.get("Withdrawn", 0),
        "strong_match": band_counts.get("Strong Match", 0),
        "shortlist_recommended": band_counts.get("Shortlist Recommended", 0),
        "needs_review": band_counts.get("Needs Review", 0),
        "low_match": band_counts.get("Low Match", 0),
        "average_score": round(sum(scores) / len(scores), 2) if scores else None,
        "screening": screening_config(),
    }
    _cache_set(("recruiter_stats",), payload)
    return payload


_VALID_STATUS_STAGES: dict[str, set[str]] = {
    "Submitted": {"ATS"},
    "On Hold": {"ATS", "Technical Quiz", "Interview"},
    "Shortlisted": {"Technical Quiz", "Interview", "Offer"},
    "Rejected": {"Closed"},
}
_STAGE_TO_ROUND = {
    "ATS": 1,
    "Technical Quiz": 2,
    "Interview": 3,
    "Offer": 4,
}


def _resolve_recruiter_transition(
    old_status: str,
    old_stage: str,
    old_round: int,
    new_status: str,
    requested_stage: str | None,
    reason: str | None,
) -> tuple[str, int]:
    """Validates and computes target (current_stage, current_round_number) for recruiter status changes."""
    if new_status not in _VALID_STATUS_STAGES:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid application status '{new_status}'.",
        )

    clean_reason = (reason or "").strip()
    try:
        numeric_old_round = int(old_round or 1)
    except (TypeError, ValueError):
        numeric_old_round = 1

    if requested_stage:
        if requested_stage not in _STAGE_TO_ROUND and requested_stage != "Closed":
            raise HTTPException(
                status_code=422,
                detail=f"Invalid application stage '{requested_stage}'.",
            )
        target_stage = requested_stage
    elif new_status == "Rejected":
        target_stage = "Closed"
    elif old_stage == "Closed":
        if not clean_reason:
            raise HTTPException(
                status_code=422,
                detail="A written reason is required to re-open a rejected application.",
            )
        if numeric_old_round >= 4:
            target_stage = "Offer"
        elif numeric_old_round == 3:
            target_stage = "Interview"
        elif new_status == "On Hold" and numeric_old_round <= 1:
            target_stage = "ATS"
        else:
            target_stage = "Technical Quiz"
    elif new_status == "Shortlisted" and old_stage == "ATS":
        target_stage = "Technical Quiz"
    else:
        target_stage = old_stage

    if target_stage not in _VALID_STATUS_STAGES[new_status]:
        raise HTTPException(
            status_code=409,
            detail=f"Status '{new_status}' is not valid in stage '{target_stage}'.",
        )

    if old_stage == "Closed" and target_stage != "Closed":
        if not clean_reason:
            raise HTTPException(
                status_code=422,
                detail="A written reason is required to re-open a rejected application.",
            )
        max_reopen_round = max(2, numeric_old_round)
        if _STAGE_TO_ROUND[target_stage] > max_reopen_round:
            raise HTTPException(
                status_code=409,
                detail=f"Cannot re-open from Closed directly to '{target_stage}' without completing prior rounds.",
            )
    elif old_stage != "Closed":
        allowed_from_stage: dict[str, set[str]] = {
            "ATS": {"ATS", "Technical Quiz", "Closed"},
            "Technical Quiz": {"Technical Quiz", "Interview", "Closed"},
            "Interview": {"Interview", "Offer", "Closed"},
            "Offer": {"Offer", "Closed"},
        }
        allowed_targets = allowed_from_stage.get(old_stage, {old_stage, "Closed"})
        if target_stage not in allowed_targets:
            raise HTTPException(
                status_code=409,
                detail=f"Cannot move application directly from '{old_stage}' to '{target_stage}'.",
            )
        if old_stage == "Technical Quiz" and target_stage == "Interview" and not clean_reason:
            raise HTTPException(
                status_code=422,
                detail="A written reason is required to advance directly from Technical Quiz to Interview.",
            )

    target_round = (
        numeric_old_round if target_stage == "Closed" else _STAGE_TO_ROUND[target_stage]
    )
    return target_stage, target_round


def update_application_status(
    application_id: str,
    new_status: str,
    recruiter: dict,
    reason: str | None = None,
    stage: str | None = None,
    override_reason: str | None = None,
) -> dict:
    application = fetch_application(application_id)
    old_status = application["decision_status"]
    old_stage = application.get("current_stage") or "ATS"
    old_round = application.get("current_round_number", 1)

    if old_status in {"Withdrawn"}:
        raise HTTPException(status_code=409, detail="This application was withdrawn.")
    if new_status == "Withdrawn":
        raise HTTPException(status_code=422, detail="Only the candidate can withdraw an application.")

    now_str = _now()

    target_stage, target_round = _resolve_recruiter_transition(
        old_status=old_status,
        old_stage=old_stage,
        old_round=old_round,
        new_status=new_status,
        requested_stage=stage,
        reason=reason,
    )

    offer_rounds: list[dict] | None = None
    round3_row: dict | None = None
    if target_stage == "Offer" or new_status == "Rejected":
        offer_rounds = _fetch_rounds(application_id)
        round3_row = next(
            (row for row in offer_rounds if row.get("round_number") == 3),
            None,
        )

    if target_stage == "Offer":
        # An offer may only be extended after the candidate has completed the
        # Round 3 HR interview. A failing/missing score, a Failed decision, or
        # HIGH/CRITICAL risk additionally needs a written override reason.
        gate_reason = _round3_offer_gate_reason(round3_row, override_reason)
        if gate_reason:
            status_code = (
                status.HTTP_409_CONFLICT
                if "complete" in gate_reason.lower()
                else status.HTTP_422_UNPROCESSABLE_ENTITY
            )
            raise HTTPException(status_code=status_code, detail=gate_reason)

    get_supabase().table("applications").update(
        {
            "decision_status": new_status,
            "current_stage": target_stage,
            "current_round_number": target_round,
            "updated_at": now_str,
        }
    ).eq("id", application_id).execute()

    get_supabase().table("application_events").insert(
        {
            "application_id": application_id,
            "actor_id": recruiter["user_id"],
            "action": "offer_extended" if target_stage == "Offer" else "status_changed",
            "from_status": old_status,
            "to_status": new_status,
            "metadata": {"reason": reason, "stage": target_stage} if reason or target_stage else {},
        }
    ).execute()

    # Write the recruiter's decision back to Round 3. A rejection is a Failed
    # decision; an offer is a Passed decision (possibly with an override). This
    # is what changes the round from "Under Review" to its final state.
    if round3_row and _round3_row_completed(round3_row):
        decision = None
        if target_stage == "Offer":
            decision = "Passed"
        elif new_status == "Rejected":
            decision = "Failed"
        if decision:
            write_override = (
                ((override_reason or "").strip() or None)
                if target_stage == "Offer"
                else None
            )
            try:
                _write_round3_decision(
                    application_id,
                    round3_row,
                    decision,
                    recruiter,
                    reason=reason,
                    override_reason=write_override,
                )
            except Exception as decision_err:
                logger.warning(
                    "Could not write Round 3 %s decision for %s: %s",
                    decision,
                    application_id,
                    decision_err,
                )

    # Handle Offer stage record
    if target_stage == "Offer":
        rounds_data = offer_rounds or _fetch_rounds(application_id)
        composite_info = compute_composite(rounds_data, application)
        composite = composite_info["score"]

        get_supabase().table("application_rounds").upsert(
            {
                "application_id": application_id,
                "round_number": 4,
                "round_type": "Offer",
                "round_status": "Passed",
                "score": composite,
                "completed_at": now_str,
                "details": {
                    "offered_at": now_str,
                    "offered_by": recruiter.get("email") or "Recruiter",
                    "reason": reason or "Candidate selected for Job Offer following completion of all assessment rounds.",
                    "composite_score": composite,
                    "composite_provisional": composite_info["provisional"],
                    "composite_rounds_present": composite_info["rounds_present"],
                    "composite_missing_rounds": composite_info["missing_rounds"],
                    "round3_override_reason": (override_reason or "").strip() or None,
                },
            },
            on_conflict="application_id,round_number",
        ).execute()

        # Purge biometric webcam snapshots upon Offer selection (data privacy / minimization)
        try:
            from backend.services.storage import purge_candidate_biometric_snapshots
            hr_att_res = (
                get_supabase()
                .table("hr_attempts")
                .select("id")
                .eq("application_id", application_id)
                .execute()
            )
            att_ids = [str(r["id"]) for r in (hr_att_res.data or []) if r.get("id")]
            purged = purge_candidate_biometric_snapshots(application_id, att_ids)
            logger.info("Purged %d biometric snapshots for application %s upon Offer", purged, application_id)
        except Exception as purge_err:
            logger.warning("Could not purge snapshots upon Offer for %s: %s", application_id, purge_err)

    # Only unlock Round 2 technical assessment when advancing from ATS for the first time
    elif new_status == "Shortlisted" and old_stage == "ATS":
        # Guard: check if candidate already has an active or completed Round 2
        existing_r2 = (
            get_supabase()
            .table("application_rounds")
            .select("round_status, score, completed_at")
            .eq("application_id", application_id)
            .eq("round_number", 2)
            .limit(1)
            .execute()
        ).data or []
        is_already_taken = bool(
            existing_r2
            and (
                existing_r2[0].get("completed_at")
                or existing_r2[0].get("score") is not None
                or existing_r2[0].get("round_status") in ("Passed", "Under Review", "Failed")
            )
        )

        if not is_already_taken:
            shortlisted_at = _now()
            expires_at = (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat()
            get_supabase().table("application_rounds").upsert(
                {
                    "application_id": application_id,
                    "round_number": 2,
                    "round_type": "Technical Quiz",
                    "round_status": "Pending",
                    "pass_mark": 80,
                    "details": {
                        "note": "Round 2 technical assessment unlocked. Complete the Technical Quiz to advance to Interview.",
                        "total_questions": 20,
                        "duration_minutes": 60,
                        "generation_status": "queued",
                        "shortlisted_at": shortlisted_at,
                        "expires_at": expires_at,
                    },
                },
                on_conflict="application_id,round_number",
            ).execute()

        role_data = None
        try:
            role_data = fetch_role(application.get("job_role_id"))
        except Exception:
            pass

        try:
            from backend.services.quiz_service import enqueue_assessment_generation
            enqueue_assessment_generation(application_id, role_data)
        except Exception as q_err:
            logger.warning("Could not enqueue assessment generation for %s: %s", application_id, q_err)

    invalidate_application_list_cache()
    return {
        "id": application_id,
        "decision_status": new_status,
        "current_stage": target_stage,
        "current_round_number": target_round,
    }


def schedule_final_interview_or_offer(
    application_id: str,
    recruiter: dict,
    payload: Any,
) -> dict:
    """Sets application stage to Offer/Round 4, persists interview logistics, and emails the candidate."""
    interview_date = getattr(payload, "interview_date", "") or ""
    interview_time = getattr(payload, "interview_time", "") or ""
    interview_location = getattr(payload, "interview_location", "") or ""
    poc_name = getattr(payload, "poc_name", "") or ""
    poc_email = getattr(payload, "poc_email", "") or ""
    notes = getattr(payload, "notes", "") or ""
    override_reason = getattr(payload, "override_reason", None) or ""

    reason = f"Final Interview scheduled for {interview_date} {interview_time} at {interview_location}." if interview_date else "Candidate selected for Final In-Person Interview / Job Offer."
    if notes:
        reason += f" Notes: {notes}"

    result = update_application_status(
        application_id=application_id,
        new_status="Shortlisted",
        recruiter=recruiter,
        reason=reason,
        stage="Offer",
        override_reason=override_reason or None,
    )

    rounds_data = _fetch_rounds(application_id)
    r4 = next((r for r in rounds_data if r.get("round_number") == 4), {})
    composite = r4.get("score")

    now_str = _now()
    r4_details = dict(r4.get("details") or {})
    r4_details.update({
        "offered_at": now_str,
        "offered_by": recruiter.get("email") or "Recruiter",
        "interview_date": interview_date,
        "interview_time": interview_time,
        "interview_location": interview_location,
        "poc_name": poc_name,
        "poc_email": poc_email,
        "notes": notes,
        "composite_score": composite,
        "round3_override_reason": override_reason or None,
    })
    try:
        get_supabase().table("application_rounds").update(
            {"details": r4_details}
        ).eq("application_id", application_id).eq("round_number", 4).execute()
    except Exception as upd_err:
        logger.warning("Could not update round 4 details for %s: %s", application_id, upd_err)

    try:
        from backend.services.email_service import send_final_interview_invitation_email
        application = fetch_application(application_id)
        candidate_profile = _fetch_profile(application.get("candidate_id"))
        role = None
        try:
            if application.get("job_role_id"):
                role = fetch_role(application["job_role_id"])
        except Exception:
            pass
        role_title = (role or {}).get("title") or "Technical Role"

        if candidate_profile and candidate_profile.get("email"):
            send_final_interview_invitation_email(
                candidate_email=candidate_profile["email"],
                candidate_name=candidate_profile.get("full_name") or "Candidate",
                role_title=role_title,
                application_id=application_id,
                composite_score=composite,
                interview_date=interview_date,
                interview_time=interview_time,
                interview_location=interview_location,
                poc_name=poc_name,
                poc_email=poc_email,
                notes=notes,
            )
    except Exception as mail_err:
        logger.warning("Could not dispatch final interview invitation email for %s: %s", application_id, mail_err)

    return result


def extend_offer_to_candidate(
    application_id: str,
    recruiter: dict,
    reason: str | None = None,
) -> dict:
    from backend.schemas.application import FinalInterviewRequest
    return schedule_final_interview_or_offer(
        application_id=application_id,
        recruiter=recruiter,
        payload=FinalInterviewRequest(
            interview_date="",
            interview_time="",
            interview_location="HireLens Regional Headquarters / Virtual Partner Room",
            notes=reason or "Candidate selected for Job Offer following completion of all 3 assessment rounds.",
            override_reason=reason,
        ),
    )


def get_rejection_feedback_preview(application_id: str) -> dict:
    """Gathers assessment strengths and growth areas across all 3 rounds to generate constructive rejection feedback."""
    application = fetch_application(application_id)
    candidate_profile = _fetch_profile(application.get("candidate_id")) or {}
    role = None
    try:
        if application.get("job_role_id"):
            role = fetch_role(application["job_role_id"])
    except Exception:
        pass
    role_title = (role or {}).get("title") or "Technical Role"

    analysis = _fetch_analysis(application_id) or {}
    rounds_data = _fetch_rounds(application_id)
    r_map = {r.get("round_number"): r for r in rounds_data if isinstance(r, dict)}

    # Use the same composite calculation as the dashboard and offer flow.
    composite_info = compute_composite(rounds_data, application)
    composite = composite_info["score"]
    r2_val = composite_info["breakdown"]["round_2_tech"]["score"]
    r3_val = composite_info["breakdown"]["round_3_hr"]["score"]

    # Extract strengths
    strengths: list[str] = []
    raw_strengths = analysis.get("strengths")
    if isinstance(raw_strengths, list):
        strengths.extend([str(s).strip() for s in raw_strengths if s and len(str(s).strip()) > 3])
    elif isinstance(raw_strengths, str) and raw_strengths.strip():
        strengths.extend([s.strip("- ") for s in raw_strengths.split("\n") if s.strip()])

    matched_skills = analysis.get("matched_skills") or []
    if isinstance(matched_skills, list) and matched_skills:
        top_skills = [str(m).strip() for m in matched_skills[:4] if m]
        if top_skills:
            strengths.append(f"Demonstrated verified proficiency in: {', '.join(top_skills)}.")

    if r2_val is not None and r2_val >= 70:
        strengths.append("High scoring technical problem solving and algorithmic challenge execution.")
    if r3_val is not None and r3_val >= 70:
        strengths.append("Clear articulation and professional communication during conversational assessment.")

    if not strengths:
        strengths = [
            "Demonstrated strong commitment by successfully advancing through multi-round technical and HR assessments.",
            "Solid foundational alignment with core computer science and engineering principles.",
        ]

    # Extract growth areas / shortcomings
    growth_areas: list[str] = []
    missing_skills = analysis.get("missing_skills") or []
    if isinstance(missing_skills, list) and missing_skills:
        clean_missing = [str(m).strip() for m in missing_skills[:4] if m]
        if clean_missing:
            growth_areas.append(f"Deepen hands-on competency in required role technologies: {', '.join(clean_missing)}.")

    raw_weaknesses = analysis.get("weaknesses")
    if isinstance(raw_weaknesses, list):
        growth_areas.extend([str(w).strip() for w in raw_weaknesses if w and len(str(w).strip()) > 3])
    elif isinstance(raw_weaknesses, str) and raw_weaknesses.strip():
        growth_areas.extend([w.strip("- ") for w in raw_weaknesses.split("\n") if w.strip()])

    raw_improvements = analysis.get("improvements")
    if isinstance(raw_improvements, list):
        growth_areas.extend([str(im).strip() for im in raw_improvements if im and len(str(im).strip()) > 3])

    r2_details = (r_map.get(2) or {}).get("details") or {}
    coding_stats = (r2_details.get("coding_stats") or {})
    if coding_stats.get("total_points") and coding_stats.get("earned_points", 0) < coding_stats["total_points"]:
        growth_areas.append("Strengthen edge-case handling and time-complexity optimizations on applied DSA challenges.")

    if not growth_areas:
        growth_areas = [
            "Deepen practical problem-solving on high-complexity algorithmic challenges under strict time boundaries.",
            "Expand hands-on project depth with cloud infrastructure and system architecture metrics.",
        ]

    def _dedup(items: list[str]) -> list[str]:
        seen = set()
        res = []
        for it in items:
            it_clean = it.strip()
            if it_clean and it_clean.lower() not in seen:
                seen.add(it_clean.lower())
                res.append(it_clean)
        return res

    return {
        "application_id": application_id,
        "candidate_name": candidate_profile.get("full_name") or "Candidate",
        "candidate_email": candidate_profile.get("email") or "",
        "role_title": role_title,
        "composite_score": composite,
        "composite_provisional": composite_info["provisional"],
        "composite_label": composite_info["label"],
        "composite_rounds_present": composite_info["rounds_present"],
        "composite_missing_rounds": composite_info["missing_rounds"],
        "strengths": _dedup(strengths)[:4],
        "growth_areas": _dedup(growth_areas)[:4],
        "default_note": "Thank you for participating in our multi-round interview process. We encourage you to re-apply in 3-6 months as new positions open.",
    }


def reject_candidate_with_feedback(
    application_id: str,
    recruiter: dict,
    payload: Any,
) -> dict:
    """Rejects application and sends constructive feedback email detailing strengths and growth areas."""
    reason = getattr(payload, "reason", None) or "Candidate not selected following multi-round evaluation."
    result = update_application_status(
        application_id=application_id,
        new_status="Rejected",
        recruiter=recruiter,
        reason=reason,
        stage="Closed",
    )

    send_feedback = getattr(payload, "send_feedback_email", True)
    if send_feedback:
        try:
            from backend.services.email_service import send_constructive_rejection_email
            application = fetch_application(application_id, include_deleted=True)
            candidate_profile = _fetch_profile(application.get("candidate_id"))
            role = None
            try:
                if application.get("job_role_id"):
                    role = fetch_role(application["job_role_id"])
            except Exception:
                pass
            role_title = (role or {}).get("title") or "Technical Role"

            preview = get_rejection_feedback_preview(application_id)
            strengths = getattr(payload, "strengths", None) or preview.get("strengths")
            growth_areas = getattr(payload, "growth_areas", None) or preview.get("growth_areas")
            recruiter_note = getattr(payload, "recruiter_note", "") or ""
            composite_score = preview.get("composite_score")

            if candidate_profile and candidate_profile.get("email"):
                send_constructive_rejection_email(
                    candidate_email=candidate_profile["email"],
                    candidate_name=candidate_profile.get("full_name") or "Candidate",
                    role_title=role_title,
                    application_id=application_id,
                    strengths=strengths,
                    growth_areas=growth_areas,
                    composite_score=composite_score,
                    recruiter_note=recruiter_note,
                )
        except Exception as err:
            logger.warning("Could not dispatch constructive rejection email for %s: %s", application_id, err)

    return result


def promote_candidate_to_round_3(
    application_id: str,
    recruiter: dict,
    reason: str | None = None,
) -> dict:
    application = fetch_application(application_id)
    if application["decision_status"] in {"Withdrawn", "Rejected"}:
        raise HTTPException(
            status_code=409,
            detail=f"Cannot promote an application with status '{application['decision_status']}'."
        )

    # Guard before any write: promoting an application whose Round 3 already
    # has a result must not advance the stage or rewrite the Round 2 record.
    existing_r3 = (
        get_supabase()
        .table("application_rounds")
        .select("round_status, score, completed_at")
        .eq("application_id", application_id)
        .eq("round_number", 3)
        .limit(1)
        .execute()
    ).data or []
    if existing_r3 and (
        existing_r3[0].get("round_status") in ("Completed", "Passed", "Failed", "Under Review")
        or existing_r3[0].get("completed_at") is not None
    ):
        raise HTTPException(
            status_code=409,
            detail=f"Round 3 is already {existing_r3[0].get('round_status')}. Cannot overwrite an existing interview result.",
        )

    now_str = _now()
    stage = "Interview"
    round_number = 3

    # Advance stage to Round 3 Interview
    get_supabase().table("applications").update(
        {
            "current_stage": stage,
            "current_round_number": round_number,
            "updated_at": now_str,
        }
    ).eq("id", application_id).execute()

    # Update Round 2 as Passed with recruiter promotion details, preserving candidate score
    round_2_record = (
        get_supabase()
        .table("application_rounds")
        .select("*")
        .eq("application_id", application_id)
        .eq("round_number", 2)
        .limit(1)
        .execute()
    ).data or []

    r2_details = {}
    existing_score = None
    existing_pass_mark = 80
    existing_completed_at = now_str
    if round_2_record:
        r2_row = round_2_record[0]
        r2_details = r2_row.get("details") or {}
        existing_score = r2_row.get("score")
        existing_pass_mark = r2_row.get("pass_mark", 80)
        existing_completed_at = r2_row.get("completed_at") or now_str

    if existing_score is None and r2_details:
        existing_score = r2_details.get("score")
        if existing_score is None and r2_details.get("total_points"):
            try:
                existing_score = round((float(r2_details.get("earned_points", 0)) / float(r2_details["total_points"])) * 100, 1)
            except Exception:
                pass

    promoter = recruiter.get("email") or recruiter.get("full_name") or "Recruiter"
    override_reason = (
        reason
        or "Candidate approved for Round 3 Interview after discretionary review."
    )

    # Keep the automatic outcome as immutable audit evidence. New submissions
    # already record auto_*; legacy rows are backfilled here before the final
    # decision overwrites the effective fields.
    if "auto_decision" not in r2_details:
        r2_details["auto_decision"] = (
            r2_details.get("round_status")
            or (round_2_record[0].get("round_status") if round_2_record else None)
        )
    if "auto_passed" not in r2_details:
        r2_details["auto_passed"] = bool(r2_details.get("passed"))
    if "auto_review_needed" not in r2_details:
        r2_details["auto_review_needed"] = bool(r2_details.get("review_needed"))

    r2_details["promoted_by_recruiter"] = True
    r2_details["recruiter_override_reason"] = override_reason
    r2_details["override_reason"] = override_reason
    r2_details["promoted_by"] = promoter
    r2_details["promoted_at"] = now_str

    # The recruiter decision is the effective candidate-facing decision.
    r2_details["final_decision"] = "Passed"
    r2_details["finalized_by"] = promoter
    r2_details["finalized_at"] = now_str
    r2_details["round_status"] = "Passed"
    r2_details["passed"] = True
    r2_details["review_needed"] = False
    r2_details["in_progress"] = False
    r2_details["session_locked"] = True
    r2_details["db_round_status"] = "Passed"
    r2_details["decision_label"] = "Recruiter Override - Passed to Round 3"
    if existing_score is not None:
        r2_details["score"] = existing_score

    get_supabase().table("application_rounds").upsert(
        {
            "application_id": application_id,
            "round_number": 2,
            "round_type": "Technical Quiz",
            "round_status": "Passed",
            "score": existing_score,
            "pass_mark": existing_pass_mark,
            "completed_at": existing_completed_at,
            "details": r2_details,
        },
        on_conflict="application_id,round_number",
    ).execute()

    # Upsert Round 3 as Pending
    get_supabase().table("application_rounds").upsert(
        {
            "application_id": application_id,
            "round_number": 3,
            "round_type": "HR Interview",
            "round_status": "Pending",
            "pass_mark": ROUND3_PASS_MARK,
            "details": {
                "note": reason or "Candidate advanced to Round 3 (HR Interview) by recruiter review.",
                "promoted_by": recruiter.get("email") or recruiter.get("full_name") or "Recruiter",
            },
        },
        on_conflict="application_id,round_number",
    ).execute()

    # Record event
    get_supabase().table("application_events").insert(
        {
            "application_id": application_id,
            "actor_id": recruiter["user_id"],
            "action": "promoted_to_round_3",
            "from_status": application.get("current_stage") or "Technical Quiz",
            "to_status": "Interview",
            "metadata": {"reason": reason, "promoted_by": recruiter.get("email")},
        }
    ).execute(    )

    invalidate_application_list_cache()

    return {
        "id": application_id,
        "decision_status": application["decision_status"],
        "current_stage": stage,
        "current_round_number": round_number,
        "message": "Candidate successfully advanced to Round 3 (HR Interview).",
    }


def add_recruiter_note(application_id: str, recruiter: dict, note: str) -> dict:
    fetch_application(application_id)
    result = (
        get_supabase()
        .table("recruiter_notes")
        .insert(
            {
                "application_id": application_id,
                "recruiter_id": recruiter["user_id"],
                "note": note.strip(),
            }
        )
        .execute()
    )
    created = _first(result.data)
    created["recruiter_name"] = recruiter.get("full_name") or recruiter.get("email")
    return created


def create_recruiter_account(email: str, password: str, full_name: str) -> dict:
    client = get_supabase()
    try:
        response = client.auth.admin.create_user(
            {
                "email": email,
                "password": password,
                "email_confirm": True,
                "user_metadata": {"full_name": full_name},
            }
        )
        user = getattr(response, "user", None) or response
        user_id = getattr(user, "id", None) or (user.get("id") if isinstance(user, dict) else None)
        if not user_id:
            raise RuntimeError("Supabase did not return a user id.")
    except Exception as exc:
        logger.warning("Recruiter creation failed for %s: %s", email, exc)
        raise HTTPException(
            status_code=409,
            detail="Could not create this account. The email may already be registered.",
        ) from exc

    profile_payload = {
        "id": user_id,
        "email": email,
        "full_name": full_name,
        "role": "recruiter",
        "is_active": True,
    }
    client.table("profiles").upsert(profile_payload, on_conflict="id").execute()
    return {"id": user_id, **profile_payload}


def list_users() -> list[dict]:
    result = (
        get_supabase()
        .table("profiles")
        .select("id, email, full_name, role, is_active, created_at")
        .order("created_at", desc=True)
        .execute()
    )
    return result.data or []


def set_user_active(user_id: str, is_active: bool | None, full_name: str | None) -> dict:
    payload = {}
    if is_active is not None:
        payload["is_active"] = is_active
    if full_name is not None:
        payload["full_name"] = full_name
    if not payload:
        raise HTTPException(status_code=422, detail="No profile changes were provided.")
    result = (
        get_supabase()
        .table("profiles")
        .update(payload)
        .eq("id", user_id)
        .execute()
    )
    profile = _first(result.data)
    if not profile:
        raise HTTPException(status_code=404, detail="User not found.")
    return profile


def report_application_issue(
    application_id: str,
    round_number: int,
    issue_type: str,
    description: str,
    user: dict,
) -> dict:
    """Allows candidate to submit a technical issue appeal / eviction report to the recruiter."""
    application = fetch_application(application_id)
    if not _is_owner(application, user):
        raise HTTPException(status_code=403, detail="You can only report issues for your own application.")

    now_str = _now()
    is_general = round_number == 0
    report_data = {
        "issue_type": issue_type or "technical_issue",
        "description": description or "",
        "reported_at": now_str,
        "round_number": round_number,
        "candidate_id": user.get("user_id"),
        "scope": "general" if is_general else "round",
    }

    if not is_general:
        # Show an inline alert on the specific round inside the recruiter view.
        r_res = (
            get_supabase()
            .table("application_rounds")
            .select("details")
            .eq("application_id", application_id)
            .eq("round_number", round_number)
            .execute()
        )
        details = (r_res.data[0].get("details") or {}) if r_res.data else {}
        details["issue_pending"] = True
        details["latest_issue_report"] = report_data
        history = details.get("issue_reports")
        if not isinstance(history, list):
            history = []
        history.append(report_data)
        details["issue_reports"] = history

        get_supabase().table("application_rounds").update({"details": details}).eq("application_id", application_id).eq("round_number", round_number).execute()

    get_supabase().table("application_events").insert({
        "application_id": application_id,
        "actor_id": user.get("user_id"),
        "action": "candidate_complaint" if is_general else "technical_issue_reported",
        "metadata": report_data,
    }).execute()

    message = (
        "Your message has been sent to the hiring team."
        if is_general
        else "Your technical issue report has been submitted to the recruiter."
    )
    return {"status": "reported", "message": message}


def list_candidate_complaints(limit: int = 100) -> dict:
    """Returns candidate complaints and round issue reports for the recruiter inbox."""
    events = (
        get_supabase()
        .table("application_events")
        .select("id,application_id,actor_id,action,metadata,created_at")
        .in_("action", ["candidate_complaint", "technical_issue_reported"])
        .order("created_at", desc=True)
        .limit(limit)
        .execute()
    ).data or []
    if not events:
        return {"items": [], "total": 0}

    app_ids = list({event["application_id"] for event in events if event.get("application_id")})
    applications = (
        get_supabase()
        .table("applications")
        .select("id,current_stage,decision_status,profiles(full_name,email),job_roles(title)")
        .in_("id", app_ids)
        .execute()
    ).data or []
    apps_by_id = {app.get("id"): app for app in applications}

    items = []
    for event in events:
        metadata = event.get("metadata") or {}
        app = apps_by_id.get(event.get("application_id")) or {}
        profile = app.get("profiles") if isinstance(app.get("profiles"), dict) else {}
        role = app.get("job_roles") if isinstance(app.get("job_roles"), dict) else {}
        items.append({
            "id": event.get("id"),
            "application_id": event.get("application_id"),
            "action": event.get("action"),
            "issue_type": metadata.get("issue_type") or "technical_issue",
            "description": metadata.get("description") or "",
            "round_number": metadata.get("round_number"),
            "reported_at": metadata.get("reported_at") or event.get("created_at"),
            "created_at": event.get("created_at"),
            "candidate_name": profile.get("full_name"),
            "candidate_email": profile.get("email"),
            "role_title": role.get("title"),
            "current_stage": app.get("current_stage"),
            "decision_status": app.get("decision_status"),
        })
    return {"items": items, "total": len(items)}


def reconduct_application_round(
    application_id: str,
    round_number: int,
    reason: str,
    recruiter: dict,
) -> dict:
    """Enables recruiter to reconduct / reset a locked or interrupted round for a candidate."""
    application = fetch_application(application_id)
    now_str = _now()

    if round_number == 2:
        from backend.services.quiz_service import (
            _package_lock_for,
            archive_package_for_reconduct,
            enqueue_assessment_generation,
            fetch_role,
        )

        new_expires_at = (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat()
        with _package_lock_for(application_id):
            r_res = (
                get_supabase()
                .table("application_rounds")
                .select("details")
                .eq("application_id", application_id)
                .eq("round_number", 2)
                .execute()
            )
            details = dict((r_res.data[0].get("details") or {}) if r_res.data else {})

            prior_events = details.get("proctoring_events")
            if isinstance(prior_events, list) and prior_events:
                archived_ev = list(details.get("previous_proctoring_events") or [])
                archived_ev.append(
                    {
                        "archived_at": now_str,
                        "started_at": details.get("assessment_started_at"),
                        "events": prior_events,
                    }
                )
                details["previous_proctoring_events"] = archived_ev[-5:]

            details["in_progress"] = False
            details["session_locked"] = False
            details["assessment_started_at"] = None
            details["assessment_expires_at"] = None
            details["expires_at"] = new_expires_at
            details["issue_pending"] = False
            details["reconducted_at"] = now_str
            details["reconducted_by"] = recruiter.get("email") or "Recruiter"
            details["reconduct_reason"] = reason or "Recruiter reset assessment session."
            details["evicted"] = False
            details["eviction_reason"] = None
            # Clear every derived result and prior telemetry marker from the
            # previous attempt so the retake starts with a clean slate.
            for key in (
                "completed_at",
                "score",
                "passed",
                "round_status",
                "db_round_status",
                "review_needed",
                "decision_label",
                "criteria_tags",
                "breakdown",
                "proctoring",
                "proctoring_events",
                "proctoring_evidence_incomplete",
                "proctoring_evidence_gap",
                "coding_stats",
                "earned_points",
                "total_points",
                "raw_points",
                "score_weights",
            ):
                details.pop(key, None)

            # Preserve the reset package for audit/diversity before clearing the
            # attempt. The new generation must avoid the questions the candidate
            # just saw, and a package from an earlier attempt must never be
            # submittable against the new attempt.
            try:
                details = archive_package_for_reconduct(details)
            except Exception as archive_err:  # pragma: no cover - best effort audit
                logger.warning("Could not archive Round 2 package on reconduct for %s: %s", application_id, archive_err)

            # Clean any prior incomplete submission answers and clear locked questions for fresh dynamic generation
            details["answers_submitted"] = {}
            details.pop("questions", None)
            details.pop("solutions", None)
            details.pop("source", None)
            details["generation_status"] = "queued"

            get_supabase().table("application_rounds").update({
                "round_status": "Pending",
                "score": None,
                "started_at": None,
                "completed_at": None,
                "details": details,
            }).eq("application_id", application_id).eq("round_number", 2).execute()

            get_supabase().table("applications").update({
                "current_stage": "Technical Quiz",
                "current_round_number": 2,
                "decision_status": "Shortlisted",
                "updated_at": now_str,
            }).eq("id", application_id).execute()

        # Enqueue fresh dynamic question generation via Gemini
        try:
            role_info = fetch_role(application.get("job_role_id")) if application.get("job_role_id") else {}
            enqueue_assessment_generation(application_id, role_info)
        except Exception as enq_err:
            logger.warning("Could not auto-enqueue assessment on reconduct: %s", enq_err)

    elif round_number == 3:
        clean_reason = (reason or "").strip()
        if not clean_reason:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="A written reason is required to reconduct the Round 3 interview.",
            )
        reason = clean_reason

        r_res = (
            get_supabase()
            .table("application_rounds")
            .select("score, details")
            .eq("application_id", application_id)
            .eq("round_number", 3)
            .execute()
        )
        round_row = dict((r_res.data[0] or {}) if r_res.data else {})
        # Copy so the archived attempt is built from the values the candidate
        # actually submitted before any field is cleared below.
        details = dict(round_row.get("details") or {})
        # The score can live on the row, in details, or both. Archive whichever
        # representation exists before the reset nulls the row score.
        stored_round_score = round_row.get("score")
        archived_overall_score = details.get("overall_score")
        if archived_overall_score is None and stored_round_score is not None:
            archived_overall_score = stored_round_score

        # Reconducts are recruiter-controlled and capped by default. The cap
        # lives in the row details so a future admin policy can raise it
        # without a schema change, but the client cannot override it.
        try:
            reconduct_count = int(details.get("reconduct_count") or 0)
        except (TypeError, ValueError):
            reconduct_count = 0
        try:
            max_reconducts = int(details.get("max_reconducts") or 1)
        except (TypeError, ValueError):
            max_reconducts = 1
        if reconduct_count >= max_reconducts:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "This Round 3 interview has already been reconducted the "
                    "maximum number of times. Contact an administrator to "
                    "authorize another reconduct."
                ),
            )

        # Preserve the attempt the recruiter is resetting. Without this, a
        # reconduct would erase the only copy of the answers and proctoring
        # timeline (hr_answers/hr_attempts are optional tables).
        has_previous_state = bool(
            details.get("answers")
            or details.get("proctoring")
            or details.get("proctoring_events")
            or details.get("proctoring_evidence_incomplete")
            or details.get("proctoring_evidence_gap")
            or details.get("served_questions")
            or archived_overall_score is not None
        )
        history = details.get("previous_attempts")
        if not isinstance(history, list):
            history = []

        # Every question this candidate has already seen must be avoided by the
        # new draw. Gather them before the active attempt is archived.
        excluded_ids = {
            str(value).strip()
            for value in (details.get("excluded_question_ids") or [])
            if str(value).strip()
        }
        for attempt in [*history, details]:
            if not isinstance(attempt, dict):
                continue
            answers = attempt.get("answers")
            if isinstance(answers, dict):
                excluded_ids.update(str(qid).strip() for qid in answers if str(qid).strip())
            served = attempt.get("served_questions")
            if isinstance(served, list):
                excluded_ids.update(
                    str(q.get("id")).strip()
                    for q in served
                    if isinstance(q, dict) and str(q.get("id") or "").strip()
                )

        if has_previous_state:
            history.append({
                "archived_at": now_str,
                "answers": details.get("answers") or {},
                "proctoring": details.get("proctoring") or {},
                "proctoring_events": details.get("proctoring_events") or [],
                "proctoring_evidence_incomplete": details.get("proctoring_evidence_incomplete"),
                "proctoring_evidence_gap": details.get("proctoring_evidence_gap"),
                "served_questions": details.get("served_questions") or [],
                "overall_score": archived_overall_score,
                "stored_round_score": stored_round_score,
                "ai_recommendation": details.get("ai_recommendation"),
                "ai_summary": details.get("ai_summary"),
                "review_status": details.get("review_status"),
                "final_decision": details.get("final_decision"),
                "finalized_by": details.get("finalized_by"),
                "finalized_at": details.get("finalized_at"),
                "decision_reason": details.get("decision_reason"),
                "recruiter_override_reason": details.get("recruiter_override_reason"),
                "started_at": details.get("started_at"),
                "completed_at": details.get("completed_at") or round_row.get("completed_at"),
                "round_status": details.get("round_status") or round_row.get("round_status"),
            })
        # Keep every prior attempt. Truncating history would silently destroy
        # the audit trail a reconduct is supposed to preserve.
        details["previous_attempts"] = history

        # Clear every derived Round 3 value, not just the answers. Otherwise the
        # new attempt inherits the old AI recommendation, proctoring events and
        # consent/precheck metadata.
        for key in (
            "answers",
            "proctoring",
            "proctoring_events",
            "proctoring_evidence_incomplete",
            "proctoring_evidence_gap",
            "proctoring_risk_score",
            "proctoring_severity",
            "overall_score",
            "ai_recommendation",
            "ai_summary",
            "review_status",
            "review_required",
            "final_decision",
            "finalized_by",
            "finalized_at",
            "decision_reason",
            "recruiter_override_reason",
            "precheck_data",
            "consent_at",
            "consent_version",
            "started_at",
            "completed_at",
            "served_questions",
            "served_questions_saved_at",
        ):
            details.pop(key, None)

        details["answers"] = {}
        details["issue_pending"] = False
        details["reconduct_count"] = reconduct_count + 1
        details["excluded_question_ids"] = sorted(excluded_ids)
        details["reconducted_at"] = now_str
        details["reconducted_by"] = recruiter.get("email") or "Recruiter"
        details["reconduct_reason"] = clean_reason

        get_supabase().table("application_rounds").update({
            "round_status": "Pending",
            "score": None,
            "started_at": None,
            "completed_at": None,
            "details": details,
        }).eq("application_id", application_id).eq("round_number", 3).execute()

        # Mark existing hr_attempts as abandoned so a fresh attempt starts.
        # Also drop the trimmed hr_answers rows for those attempts: the full
        # answers are archived in details["previous_attempts"], and when the
        # optional hr_attempts table is absent the fallback attempt id is the
        # application id, so stale rows would otherwise attach to the new
        # attempt (including the reused practice question).
        archived_attempt_ids = {application_id}
        try:
            old_attempts = (
                get_supabase()
                .table("hr_attempts")
                .select("id")
                .eq("application_id", application_id)
                .execute()
                .data
                or []
            )
            archived_attempt_ids.update(
                str(att.get("id"))
                for att in old_attempts
                if isinstance(att, dict) and att.get("id")
            )
        except Exception:
            pass
        try:
            get_supabase().table("hr_attempts").update({"status": "abandoned"}).eq("application_id", application_id).execute()
        except Exception:
            pass
        for old_attempt_id in archived_attempt_ids:
            try:
                get_supabase().table("hr_answers").delete().eq("attempt_id", old_attempt_id).execute()
            except Exception:
                pass

        get_supabase().table("applications").update({
            "current_stage": "Interview",
            "current_round_number": 3,
            "updated_at": now_str,
        }).eq("id", application_id).execute()

    get_supabase().table("application_events").insert({
        "application_id": application_id,
        "actor_id": recruiter.get("user_id"),
        "action": "round_reconducted",
        "metadata": {"round_number": round_number, "reason": reason},
    }).execute()

    invalidate_application_list_cache()
    return {"status": "success", "round_number": round_number, "message": f"Round {round_number} has been reset for the candidate."}
