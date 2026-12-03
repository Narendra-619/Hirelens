from fastapi import APIRouter

from backend.services.applications import list_job_roles

router = APIRouter(tags=["jobs"])


@router.get("/jobs")
async def jobs() -> dict:
    roles = list_job_roles()
    return {"items": roles, "total": len(roles)}
