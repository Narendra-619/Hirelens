import re

from fastapi import APIRouter, Depends, HTTPException, Query

from backend.core.security import require_admin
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
async def create_recruiter(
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
async def users(
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    admin: dict = Depends(require_admin),
) -> dict:
    return _paginate_items(list_users(), page, page_size)


@router.patch("/users/{user_id}")
async def update_user(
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


@router.delete("/applications/{application_id}")
async def purge_application(
    application_id: str,
    admin: dict = Depends(require_admin),
) -> dict:
    return delete_application(application_id, admin, allow_any=True)


@router.get("/stats")
async def stats(admin: dict = Depends(require_admin)) -> dict:
    users = list_users()
    roles: dict[str, int] = {}
    for row in users:
        roles[row["role"]] = roles.get(row["role"], 0) + 1
    return {"users": roles, "applications": recruiter_stats()}
