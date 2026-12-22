#!/usr/bin/env bash
# Run the documented Docker setup end to end with throwaway secrets, check it, and remove it again:
#   init-secrets.sh -> build -> users.sh -> provision a device -> docker-compose.prod.yml with the broker
#   -> scripts/compose_smoke.py (sign-in, consent, analysis, replay, device frames over MQTT TLS,
#      revocation, audit chain across a restart) -> backup, wipe, restore.
#
#   scripts/compose_smoke.sh              # builds the images first
#   scripts/compose_smoke.sh --no-build   # uses the images that exist
#   KEEP=1 scripts/compose_smoke.sh       # leave the stack up; the printed line removes it
#
# It never touches a real deployment: its own project, container, volume and directory names
# (pulseai-smoke), its own secrets, loopback ports 18080 and 18883. The responsible party it sets
# is a placeholder, so consent recorded here means nothing.
# Optional: SMOKE_UI_PORT, SMOKE_MQTT_PORT, COMPOSE_EXTRA="-f other.yml" (e.g. build proxy settings).
# Needs docker with compose v2, openssl, python3 (standard library only) and GNU tar; reading the
# volumes for the backup check needs root, and that check is skipped otherwise.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
BUILD=1
case "${1:-}" in "") ;; --no-build) BUILD=0 ;; *) sed -n '2,/^set -euo/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//' >&2; exit 2 ;; esac

NAME=pulseai-smoke
WORK="$(mktemp -d "${TMPDIR:-/tmp}/pulseai-smoke.XXXXXX")"
UI="${SMOKE_UI_PORT:-18080}"
export PULSEAI_NAME="$NAME" COMPOSE_PROJECT_NAME="$NAME" COMPOSE_ENV_FILES="$WORK/.env" COMPOSE_PROFILES=with-broker
export PULSEAI_ENV_FILE="$WORK/.env" PULSEAI_SECRETS_DIR="$WORK/secrets"
export PULSEAI_UI_PORT="$UI" PULSEAI_MQTT_PUBLISHED_PORT="${SMOKE_MQTT_PORT:-18883}"
export CORS_ALLOW_ORIGINS="http://localhost:$UI"
read -r -a EXTRA <<< "${COMPOSE_EXTRA:-}"
dc() { docker compose -f docker-compose.prod.yml ${EXTRA[@]:+"${EXTRA[@]}"} "$@"; }
step() { printf '\n== %s\n' "$*"; }

if [ -n "$(docker ps -aq --filter "label=com.docker.compose.project=$NAME")" ]; then
  echo "compose_smoke: containers of an earlier run exist; remove them: docker compose -p $NAME down -v" >&2
  rm -rf "$WORK"; exit 1
fi
finish() {
  rc=$?
  if [ "$rc" -ne 0 ]; then
    echo "--- last log lines ---" >&2; dc ps -a >&2 || true; dc logs --tail 15 --no-log-prefix >&2 || true
  fi
  if [ "${KEEP:-0}" = 1 ]; then
    echo "Left running: http://localhost:$UI  Remove: docker compose -p $NAME down -v && rm -rf $WORK"
  else
    dc down -v --remove-orphans >/dev/null 2>&1 || true
    docker volume rm "$NAME-audit" "$NAME-consent" "$NAME-anchor" "$NAME-mqtt-data" >/dev/null 2>&1 || true
    rm -rf "$WORK"
  fi
  [ "$rc" -eq 0 ] && echo "compose_smoke: PASS" || echo "compose_smoke: FAIL" >&2
  exit "$rc"
}
trap finish EXIT

step "secrets (deploy/scripts/init-secrets.sh)"
deploy/scripts/init-secrets.sh -n broker.smoke.test -d "$WORK/secrets" -e "$WORK/.env" > "$WORK/init.log"
sed -i 's/^PULSEAI_FIDUCIARY_NAME=.*/PULSEAI_FIDUCIARY_NAME=Smoke test (no real deployer)/;
        s/^PULSEAI_GRIEVANCE_CONTACT=.*/PULSEAI_GRIEVANCE_CONTACT=none (smoke test)/' "$WORK/.env"

if [ "$BUILD" = 1 ]; then
  step "images"
  deploy/scripts/stage-release.sh
  dc build
fi

step "users and one device"
for u in admin:admin operator:operator leaver:viewer; do
  pw="$(openssl rand -hex 12)"
  printf '%s\n' "$pw" | deploy/scripts/users.sh add "smoke-${u%%:*}" --role "${u##*:}" --password-stdin
  printf '%s=%s\n' "${u%%:*}" "$pw" >> "$WORK/passwords"
done
provision() { python3 scripts/provision_device.py --keys-file "$WORK/secrets/api/device_keys.json" --passwd-file "$WORK/secrets/broker/passwd" "$@"; }
provision --device-id smoke-01 --secrets-h "$WORK/smoke-01.h" --mqtt-host broker.smoke.test >/dev/null 2>&1

step "start"
dc up -d --no-build --wait
dc exec -T frontend nginx -t
export SMOKE_WORK="$WORK"
smoke() { python3 scripts/compose_smoke.py --url "http://127.0.0.1:$UI" --name "$NAME" --work "$WORK" "$1"; }

step "checks on the running stack"
smoke main

step "restart: the audit chain, receipts and consent survive"
dc restart backend >/dev/null
dc up -d --no-build --wait >/dev/null 2>&1
smoke after-restart

if [ "$(id -u)" -eq 0 ]; then
  step "backup, wipe, restore"
  deploy/scripts/backup-volumes.sh -q -o "$WORK/backups" >/dev/null
  dc rm -sf backend frontend >/dev/null 2>&1
  docker volume rm "$NAME-audit" "$NAME-consent" "$NAME-anchor" >/dev/null
  deploy/scripts/restore-volumes.sh "$WORK"/backups/pulseai-backup-*
  dc up -d --no-build --wait >/dev/null 2>&1
  smoke after-restore
else
  step "backup and restore: SKIPPED (needs root to read the volumes)"
fi
