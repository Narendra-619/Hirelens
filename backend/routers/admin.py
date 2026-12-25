import re
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from backend.core.config import get_settings
from backend.core.security import require_admin
from backend.db.client import get_supabase
from backend.schemas.auth import RecruiterCreate, UserUpdate
from backend.services.applications import (
    _paginate_items,
    create_recruiter_account,
    delete_application,
    list_users,
    recruiter_stats,
    set_user_active,
)

router = APIRouter(prefix="/admin", tags=["admin"])

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@router.post("/recruiters")
def create_recruiter(
    payload: RecruiterCreate,
    admin: dict = Depends(require_admin),
) -> dict:
    email = payload.email.strip().lower()
    full_name = payload.full_name.strip()
    if not EMAIL_PATTERN.match(email):
        raise HTTPException(status_code=422, detail="Enter a valid email address.")
    if len(payload.password) < 8:
        raise HTTPException(status_code=422, detail="Password must be at least 8 characters.")
    if not full_name:
        raise HTTPException(status_code=422, detail="Full name is required.")
    return create_recruiter_account(email, payload.password, full_name)


@router.get("/users")
def users(
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    admin: dict = Depends(require_admin),
) -> dict:
    return _paginate_items(list_users(), page, page_size)


@router.patch("/users/{user_id}")
def update_user(
    user_id: str,
    payload: UserUpdate,
    admin: dict = Depends(require_admin),
) -> dict:
    if user_id == admin["user_id"] and payload.is_active is False:
        raise HTTPException(status_code=422, detail="You cannot disable your own account.")
    target = next((row for row in list_users() if row["id"] == user_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="User not found.")
    if target.get("role") == "admin" and payload.is_active is False:
        raise HTTPException(status_code=422, detail="Admin accounts cannot be disabled.")
    return set_user_active(user_id, payload.is_active, payload.full_name)


class PurgeRangePayload(BaseModel):
    start_date: str
    end_date: str
    dry_run: bool = True


@router.post("/applications/purge-range")
def purge_applications_by_date_range(
    payload: PurgeRangePayload,
    admin: dict = Depends(require_admin),
) -> dict:
    try:
        start_dt = datetime.fromisoformat(payload.start_date.strip()).replace(tzinfo=timezone.utc)
        end_dt = (
            datetime.fromisoformat(payload.end_date.strip()).replace(tzinfo=timezone.utc)
            + timedelta(days=1)
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail="Invalid date format. Use YYYY-MM-DD for start_date and end_date.",
        ) from exc

    if start_dt >= end_dt:
        raise HTTPException(
            status_code=422,
            detail="Start date must be on or before end date.",
        )

    sb = get_supabase()
    rows = (
        sb.table("applications")
        .select("id, candidate_id, job_role_id, created_at")
        .gte("created_at", start_dt.isoformat())
        .lt("created_at", end_dt.isoformat())
        .execute()
        .data
        or []
    )
    app_rows = [row for row in rows if row.get("id")]

    if payload.dry_run:
        return {
            "dry_run": True,
            "start_date": payload.start_date.strip(),
            "end_date": payload.end_date.strip(),
            "matched_count": len(app_rows),
            "deleted_count": 0,
            "cooldowns_preserved": 0,
            "errors": [],
        }

    cooldown_days = max(1, int(getattr(get_settings(), "reapply_cooldown_days", 90) or 90))
    now_utc = datetime.now(timezone.utc)
    cutoff_dt = now_utc - timedelta(days=cooldown_days)

    deleted_count = 0
    cooldowns_preserved = 0
    expired_cooldowns_deleted = 0
    errors: list[str] = []
    for row in app_rows:
        app_id = row["id"]
        cid = row.get("candidate_id")
        rid = row.get("job_role_id")
        raw_created = str(row.get("created_at") or "").strip()
        try:
            created_dt = (
                datetime.fromisoformat(raw_created.replace("Z", "+00:00"))
                if raw_created
                else now_utc
            )
            if created_dt.tzinfo is None:
                created_dt = created_dt.replace(tzinfo=timezone.utc)
        except ValueError:
            created_dt = now_utc

        try:
            delete_application(app_id, admin, allow_any=True)
            deleted_count += 1
            # Keep the anti-duplicate cooldown ONLY if the original application
            # is still within the 90-day window (expiring at created_at + 90 days).
            if cid and rid and created_dt > cutoff_dt:
                cooldown_until = (created_dt + timedelta(days=cooldown_days)).isoformat()
                try:
                    sb.table("application_cooldowns").insert(
                        {
                            "candidate_id": cid,
                            "job_role_id": rid,
                            "reason": "deleted",
                            "cooldown_until": cooldown_until,
                        }
                    ).execute()
                    cooldowns_preserved += 1
                except Exception:  # noqa: BLE001 - best-effort cooldown preservation
                    pass
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{app_id}: {exc}")

    # Automatically prune any already-expired cooldown records regardless of range.
    try:
        pruned = (
            sb.table("application_cooldowns")
            .delete()
            .lte("cooldown_until", now_utc.isoformat())
            .execute()
            .data
            or []
        )
        expired_cooldowns_deleted = len(pruned)
    except Exception:  # noqa: BLE001
        pass

    return {
        "dry_run": False,
        "start_date": payload.start_date.strip(),
        "end_date": payload.end_date.strip(),
        "matched_count": len(app_rows),
        "deleted_count": deleted_count,
        "cooldowns_preserved": cooldowns_preserved,
        "expired_cooldowns_deleted": expired_cooldowns_deleted,
        "errors": errors,
    }


@router.delete("/applications/{application_id}")
def purge_application(
    application_id: str,
    admin: dict = Depends(require_admin),
) -> dict:
    return delete_application(application_id, admin, allow_any=True)


@router.get("/stats")
def stats(admin: dict = Depends(require_admin)) -> dict:
    users = list_users()
    roles: dict[str, int] = {}
    for row in users:
        roles[row["role"]] = roles.get(row["role"], 0) + 1
    return {"users": roles, "applications": recruiter_stats()}
