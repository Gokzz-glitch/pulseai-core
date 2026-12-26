# PULSEAI backend image: two stages, so no pip cache or build tooling reaches runtime.
#
# Built and run on Linux x86_64 (Docker Engine 29.10.1, 2026-12-22); scripts/compose_smoke.sh repeats
# that. Run deploy/scripts/stage-release.sh first: without release_data/ production refuses to start.
#
# Base image: Python 3.12 (security fixes until October 2028) on Debian 13, pinned to one exact build.
# Until 2026-12-23 this was Python 3.10, which gets no fixes any more. numpy and scipy did not move, and
# the published QRS and AF numbers came out the same (docs/regulatory/soup-register.md, R-1).
# Move the pin: python scripts/image_pins.py --update, then rebuild and scripts/scan_images.sh.

# ---------------------------------------------------------------------------------------
FROM python:3.12-slim-trixie@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14 AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /build
RUN python -m venv --without-pip /opt/venv

# Only the lock is copied here, so this layer is rebuilt only when dependencies change. Every file pip
# downloads must match a sha256 in it; an unlisted package fails the build. paho-mqtt 1.6.1 ships only
# as source and is pure Python, so no compiler is needed.
COPY requirements.lock .
RUN pip --python /opt/venv/bin/python install --require-hashes -r requirements.lock

# ---------------------------------------------------------------------------------------
FROM python:3.12-slim-trixie@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14 AS runtime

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
# The two record files go to folders this image's user owns (created below). The code's own default for the
# consent ledger would be /consent, which that user cannot create, and then no consent can be recorded.
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONHASHSEED=random \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    PULSEAI_AUDIT_LOG_PATH=/app/audit/pulseai_audit.log \
    PULSEAI_CONSENT_LEDGER_PATH=/app/consent/consent_ledger.jsonl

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
    && mkdir -p /app/audit /app/consent /anchor \
    && chown 10001:10001 /app/audit /app/consent /anchor \
    && chmod 0750 /app/audit /app/consent /anchor

# Last, because it removes apt and useradd: everything in the base image that the API never runs.
COPY slim_runtime.sh /tmp/slim_runtime.sh
RUN sh /tmp/slim_runtime.sh && rm /tmp/slim_runtime.sh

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
