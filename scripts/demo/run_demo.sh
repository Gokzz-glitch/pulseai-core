#!/usr/bin/env bash
# One command for the hackathon demo: build and start PULSEAI on this machine, replay four
# public recordings through the dashboard in Chromium with every outside request blocked,
# record each run, then stop the stack.
#
#   bash scripts/demo/run_demo.sh            # 1 recorded run -> out/demo, out/shots
#   RUNS=5 bash scripts/demo/run_demo.sh     # gate run (5/5 must pass)
#   KEEP=1 bash scripts/demo/run_demo.sh     # keep the local containers warm for a rerun
#   BUILD=0 bash scripts/demo/run_demo.sh    # no rebuild: use the images already built (no internet)
#
# Optional: PULSEAI_UI_PORT, PULSEAI_API_PORT, PULSEAI_NAME (see docker-compose.prod.yml),
# COMPOSE_EXTRA="-f other.yml" for an extra compose file. Needs Docker with compose v2 and
# python3; Playwright + Chromium go into .venv-demo on first use (network needed once).
set -euo pipefail
cd "$(dirname "$0")/../.."
RUNS="${RUNS:-1}"
UI="${PULSEAI_UI_PORT:-8080}"
API="${PULSEAI_API_PORT:-8000}"
GATEWAY="${PULSEAI_REPLAY_PORT:-18081}"
export VITE_BACKEND_URL="http://127.0.0.1:$GATEWAY"
umask 077
PY="${PYTHON:-python3}"
case "${BUILD-1}" in
  0)
    if [ -z "${PYTHON:-}" ] && [ -x .venv-demo/bin/python ]; then
      PY=.venv-demo/bin/python
    fi
    # Fail before touching .env, starting services or attempting any installs.
    if ! "$PY" -B scripts/demo/check_recorder.py; then
      echo "Offline recorder unavailable. Prepare Python, Chromium and video support before rehearsal." >&2
      exit 2
    fi
    ;;
  1)
    if ! "$PY" -c 'import playwright, aiohttp' 2>/dev/null; then
      if [ ! -x .venv-demo/bin/python ]; then
        python3 -m venv .venv-demo
      fi
      .venv-demo/bin/pip install -q playwright aiohttp
      .venv-demo/bin/python -m playwright install chromium
      PY=.venv-demo/bin/python
    fi
    ;;
  *) echo "BUILD must be 0 or 1" >&2; exit 2 ;;
esac
if [ ! -f .env ]; then
  python3 - <<'PYTHON'
from pathlib import Path
import secrets
data = Path('.env.example').read_text()
settings = {'PULSEAI_API_KEY': secrets.token_urlsafe(32), 'PULSEAI_ID_KEY': secrets.token_urlsafe(32)}
with Path('.env').open('x') as dest:
    for line in data.splitlines():
        k = line.partition('=')[0]
        print(k+'='+settings[k] if k in settings else line, file=dest)
PYTHON
fi
export PULSEAI_API_KEY="$(python3 - <<'PYTHON'
from pathlib import Path
for line in Path('.env').read_text().splitlines():
    if line.startswith('PULSEAI_API_KEY='):
        print(line.partition('=')[2].strip())
        break
PYTHON
)"
if [ -z "$PULSEAI_API_KEY" ]; then
  echo 'A private demo API key is required in the local .env file.' >&2
  exit 2
fi

# shellcheck disable=SC2086
COMPOSE=(docker compose -f docker-compose.prod.yml ${COMPOSE_EXTRA:-})
if [ "${BUILD:-1}" = 1 ]; then "${COMPOSE[@]}" up --build -d --wait; else "${COMPOSE[@]}" up --no-build --pull never -d --wait; fi
cleanup() { [ "${KEEP:-0}" = 1 ] && echo "Containers retained. The private replay session closes with the browser." || "${COMPOSE[@]}" down; }
trap cleanup EXIT

"$PY" scripts/demo/replay_demo.py --dashboard "$VITE_BACKEND_URL" --ui "http://127.0.0.1:$UI" --backend "http://127.0.0.1:$API" \
  --runs "$RUNS" --video out/demo --shots out/shots --out out/demo/run.json
