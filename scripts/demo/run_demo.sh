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
# The Docker path was updated for the sign-in flow but has not been run (no Docker where it was written).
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
  PYU="${PYTHON:-python3}"
  secret() { [ -s "$D/$1" ] || (umask 077; python3 -c 'import secrets; print(secrets.token_urlsafe(48))' > "$D/$1"); cat "$D/$1"; }
  if [ ! -s "$D/users.json" ]; then
    pw="$(python3 -c 'import secrets; print(secrets.token_urlsafe(12))')"
    printf '%s\n' "$pw" | "$PYU" scripts/pulseai_users.py --file "$D/users.json" add demo --role operator --password-stdin >/dev/null \
      || { echo "scripts/pulseai_users.py needs the backend dependencies (pip install -r backend/requirements.txt), or use NO_DOCKER=1" >&2; exit 1; }
    (umask 077; printf 'username=demo\npassword=%s\n' "$pw" > "$D/credentials.txt")
  fi
  cat > "$D/compose.demo.yml" <<'YML'
# Demo only: the privacy notice needs a named responsible party and grievance contact or production
# mode refuses consent (HTTP 503). These placeholders are NOT a real deployer.
services:
  backend:
    environment:
      PULSEAI_FIDUCIARY_NAME: "Local demo (no real deployer)"
      PULSEAI_GRIEVANCE_CONTACT: "none (local demo)"
YML
  PULSEAI_TOKEN_SECRET="$(secret token_secret)"; PULSEAI_ID_KEY="$(secret id_key)"; PULSEAI_AUDIT_RECEIPT_KEY="$(secret receipt_key)"
  export PULSEAI_TOKEN_SECRET PULSEAI_ID_KEY PULSEAI_AUDIT_RECEIPT_KEY
  export PULSEAI_USERS_FILE_HOST="$PWD/$D/users.json" CORS_ALLOW_ORIGINS="http://localhost:$UI" VITE_BACKEND_URL="http://localhost:$UI"
  read -r -a EXTRA <<< "${COMPOSE_EXTRA:-}"
  COMPOSE=(docker compose -f docker-compose.prod.yml -f "$D/compose.demo.yml" ${EXTRA[@]:+"${EXTRA[@]}"})
  if [ "${BUILD:-1}" = 1 ]; then "${COMPOSE[@]}" up --build -d --wait; else "${COMPOSE[@]}" up --no-build -d --wait; fi
  cleanup() { if [ "${KEEP:-0}" = 1 ]; then echo "Dashboard: http://localhost:$UI  (credentials: $D/credentials.txt)"; else "${COMPOSE[@]}" down; fi; }
  trap cleanup EXIT
  DASH="http://localhost:$UI"; BACK="$DASH"; CRED="$D/credentials.txt"   # nginx proxies /api and /ws on the UI port
fi

PY="${PYTHON:-python3}"
if ! "$PY" -c 'import playwright' 2>/dev/null; then
  if [ ! -x .venv-demo/bin/python ]; then
    python3 -m venv .venv-demo
    .venv-demo/bin/pip install -q playwright
  fi
  PY=.venv-demo/bin/python
fi
CHROME="${PULSEAI_CHROMIUM:-$(python3 -c 'import os, sys; sys.path.insert(0, "scripts/demo"); import preflight; print(preflight.find_chromium(os.environ) or "")')}"
if [ -z "$CHROME" ]; then "$PY" -m playwright install chromium; fi   # network needed once
"$PY" scripts/demo/replay_demo.py --dashboard "$DASH" --backend "$BACK" --credentials "$CRED" ${CHROME:+--chromium "$CHROME"} \
  --runs "$RUNS" ${VIDEO_DIR:+--video "$VIDEO_DIR"} --shots "$OUTDIR/shots" --out "$OUTDIR/demo/run.json"
