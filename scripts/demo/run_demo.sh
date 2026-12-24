#!/usr/bin/env bash
# One command for the demo: start PULSEAI on this machine, then replay four public recordings through
# the dashboard in Chromium the way a user does (sign in, consent, person details, replay) with every
# outside request blocked, record each run, and stop the stack.
#
#   bash scripts/demo/run_demo.sh                 # Docker (compose v2): 1 recorded run -> out/demo, out/shots
#   NO_DOCKER=1 bash scripts/demo/run_demo.sh     # no Docker: scripts/run_local.sh (venv, node build, uvicorn)
#   RUNS=5 bash scripts/demo/run_demo.sh          # gate run (5/5 must pass)
#   KEEP=1 bash scripts/demo/run_demo.sh          # leave the dashboard up (credentials: see the printed path)
#   BUILD=0 bash scripts/demo/run_demo.sh         # Docker only: no rebuild, use the images already built
#
# There is no shared API key and none is built into the dashboard: a throwaway users file and random
# secrets are generated (Docker: .demo/, no Docker: .local-run/ or PULSEAI_LOCAL_DIR). Optional:
# PULSEAI_UI_PORT, PULSEAI_NAME, COMPOSE_EXTRA="-f other.yml", PYTHON (interpreter that has Playwright),
# PULSEAI_CHROMIUM (path to Chrome/Chromium; otherwise Playwright's own browser is installed once),
# PULSEAI_VENV (NO_DOCKER: reuse a virtualenv that already has backend/requirements.txt), VIDEO_DIR= (empty: no screen recording).
set -euo pipefail
cd "$(dirname "$0")/../.."
RUNS="${RUNS:-1}"
UI="${PULSEAI_UI_PORT:-8080}"
OUTDIR="${OUTDIR:-out}"
VIDEO_DIR="${VIDEO_DIR-$OUTDIR/demo}"   # screen recording needs Playwright's ffmpeg; VIDEO_DIR= (empty) turns it off

bash scripts/demo/preflight.sh || { echo; echo "run_demo: fix the NO-GO items above first." >&2; exit 1; }

if [ "${NO_DOCKER:-0}" = 1 ]; then
  STATE="${PULSEAI_LOCAL_DIR:-$PWD/.local-run}"
  rm -f "$STATE/ready.env"
  bash scripts/run_local.sh --state-dir "$STATE" > "$OUTDIR.local-run.log" 2>&1 &
  LPID=$!
  cleanup() { if [ "${KEEP:-0}" = 1 ]; then echo "Left running (stop with: kill $LPID). Credentials: $STATE/credentials.txt"; else kill "$LPID" 2>/dev/null || true; wait "$LPID" 2>/dev/null || true; fi; }
  trap cleanup EXIT
  n=0
  until [ -f "$STATE/ready.env" ]; do
    kill -0 "$LPID" 2>/dev/null || { echo "run_local.sh exited early:" >&2; tail -n 20 "$OUTDIR.local-run.log" >&2; exit 1; }
    n=$((n + 1)); [ "$n" -lt 600 ] || { echo "run_local.sh not ready after 10 minutes" >&2; exit 1; }
    sleep 1
  done
  # shellcheck disable=SC1091
  . "$STATE/ready.env"
  DASH="$UI_URL"; BACK="$API_URL"; CRED="$CREDENTIALS"
else
  D=".demo"; mkdir -p "$D"; chmod 700 "$D"
  export PULSEAI_SECRETS_DIR="$PWD/$D/secrets" PULSEAI_ENV_FILE="$PWD/$D/.env" COMPOSE_ENV_FILES="$PWD/$D/.env"
  deploy/scripts/init-secrets.sh -d "$PULSEAI_SECRETS_DIR" -e "$PULSEAI_ENV_FILE" >/dev/null
  cat > "$D/compose.demo.yml" <<'YML'
# Demo only: the privacy notice needs a named responsible party and grievance contact or production
# mode refuses consent (HTTP 503). These placeholders are NOT a real deployer.
services:
  backend:
    environment:
      PULSEAI_FIDUCIARY_NAME: "Local demo (no real deployer)"
      PULSEAI_GRIEVANCE_CONTACT: "none (local demo)"
YML
  export CORS_ALLOW_ORIGINS="http://localhost:$UI"
  read -r -a EXTRA <<< "${COMPOSE_EXTRA:-}"
  COMPOSE=(docker compose -f docker-compose.prod.yml -f "$D/compose.demo.yml" ${EXTRA[@]:+"${EXTRA[@]}"})
  if [ "${BUILD:-1}" = 1 ]; then deploy/scripts/stage-release.sh; "${COMPOSE[@]}" build; fi
  if [ ! -s "$D/credentials.txt" ]; then
    pw="$(python3 -c 'import secrets; print(secrets.token_urlsafe(12))')"
    printf '%s\n' "$pw" | deploy/scripts/users.sh add demo --role operator --password-stdin
    (umask 077; printf 'username=demo\npassword=%s\n' "$pw" > "$D/credentials.txt")
  fi
  cleanup() { if [ "${KEEP:-0}" = 1 ]; then echo "Dashboard: http://localhost:$UI  (credentials: $D/credentials.txt)"; else "${COMPOSE[@]}" down; fi; }
  trap cleanup EXIT
  "${COMPOSE[@]}" up --no-build -d --wait
  DASH="http://localhost:$UI"; BACK="$DASH"; CRED="$D/credentials.txt"   # nginx proxies /api and /ws on the UI port
fi

PY="${PYTHON:-python3}"
if ! "$PY" -c 'import playwright' 2>/dev/null; then
  if [ ! -x .venv-demo/bin/python ]; then
    python3 -m venv .venv-demo
    .venv-demo/bin/pip install -q --require-hashes -r scripts/demo/requirements-browser.lock
  fi
  PY=.venv-demo/bin/python
fi
CHROME="${PULSEAI_CHROMIUM:-$(python3 -c 'import os, sys; sys.path.insert(0, "scripts/demo"); import preflight; print(preflight.find_chromium(os.environ) or "")')}"
if [ -z "$CHROME" ]; then "$PY" -m playwright install chromium; fi   # network needed once
"$PY" scripts/demo/replay_demo.py --dashboard "$DASH" --backend "$BACK" --credentials "$CRED" ${CHROME:+--chromium "$CHROME"} \
  --runs "$RUNS" ${VIDEO_DIR:+--video "$VIDEO_DIR"} --shots "$OUTDIR/shots" --out "$OUTDIR/demo/run.json"
