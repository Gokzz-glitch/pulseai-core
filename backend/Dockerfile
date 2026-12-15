# Use the same Python and Debian release as the other private services.
FROM python:3.12-slim-trixie AS packages
RUN apt-get update && apt-get -y --no-install-recommends upgrade \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PULSEAI_AUDIT_LOG_PATH=/app/audit/pulseai_audit.log

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends tini \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd --system appgroup \
    && useradd --system --gid appgroup --create-home appuser

COPY requirements.txt .
RUN pip install --upgrade pip \
    && pip install -r requirements.txt

COPY --chown=appuser:appgroup . .
# The audit log must be writable by the unprivileged user (it defaulted to /audit before).
RUN mkdir -p /seed/audit && chmod 0700 /seed/audit && touch /seed/audit/.keep

# Validate the installed distributions before removing the build-time installer.
RUN python -m pip check && python -m pip uninstall -y pip

# Only the checked application and installed packages cross the build boundary.
FROM cgr.dev/chainguard/wolfi-base@sha256:bfabb3bc945076de490603cd5bd0592c5cc1ae32b5f98450816754a08bd0ab3b AS runtime
RUN mkdir -p /runtime && apk add --no-commit-hooks --root /runtime --initdb --no-cache --keys-dir /etc/apk/keys --repositories-file /etc/apk/repositories python-3.12 ca-certificates-bundle wolfi-baselayout libstdc++ libgomp && ldconfig -r /runtime && test -s /runtime/etc/ld.so.cache && ln -sf python3.12 /runtime/usr/bin/python
FROM scratch
COPY --from=runtime /runtime/ /
ENV PATH=/usr/local/bin:/usr/bin:/bin
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app:/usr/lib/python3.12/site-packages
WORKDIR /app
COPY --from=packages /usr/local/lib/python3.12/site-packages/ /usr/lib/python3.12/site-packages/
COPY --from=packages /app/ /app/
COPY --from=packages --chown=65532:65532 /seed/ /app/
ENV PULSEAI_AUDIT_LOG_PATH=/app/audit/pulseai_audit.log
USER 65532:65532

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).close()"]

# One worker: the ECG buffer, the latest result, the device connection and the
# WebSocket clients live in process memory, so a second worker would hold a second,
# disconnected copy (a dashboard on one worker never saw strips arriving on the other).
CMD ["python","-m","uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
