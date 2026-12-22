#!/usr/bin/env bash
# Run PULSEAI on this machine WITHOUT Docker: backend (one uvicorn worker) + the built dashboard
# on a tiny static server, both on 127.0.0.1. Idempotent, no sudo, stops cleanly on Ctrl-C.
#
#   bash scripts/run_local.sh                 # build if needed, start, stay up until Ctrl-C
#   bash scripts/run_local.sh --check         # dry run: print the plan, change nothing
#   bash scripts/run_local.sh --smoke         # start, check /health on both, stop (exit 0 = works)
#
# Options (environment variable in brackets):
#   --mode development|production   [PULSEAI_DEPLOYMENT_ENV]  production refuses root and turns on the
#                                   backend's production checks; set PULSEAI_FIDUCIARY_NAME and
#                                   PULSEAI_GRIEVANCE_CONTACT or the server refuses consent (HTTP 503)
#   --api-port N / --ui-port N      [PULSEAI_API_PORT 8000 / PULSEAI_UI_PORT 8080]  the next free port is used
#   --state-dir DIR                 [PULSEAI_LOCAL_DIR .local-run]  users, secrets, logs, built dashboard
#   --users-file FILE               use this users file (scripts/pulseai_users.py) instead of a throwaway one
#   --no-build / --dist DIR         serve an already built dashboard (built with VITE_BACKEND_URL=http://127.0.0.1:<api port>)
#   --timeout S                     seconds to wait for health (default 90)
#   PULSEAI_VENV=/path/to/venv      reuse an existing virtualenv (skips venv creation and pip install)
#   PYTHON=python3.11               interpreter used to create the venv
#
# The first run creates .venv-local (uv if installed, else python -m venv), installs
# backend/requirements.txt, runs npm ci and the Vite build. A throwaway user "demo" (role operator)
# and its random password are written to <state dir>/credentials.txt (mode 0600). Nothing here is
# hardened for a network: see docs/ops/local-run.md ("What is NOT secure").
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODE="${PULSEAI_DEPLOYMENT_ENV:-development}"
CHECK=0; SMOKE=0; NO_BUILD=0; DIST=""; TIMEOUT=90; USERS_FILE=""
API_PORT="${PULSEAI_API_PORT:-8000}"; UI_PORT="${PULSEAI_UI_PORT:-8080}"
STATE="${PULSEAI_LOCAL_DIR:-$ROOT/.local-run}"
PIDS=()

usage() { sed -n '2,/^set -euo/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'; }
die() { echo "run_local: $*" >&2; exit 2; }

while [ $# -gt 0 ]; do
  case "$1" in
    --check) CHECK=1 ;;
    --smoke) SMOKE=1 ;;
    --no-build) NO_BUILD=1 ;;
    --mode) MODE="${2:?--mode needs a value}"; shift ;;
    --api-port) API_PORT="${2:?}"; shift ;;
    --ui-port) UI_PORT="${2:?}"; shift ;;
    --state-dir) STATE="${2:?}"; shift ;;
    --users-file) USERS_FILE="${2:?}"; shift ;;
    --dist) DIST="${2:?}"; NO_BUILD=1; shift ;;
    --timeout) TIMEOUT="${2:?}"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "unknown option: $1 (try --help)" ;;
  esac
  shift
done

case "$MODE" in development|production) ;; *) die "--mode must be development or production, not '$MODE'" ;; esac
case "$API_PORT$UI_PORT$TIMEOUT" in *[!0-9]*) die "ports and --timeout must be whole numbers" ;; esac
if [ "$MODE" = production ] && [ "$(id -u)" = 0 ]; then die "refusing to run in production mode as root; use an unprivileged user"; fi

pick_python() {
  local c
  for c in "${PYTHON:-}" python3.12 python3.11 python3.10 python3; do
    [ -n "$c" ] && command -v "$c" >/dev/null 2>&1 || continue
    if "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then command -v "$c"; return 0; fi
  done
  return 1
}
PY0="$(pick_python)" || die "Python 3.10 or newer not found (install it, or set PYTHON=/path/to/python3.10+)"

free_port() {  # free_port START [SKIP]: first free loopback port from START
  "$PY0" - "$1" "${2:-0}" <<'PY'
import socket, sys
start, skip = int(sys.argv[1]), int(sys.argv[2])
for p in range(start, start + 100):
    if p == skip:
        continue
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", p)); s.close(); print(p); sys.exit(0)
    except OSError:
        s.close()
sys.exit(1)
PY
}
API_WANT="$API_PORT"; UI_WANT="$UI_PORT"
API_PORT="$(free_port "$API_PORT")" || die "no free port near $API_WANT"
UI_PORT="$(free_port "$UI_PORT" "$API_PORT")" || die "no free port near $UI_WANT"
API_URL="http://127.0.0.1:$API_PORT"; UI_URL="http://127.0.0.1:$UI_PORT"

if [ -z "$DIST" ]; then DIST="$STATE/dist"; fi
if [ "$NO_BUILD" = 0 ]; then
  command -v node >/dev/null 2>&1 && command -v npm >/dev/null 2>&1 || die "node/npm not found (needed once to build the dashboard; or use --dist DIR with a prebuilt dashboard)"
fi
VENV="${PULSEAI_VENV:-$ROOT/.venv-local}"

if [ "$CHECK" = 1 ]; then
  cat <<EOF
run_local --check (dry run, nothing is created or installed)
  mode            $MODE
  python          $PY0 ($("$PY0" -c 'import sys; print(sys.version.split()[0])'))
  virtualenv      $VENV $( [ -n "${PULSEAI_VENV:-}" ] && echo "(reused, no install)" || { [ -x "$VENV/bin/python" ] && echo "(exists)" || echo "(will be created)"; } )
  backend         $API_URL  (wanted port $API_WANT)
  dashboard       $UI_URL  (wanted port $UI_WANT), served from $DIST $( [ "$NO_BUILD" = 1 ] && echo "(prebuilt)" || echo "(built with npm ci + vite build)" )
  state dir       $STATE
  users           ${USERS_FILE:-$STATE/users.json (throwaway user "demo", password in $STATE/credentials.txt)}
  node            $(command -v node >/dev/null 2>&1 && node --version || echo "not found")
  health timeout  ${TIMEOUT}s
OK
EOF
  exit 0
fi

mkdir -p "$STATE"; chmod 700 "$STATE" 2>/dev/null || true
cleanup() {
  trap - EXIT INT TERM
  local p
  for p in "${PIDS[@]:-}"; do [ -n "$p" ] && kill "$p" 2>/dev/null || true; done
  wait 2>/dev/null || true
  rm -f "$STATE/ready.env"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

hash_of() { "$PY0" -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$1"; }

# --- python environment -------------------------------------------------------------------
if [ -n "${PULSEAI_VENV:-}" ]; then
  [ -x "$VENV/bin/python" ] || die "PULSEAI_VENV=$VENV has no bin/python"
else
  want="$(hash_of "$ROOT/backend/requirements.txt")"
  if [ ! -x "$VENV/bin/python" ]; then
    echo "creating $VENV"
    if command -v uv >/dev/null 2>&1; then uv venv --python "$PY0" "$VENV" >/dev/null; else "$PY0" -m venv "$VENV"; fi
  fi
  if [ "$(cat "$VENV/.requirements.sha256" 2>/dev/null || true)" != "$want" ]; then
    echo "installing backend/requirements.txt (a few minutes the first time; needs the network once)"
    if command -v uv >/dev/null 2>&1; then uv pip install -q --python "$VENV/bin/python" -r "$ROOT/backend/requirements.txt"
    else "$VENV/bin/python" -m pip install -q -r "$ROOT/backend/requirements.txt"; fi
    printf '%s' "$want" > "$VENV/.requirements.sha256"
  fi
fi
VPY="$VENV/bin/python"
"$VPY" -c 'import fastapi, uvicorn' 2>/dev/null || die "$VENV lacks fastapi/uvicorn: delete it and run again"

# --- secrets and a throwaway user ---------------------------------------------------------
secret() { [ -s "$STATE/$1" ] || (umask 077; "$VPY" -c 'import secrets; print(secrets.token_urlsafe(48))' > "$STATE/$1"); cat "$STATE/$1"; }
TOKEN_SECRET="$(secret token_secret)"; ID_KEY="$(secret id_key)"
if [ -z "$USERS_FILE" ]; then
  USERS_FILE="$STATE/users.json"
  if [ ! -s "$USERS_FILE" ]; then
    pw="$("$VPY" -c 'import secrets; print(secrets.token_urlsafe(12))')"
    printf '%s\n' "$pw" | "$VPY" "$ROOT/scripts/pulseai_users.py" --file "$USERS_FILE" add demo --role operator --password-stdin >/dev/null
    (umask 077; printf 'username=demo\npassword=%s\n' "$pw" > "$STATE/credentials.txt")
  fi
fi

# --- dashboard ------------------------------------------------------------------------------
if [ "$NO_BUILD" = 0 ]; then
  stamp="$STATE/dist.stamp"; sig="$API_URL|$(hash_of "$ROOT/frontend/package-lock.json")"
  if [ ! -f "$DIST/index.html" ] || [ "$(cat "$stamp" 2>/dev/null || true)" != "$sig" ] || [ -n "$(find "$ROOT/frontend/src" "$ROOT/frontend/index.html" -newer "$stamp" 2>/dev/null | head -1)" ]; then
    echo "building the dashboard for $API_URL"
    ( cd "$ROOT/frontend"
      if [ ! -d node_modules ] || [ package-lock.json -nt node_modules/.package-lock.json ]; then npm ci --no-audit --no-fund; fi
      VITE_BACKEND_URL="$API_URL" npm run build -- --outDir "$DIST" --emptyOutDir )
    printf '%s' "$sig" > "$stamp"
  fi
fi
[ -f "$DIST/index.html" ] || die "$DIST/index.html not found"

# --- start ----------------------------------------------------------------------------------
if [ "$MODE" = production ] && { [ -z "${PULSEAI_FIDUCIARY_NAME:-}" ] || [ -z "${PULSEAI_GRIEVANCE_CONTACT:-}" ]; }; then
  echo "warning: PULSEAI_FIDUCIARY_NAME / PULSEAI_GRIEVANCE_CONTACT not set: production mode will refuse every consent (HTTP 503)" >&2
fi
( cd "$ROOT/backend" && exec env \
    PULSEAI_DEPLOYMENT_ENV="$MODE" PULSEAI_USERS_FILE="$USERS_FILE" PULSEAI_TOKEN_SECRET="$TOKEN_SECRET" PULSEAI_ID_KEY="$ID_KEY" \
    CORS_ALLOW_ORIGINS="$UI_URL,http://localhost:$UI_PORT" \
    PULSEAI_AUDIT_LOG_PATH="$STATE/audit/pulseai_audit.log" PULSEAI_CONSENT_LEDGER_PATH="$STATE/consent/consent_ledger.jsonl" \
    "$VPY" -m uvicorn main:app --host 127.0.0.1 --port "$API_PORT" --workers 1 --no-server-header ) > "$STATE/backend.log" 2>&1 &
PIDS+=("$!")
"$VPY" "$ROOT/scripts/demo/static_server.py" --root "$DIST" --port "$UI_PORT" --bind 127.0.0.1 > "$STATE/dashboard.log" 2>&1 &
PIDS+=("$!")

http_ok() { "$VPY" -c 'import sys, urllib.request; urllib.request.urlopen(sys.argv[1], timeout=2)' "$1" 2>/dev/null; }
for url in "$API_URL/health" "$UI_URL/"; do
  n=0
  until http_ok "$url"; do
    n=$((n + 1))
    for p in "${PIDS[@]}"; do
      kill -0 "$p" 2>/dev/null || { echo "run_local: a process exited early; last backend log lines:" >&2; tail -n 15 "$STATE/backend.log" >&2; exit 1; }
    done
    [ "$n" -lt "$TIMEOUT" ] || { echo "run_local: $url not healthy after ${TIMEOUT}s (log: $STATE/backend.log)" >&2; exit 1; }
    sleep 1
  done
done

{
  echo "API_URL=$API_URL"; echo "UI_URL=$UI_URL"; echo "MODE=$MODE"; echo "USERS_FILE=$USERS_FILE"
  [ -f "$STATE/credentials.txt" ] && echo "CREDENTIALS=$STATE/credentials.txt"
  echo "STATE_DIR=$STATE"
} > "$STATE/ready.env"
echo "PULSEAI ($MODE) is up: dashboard $UI_URL   backend $API_URL"
[ -f "$STATE/credentials.txt" ] && echo "sign in with the user and password in $STATE/credentials.txt"
if [ "$SMOKE" = 1 ]; then echo "smoke test passed: /health and the dashboard answered; stopping"; exit 0; fi
echo "Ctrl-C stops both."
while :; do
  for p in "${PIDS[@]}"; do kill -0 "$p" 2>/dev/null || { echo "run_local: a process exited; see $STATE/*.log" >&2; exit 1; }; done
  sleep 2
done
