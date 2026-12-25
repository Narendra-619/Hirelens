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
            from backend.services.round3_worker import start_embedded_worker, stop_embedded_worker

            worker = start_embedded_worker()
            app.state.round3_worker = worker
        except Exception as exc:
            logger.warning("Could not start the embedded Round 3 worker: %s", exc)
            worker = None
    try:
        yield
    finally:
        if worker is not None:
            try:
                from backend.services.round3_worker import stop_embedded_worker

                stop_embedded_worker()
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


class _PayloadTooLargeError(Exception):
    pass


class _SecurityAndUploadLimitMiddleware:
    """ASGI middleware enforcing POST /applications upload caps (R1-14) and security headers."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        exceeded = False
        response_started = False
        current_settings = get_settings()

        async def _send_with_headers(message):
            nonlocal response_started
            if exceeded:
                return
            if message.get("type") == "http.response.start":
                response_started = True
                headers = list(message.get("headers") or [])
                existing = {name.lower() for name, _ in headers}
                for hdr_name, hdr_val in (
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"DENY"),
                    (b"referrer-policy", b"no-referrer"),
                ):
                    if hdr_name not in existing:
                        headers.append((hdr_name, hdr_val))
                message = {**message, "headers": headers}
            await send(message)

        async def _send_413():
            resp = JSONResponse(
                status_code=413,
                content={"detail": f"File is too large. Maximum size is {current_settings.max_upload_mb} MB."},
                headers={
                    "X-Content-Type-Options": "nosniff",
                    "X-Frame-Options": "DENY",
                    "Referrer-Policy": "no-referrer",
                },
            )
            await resp(scope, receive, send)

        method = str(scope.get("method") or "").upper()
        path = str(scope.get("path") or "").rstrip("/")
        app_receive = receive
        if method == "POST" and path == "/applications":
            max_bytes = (current_settings.max_upload_mb + 1) * 1024 * 1024
            raw_headers = dict(scope.get("headers") or [])
            content_length_raw = raw_headers.get(b"content-length")
            if content_length_raw is not None:
                try:
                    too_large = int(content_length_raw.decode("latin-1")) > max_bytes
                except (ValueError, UnicodeDecodeError):
                    too_large = False
                if too_large:
                    await _send_413()
                    return
            else:
                received_bytes = 0

                async def _bounded_receive():
                    nonlocal received_bytes, exceeded
                    message = await receive()
                    if message.get("type") == "http.request":
                        received_bytes += len(message.get("body") or b"")
                        if received_bytes > max_bytes:
                            exceeded = True
                            raise _PayloadTooLargeError()
                    return message

                app_receive = _bounded_receive

        try:
            await self.app(scope, app_receive, _send_with_headers)
        except _PayloadTooLargeError:
            exceeded = True

        if exceeded and not response_started:
            await _send_413()


app.add_middleware(_SecurityAndUploadLimitMiddleware)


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

# Prometheus /metrics endpoint for Grafana Cloud (optional bearer token via METRICS_TOKEN).
try:
    from prometheus_fastapi_instrumentator import Instrumentator

    _instrumentator = Instrumentator(
        should_group_status_codes=False,
        excluded_handlers=["/metrics", "/health/live"],
    )
    _instrumentator.instrument(app)

    @app.get("/metrics", include_in_schema=False)
    async def prometheus_metrics(request: Request):
        token = (get_settings().metrics_token or "").strip()
        if token:
            auth_header = request.headers.get("authorization", "")
            if auth_header != f"Bearer {token}":
                return JSONResponse(status_code=401, content={"detail": "Unauthorized"})
        from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
        from fastapi.responses import Response

        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)
except ImportError:
    logger.info("prometheus-fastapi-instrumentator not installed; /metrics disabled.")


@app.get("/", tags=["root"])
async def root() -> dict:
    return {
        "name": "Resume Screener API",
        "version": "2.0.0",
        "status": "ok",
        "docs": "/docs",
    }
