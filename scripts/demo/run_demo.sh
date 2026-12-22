#!/usr/bin/env bash
# One command for the hackathon demo: build and start PULSEAI on this machine, replay four
# public recordings through the dashboard in Chromium with every outside request blocked,
# record each run, then stop the stack.
#
#   bash scripts/demo/run_demo.sh            # 1 recorded run -> out/demo, out/shots
#   RUNS=5 bash scripts/demo/run_demo.sh     # gate run (5/5 must pass)
#   KEEP=1 bash scripts/demo/run_demo.sh     # leave the dashboard up on http://localhost:8080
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
val() { grep -E "^$1=" .env | head -1 | cut -d= -f2- | awk '{print $1}'; }

if [ ! -f .env ]; then
  key=$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')
  idk=$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')
  sed -e "s|^PULSEAI_API_KEY=.*|PULSEAI_API_KEY=$key|" \
      -e "s|^PULSEAI_ID_KEY=.*|PULSEAI_ID_KEY=$idk|" \
      -e "s|^VITE_PULSEAI_API_KEY=.*|VITE_PULSEAI_API_KEY=$key|" \
      -e "s|^CORS_ALLOW_ORIGINS=.*|CORS_ALLOW_ORIGINS=http://localhost:$UI|" \
      -e "s|^VITE_BACKEND_URL=.*|VITE_BACKEND_URL=http://localhost:$API|" .env.example > .env
  echo "Created .env with fresh local demo keys (the dashboard key is visible in its bundle:"
  echo "keep port $UI on localhost, as docker-compose.prod.yml does)."
fi
KEY="$(val PULSEAI_API_KEY)"
if [ -n "$KEY" ] && [ "$(val VITE_PULSEAI_API_KEY)" != "$KEY" ]; then
  echo "VITE_PULSEAI_API_KEY in .env differs from PULSEAI_API_KEY: the dashboard would get 401s." >&2
  exit 2
fi

# shellcheck disable=SC2086
COMPOSE=(docker compose -f docker-compose.prod.yml ${COMPOSE_EXTRA:-})
if [ "${BUILD:-1}" = 1 ]; then "${COMPOSE[@]}" up --build -d --wait; else "${COMPOSE[@]}" up --no-build -d --wait; fi
cleanup() { [ "${KEEP:-0}" = 1 ] && echo "Dashboard: http://localhost:$UI" || "${COMPOSE[@]}" down; }
trap cleanup EXIT

PY="${PYTHON:-python3}"
if ! "$PY" -c 'import playwright' 2>/dev/null; then
  if [ ! -x .venv-demo/bin/python ]; then
    python3 -m venv .venv-demo
    .venv-demo/bin/pip install -q playwright
    .venv-demo/bin/python -m playwright install chromium
  fi
  PY=.venv-demo/bin/python
fi
"$PY" scripts/demo/replay_demo.py --dashboard "http://localhost:$UI" --backend "http://localhost:$API" \
  --api-key "$KEY" --runs "$RUNS" --video out/demo --shots out/shots --out out/demo/run.json
