# PULSEAI backend image: two stages, so no pip cache or build tooling reaches runtime.
#
# NOT built or run in the authoring environment (no Docker daemon there). It was linted
# statically only (tests/test_deploy_static.py). Build it once on a machine with Docker
# before relying on it: docker build -t pulseai-backend:local ./backend
#
# Base image pin: the tag below is an exact Python patch release on Debian 12 (bookworm).
# To pin by digest (recommended for releases), resolve the digest and replace the tag with
# tag@digest in BOTH FROM lines:
#     docker buildx imagetools inspect python:3.10.19-slim-bookworm   # copy "Digest:"
#     FROM python:3.10.19-slim-bookworm@sha256:<digest> AS builder
# Docker Hub's API reported sha256:23f63358922e79a794f71be8f3723c84e5ccca9638af3f74456dc73d6184499e
# for this tag on 2026-12-21; that value was NOT re-checked against the registry manifest.
# Python 3.10 reaches upstream end of life in October 2026: moving to a supported Python needs
# the dependency pins in requirements.txt re-tested first (owner decision, tracked in the docs).

# ---------------------------------------------------------------------------------------
FROM python:3.10.19-slim-bookworm AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /build
RUN python -m venv /opt/venv

# Only requirements.txt is copied here, so this layer is rebuilt only when dependencies change.
# --prefer-binary uses wheels wherever they exist (numpy, scipy, grpcio); paho-mqtt 1.6.1
# ships only an sdist, and it is pure Python, so no compiler is needed for any pin.
COPY requirements.txt .
RUN /opt/venv/bin/pip install --prefer-binary -r requirements.txt

# ---------------------------------------------------------------------------------------
FROM python:3.10.19-slim-bookworm AS runtime

ARG VERSION=dev
ARG REVISION=unknown
ARG BUILD_DATE=unknown

LABEL org.opencontainers.image.title="pulseai-backend" \
      org.opencontainers.image.description="PULSEAI single-lead ECG AF spot-check API (research prototype, not a medical device)" \
      org.opencontainers.image.source="https://github.com/Gokzz-glitch/pulseai-core" \
      org.opencontainers.image.licenses="LicenseRef-Proprietary" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.created="${BUILD_DATE}"

# PYTHONHASHSEED=random is also the interpreter default; it is stated so nobody pins a fixed
# seed later (a fixed seed makes hash-flooding of dict keys predictable).
# HOME points at the /tmp tmpfs so libraries that expect a home directory work on a read-only root.
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONHASHSEED=random \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    PULSEAI_AUDIT_LOG_PATH=/app/audit/pulseai_audit.log

# tini is the only package added: it reaps zombies and forwards SIGTERM to uvicorn.
# curl is deliberately absent (the healthcheck uses Python's urllib).
RUN apt-get update \
    && apt-get install -y --no-install-recommends tini \
    && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*

# Numeric UID/GID so Kubernetes-style runAsNonRoot checks can verify the user without
# resolving /etc/passwd. Data directories are owned by that user; application code is
# owned by root and is therefore NOT writable by the running process.
RUN groupadd --system --gid 10001 pulseai \
    && useradd --system --uid 10001 --gid 10001 --no-create-home \
               --home-dir /nonexistent --shell /usr/sbin/nologin pulseai \
    && mkdir -p /app/audit /app/consent /app/receipts \
    && chown 10001:10001 /app/audit /app/consent /app/receipts \
    && chmod 0750 /app/audit /app/consent /app/receipts

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
COPY . .

USER 10001:10001

EXPOSE 8000

# No curl: urlopen raises on any non-2xx answer or connection error, which exits non-zero.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"]

ENTRYPOINT ["/usr/bin/tini", "--"]
# One worker: the ECG buffer, the latest result, the device connection and the
# WebSocket clients live in process memory, so a second worker would hold a second,
# disconnected copy (a dashboard on one worker never saw strips arriving on the other).
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-server-header"]
