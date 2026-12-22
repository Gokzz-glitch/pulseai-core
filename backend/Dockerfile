# Debian 12 (bookworm): the old 3.10.11 image was bullseye, whose apt repositories
# moved to the archive, so apt-get failed with 404.
FROM python:3.10-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PULSEAI_AUDIT_LOG_PATH=/app/audit/pulseai_audit.log

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl tini \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd --system appgroup \
    && useradd --system --gid appgroup --create-home appuser

COPY requirements.txt .
RUN pip install --upgrade pip \
    && pip install -r requirements.txt

COPY --chown=appuser:appgroup . .
# The audit log must be writable by the unprivileged user (it defaulted to /audit before).
RUN mkdir -p /app/audit && chown appuser:appgroup /app/audit

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD curl -f http://localhost:8000/health || exit 1

ENTRYPOINT ["tini", "--"]
# One worker: the ECG buffer, the latest result, the device connection and the
# WebSocket clients live in process memory, so a second worker would hold a second,
# disconnected copy (a dashboard on one worker never saw strips arriving on the other).
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
