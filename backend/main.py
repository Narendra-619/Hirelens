from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from postgrest.exceptions import APIError

from backend.core.config import get_settings
from backend.core.logging import configure_logging, get_logger
from backend.routers import admin, applications, auth, health, jobs, recruiter, round3

settings = get_settings()
logger = get_logger(__name__)


def _warn_about_missing_production_config() -> None:
    """Logs misconfiguration that silently degrades a production deployment."""
    if settings.is_development:
        return
    if "localhost" in (settings.frontend_url or "") or "127.0.0.1" in (settings.frontend_url or ""):
        logger.warning(
            "FRONTEND_URL is still %r; notification emails will link candidates to localhost.",
            settings.frontend_url,
        )
    if any("localhost" in origin or "127.0.0.1" in origin for origin in settings.allowed_origins_list):
        logger.warning("ALLOWED_ORIGINS still contains a localhost origin: %s", settings.allowed_origins)
    if not (settings.email_api or (settings.smtp_host and settings.smtp_user and settings.smtp_password)):
        logger.warning(
            "No EMAIL_API/SMTP credentials configured: emails are logged to disk but not delivered."
        )
    if settings.otp_store_backend.strip().lower() in {"memory", "in-memory", "in_memory"}:
        logger.warning(
            "OTP_STORE_BACKEND=memory: signup codes are lost on restart and are not shared between workers."
        )
    if not settings.deepgram_api_key:
        logger.warning("DEEPGRAM_API_KEY is not set: Round 3 answers cannot be transcribed.")


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging()
    logger.info("Starting resume screener API in %s mode", settings.app_env)
    _warn_about_missing_production_config()
    worker = None
    if getattr(settings, "round3_embedded_worker", True):
        try:
            from backend.services.round3_worker import Round3Worker

            worker = Round3Worker()
            worker.start()
            app.state.round3_worker = worker
        except Exception as exc:
            logger.warning("Could not start the embedded Round 3 worker: %s", exc)
            worker = None
    try:
        yield
    finally:
        if worker is not None:
            try:
                worker.stop()
            except Exception as exc:
                logger.warning("Could not stop the embedded Round 3 worker cleanly: %s", exc)
        logger.info("Stopping resume screener API")


app = FastAPI(
    title="Resume Screener API",
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)


@app.middleware("http")
async def security_and_size_headers(request: Request, call_next):
    if request.method == "POST" and request.url.path.rstrip("/") == "/applications":
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                too_large = int(content_length) > (settings.max_upload_mb + 1) * 1024 * 1024
            except ValueError:
                too_large = False
            if too_large:
                return JSONResponse(
                    status_code=413,
                    content={"detail": f"File is too large. Maximum size is {settings.max_upload_mb} MB."},
                )

    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.exception_handler(Exception)
async def unhandled_error_handler(request: Request, exc: Exception):
    # Never leak a stack trace or internal detail to the client; keep the full
    # traceback in the server log for debugging.
    logger.exception("Unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={"detail": "Something went wrong. Please try again."},
    )


@app.exception_handler(APIError)
async def database_error_handler(request: Request, exc: APIError):
    logger.error("Database request failed for %s: %s", request.url.path, exc)
    detail = "The database is not ready."
    if settings.is_development:
        detail = "The database schema is not ready. Apply backend/sql/001_schema.sql in Supabase."
    return JSONResponse(status_code=503, content={"detail": detail})


app.include_router(health.router)
app.include_router(auth.router)
app.include_router(jobs.router)
app.include_router(applications.router)
app.include_router(recruiter.router)
app.include_router(admin.router)
app.include_router(round3.router)


@app.get("/", tags=["root"])
async def root() -> dict:
    return {
        "name": "Resume Screener API",
        "version": "2.0.0",
        "status": "ok",
        "docs": "/docs",
    }
