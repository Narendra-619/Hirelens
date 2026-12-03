FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive
ENV PYTHONPATH=/opt/runner
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV HOME=/tmp
ENV TMPDIR=/tmp
# Defence in depth: the local harness refuses to run without this marker.
ENV HIRELENS_SANDBOX_CONTAINER=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        python3 \
        nodejs \
        default-jdk-headless \
        gcc \
        g++ \
        libc6-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/runner

COPY backend/__init__.py /opt/runner/backend/__init__.py
COPY backend/services/__init__.py /opt/runner/backend/services/__init__.py
COPY backend/services/code_executor.py /opt/runner/backend/services/code_executor.py
COPY sandbox/entrypoint.py /opt/runner/entrypoint.py

USER 65534:65534

ENTRYPOINT ["python3", "/opt/runner/entrypoint.py"]
