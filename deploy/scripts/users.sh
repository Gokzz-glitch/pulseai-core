#!/usr/bin/env bash
# Manage the dashboard users of the Docker stack without installing Python packages on the host:
# runs scripts/pulseai_users.py in the backend image, with no network, on deploy/secrets/api.
#
#   deploy/scripts/users.sh add alice --role operator      # asks for the password twice, no echo
#   deploy/scripts/users.sh list
#   deploy/scripts/users.sh remove alice                   # takes effect on the next request
#
# Environment: PULSEAI_SECRETS_DIR (default <repo>/deploy/secrets), PULSEAI_BACKEND_IMAGE and
# PULSEAI_IMAGE_TAG (same meaning as in docker-compose.prod.yml). Build the image first.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
if [ $# -eq 0 ] || [ "$1" = -h ]; then sed -n '2,/^set -euo/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'; exit 2; fi
dir="${PULSEAI_SECRETS_DIR:-$repo/deploy/secrets}/api"
[ -f "$dir/users.json" ] || { echo "users: $dir/users.json not found; run deploy/scripts/init-secrets.sh first" >&2; exit 1; }
dir="$(cd "$dir" && pwd)"
tty=(); if [ -t 0 ]; then tty=(-t); fi
# Runs as you, with the group that owns the directory, so the file stays yours and group-readable.
exec docker run --rm -i ${tty[@]+"${tty[@]}"} --network none --read-only --tmpfs /tmp --cap-drop ALL \
  --security-opt no-new-privileges:true --user "$(id -u):$(stat -c %g "$dir")" -e PYTHONPATH=/app \
  -v "$repo/scripts/pulseai_users.py:/app/scripts/pulseai_users.py:ro" -v "$dir:/secrets" \
  "${PULSEAI_BACKEND_IMAGE:-pulseai-backend}:${PULSEAI_IMAGE_TAG:-local}" \
  python /app/scripts/pulseai_users.py --file /secrets/users.json "$@"
