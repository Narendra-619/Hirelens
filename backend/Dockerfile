# Production image for the Resume Screener FastAPI backend.
# Build from the repository root so `.dockerignore` applies and `backend/`
# preserves its package import path:
#
#   docker build -f backend/Dockerfile -t resume-screener-backend:latest .

FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build

COPY backend/requirements.txt ./requirements.txt

RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --upgrade pip \
    && /opt/venv/bin/pip install -r requirements.txt


FROM docker:27-cli AS docker-cli


FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONPATH="/app" \
    PORT=8000

RUN addgroup --system --gid 10001 appgroup \
    && adduser --system --uid 10001 --gid 10001 --no-create-home appuser

WORKDIR /app

COPY --from=docker-cli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=builder /opt/venv /opt/venv
COPY --chown=appuser:appgroup backend /app/backend
COPY --chown=appuser:appgroup sandbox/entrypoint.py /app/sandbox/entrypoint.py

# Ensure writable log directory for RotatingFileHandler / audit logs
RUN mkdir -p /app/backend/logs \
    && chown -R appuser:appgroup /app/backend/logs

USER appuser

EXPOSE 8000

# Liveness check for Docker; point the ALB target group at /health/live
# (or /health/ready if you want traffic gated on Supabase readiness).
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8000\")}/health/live', timeout=3)" || exit 1

CMD ["sh", "-c", "uvicorn backend.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips=*"]
