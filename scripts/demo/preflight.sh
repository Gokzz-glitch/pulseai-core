#!/usr/bin/env bash
# Go / no-go list before a demo: python, node, Chromium, disk, ports, replay-pack hash. No network.
#   bash scripts/demo/preflight.sh [--api-port N] [--ui-port N]
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
for c in "${PYTHON:-}" python3 python; do
  if [ -n "$c" ] && command -v "$c" >/dev/null 2>&1; then exec "$c" "$here/preflight.py" "$@"; fi
done
echo "NO-GO python: no python3 on PATH (install Python 3.10 or newer)" >&2
exit 1
