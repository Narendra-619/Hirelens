from fastapi import APIRouter
from fastapi.responses import JSONResponse

from backend.core.config import get_settings
from backend.db.client import get_supabase

router = APIRouter(prefix="/health", tags=["health"])


@router.get("", include_in_schema=False)
@router.get("/")
async def health_root() -> dict:
    return {"status": "ok"}


@router.get("/live")
async def live() -> dict:
    return {"status": "ok"}


@router.get("/ready")
async def ready() -> JSONResponse:
    checks = {"database": False, "auth": False, "storage": False, "migrations": False}
    try:
        get_supabase().table("profiles").select("id").limit(1).execute()
        checks["database"] = True
        checks["auth"] = True
    except Exception:
        checks["database"] = False

    try:
        get_supabase().storage.get_bucket(get_settings().resume_bucket)
        checks["storage"] = True
    except Exception:
        checks["storage"] = False

    try:
        rpc = getattr(get_supabase(), "rpc", None)
        if callable(rpc):
            probe = rpc("schema_readiness_probe", {}).execute()
            data = getattr(probe, "data", None)
            if isinstance(data, list) and data:
                data = data[0]
            checks["migrations"] = bool(
                isinstance(data, dict) and data.get("ready") is True
            )
    except Exception:
        checks["migrations"] = False

    healthy = all(checks.values())
    return JSONResponse(
        status_code=200 if healthy else 503,
        content={"status": "ready" if healthy else "not_ready", "checks": checks},
    )
