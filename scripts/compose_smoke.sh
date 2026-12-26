#!/usr/bin/env bash
# Run the documented Docker setup end to end with throwaway secrets, check it, and remove it again:
#   init-secrets.sh -> build -> users.sh -> provision a device -> docker-compose.prod.yml with the broker,
#   the HTTPS entrance and deploy/compose.monitoring.yml -> scripts/compose_smoke.py (sign-in, consent,
#   analysis, replay, device frames over MQTT TLS, revocation, HTTPS, alert rules, audit chain across a
#   restart) -> the dashboard in real browsers (scripts/demo/replay_demo.py) -> one real alert arrives ->
#   backup, wipe, restore.
#
#   scripts/compose_smoke.sh              # builds the images first
#   scripts/compose_smoke.sh --no-build   # uses the images that exist
#   KEEP=1 scripts/compose_smoke.sh       # leave the stack up; the printed line removes it
#   BROWSER=0 scripts/compose_smoke.sh    # without the browsers (their image is a 1 GB download)
#
# It never touches a real deployment: its own project, container, volume and directory names
# (pulseai-smoke), its own secrets, loopback ports 18080, 18081, 18443, 18883, 19090 and 19093. The responsible
# party it sets is a placeholder, so consent recorded here means nothing.
# Optional: SMOKE_UI_PORT, SMOKE_HTTP_PORT, SMOKE_HTTPS_PORT, SMOKE_MQTT_PORT, SMOKE_PROMETHEUS_PORT,
# SMOKE_ALERTMANAGER_PORT, COMPOSE_EXTRA="-f other.yml" (e.g. build proxy settings), BROWSER_DOCKER_ARGS (docker run options for the browsers, e.g. a proxy for pip).
# Needs docker with compose v2, openssl, python3 (standard library only) and GNU tar; reading the
# volumes for the backup check needs root, and that check is skipped otherwise.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
BUILD=1
case "${1:-}" in "") ;; --no-build) BUILD=0 ;; *) sed -n '2,/^set -euo/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//' >&2; exit 2 ;; esac

NAME=pulseai-smoke
WORK="$(mktemp -d "${TMPDIR:-/tmp}/pulseai-smoke.XXXXXX")"
UI="${SMOKE_UI_PORT:-18080}"
export PULSEAI_NAME="$NAME" COMPOSE_PROJECT_NAME="$NAME" COMPOSE_ENV_FILES="$WORK/.env" COMPOSE_PROFILES=with-broker,with-tls
export PULSEAI_ENV_FILE="$WORK/.env" PULSEAI_SECRETS_DIR="$WORK/secrets"
export PULSEAI_UI_PORT="$UI" PULSEAI_MQTT_PUBLISHED_PORT="${SMOKE_MQTT_PORT:-18883}"
export PULSEAI_DOMAIN=pulseai.smoke.test PULSEAI_TLS=internal PULSEAI_TLS_BIND_ADDR=127.0.0.1
export PULSEAI_HTTP_PUBLISHED_PORT="${SMOKE_HTTP_PORT:-18081}" PULSEAI_HTTPS_PUBLISHED_PORT="${SMOKE_HTTPS_PORT:-18443}"
export PULSEAI_PROMETHEUS_PORT="${SMOKE_PROMETHEUS_PORT:-19090}" PULSEAI_ALERTMANAGER_PORT="${SMOKE_ALERTMANAGER_PORT:-19093}"
SECURE="https://$PULSEAI_DOMAIN:$PULSEAI_HTTPS_PUBLISHED_PORT"
# Playwright's own image: the three browsers of one release. Same version as scripts/demo/requirements-browser.txt.
BROWSERS=mcr.microsoft.com/playwright/python:v1.65.3-noble@sha256:480ed4660a817474a498c4d4f8cd58871a6d4354e57aa048d8ed53c3f2cc17f6
read -r -a EXTRA <<< "${COMPOSE_EXTRA:-}"
read -r -a BROWSER_ARGS <<< "${BROWSER_DOCKER_ARGS:-}"
dc() { docker compose -f docker-compose.prod.yml -f deploy/compose.monitoring.yml ${EXTRA[@]:+"${EXTRA[@]}"} "$@"; }
step() { printf '\n== %s\n' "$*"; }

# By name: "down -v" leaves the volumes that the restore step made, and old audit data stops a new stack.
VOLUMES=("$NAME-audit" "$NAME-consent" "$NAME-anchor" "$NAME-mqtt-data" "$NAME-tls" "$NAME-prometheus" "$NAME-alertmanager")
REMOVE="docker rm -f $NAME-hook; docker compose -p $NAME down -v --remove-orphans; docker volume rm -f ${VOLUMES[*]}"
# Exact names: cloudbuild_smoke.sh keeps its copy of the repository in a volume called $NAME-build-<number>.
if [ -n "$(docker ps -aq --filter "label=com.docker.compose.project=$NAME")$(docker ps -aq --filter "name=^$NAME-hook$")$(docker volume inspect -f '{{.Name}}' "${VOLUMES[@]}" 2>/dev/null)" ]; then
  echo "compose_smoke: containers or volumes of an earlier run exist; remove them: $REMOVE" >&2
  rm -rf "$WORK"; exit 1
fi
finish() {
  rc=$?
  if [ "$rc" -ne 0 ]; then
    echo "--- last log lines ---" >&2; dc ps -a >&2 || true; dc logs --tail 15 --no-log-prefix >&2 || true
  fi
  if [ "${KEEP:-0}" = 1 ]; then
    echo "Left running: http://localhost:$UI and $SECURE  Remove: $REMOVE; rm -rf $WORK"
  else
    docker rm -f "$NAME-hook" >/dev/null 2>&1 || true
    dc down -v --remove-orphans >/dev/null 2>&1 || true
    docker volume rm "${VOLUMES[@]}" >/dev/null 2>&1 || true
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
# Every .env made before 24 December 2026 has this line, and it used to end up in the dashboard.
echo 'VITE_BACKEND_URL=http://localhost:8000' >> "$WORK/.env"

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

step "who is told about an alert"
# The file that init-secrets.sh made tells nobody. Check it, and the examples in its comments, as a person would use them.
AM="$WORK/secrets/alertmanager/alertmanager.yml"
amtool() { dc run --rm --no-deps -T alertmanager amtool check-config /run/pulseai/alertmanager.yml; }
amtool
cp "$AM" "$WORK/example.yml"
sed -E 's/^( *)# ( *(- |[a-z_]+:))/\1\2/; s/receiver: nobody/receiver: telegram/' "$WORK/example.yml" > "$AM"   # keeps owner and mode
amtool
# Alerts of this test go to a small web server in the monitoring network.
printf '%s\n' 'route: {receiver: hook, group_by: [alertname], group_wait: 1s, group_interval: 5s, repeat_interval: 1h}' \
  'receivers: [{name: hook, webhook_configs: [{url: "http://hook:8080/"}]}]' > "$AM"

step "start"
dc up -d --no-build --wait
dc exec -T frontend nginx -t
export SMOKE_WORK="$WORK"
smoke() { python3 scripts/compose_smoke.py --url "http://127.0.0.1:$UI" --secure-url "$SECURE" --name "$NAME" --work "$WORK" "$1"; }

docker run -d --name "$NAME-hook" --network "${NAME}_monitoring" --network-alias hook --read-only --cap-drop ALL --no-healthcheck \
  pulseai-backend:local python -uc "$(python3 scripts/compose_smoke.py --print-hook)" >/dev/null

step "checks on the running stack"
smoke main

step "monitoring: rules, configuration, targets"
rules=/etc/prometheus/alerts
dc exec -T prometheus promtool check config /etc/prometheus/prometheus.yml
dc exec -T prometheus promtool test rules "$rules/prometheus-rules.test.yml"
# shellcheck disable=SC2016  # expanded in the container
dc exec -T prometheus sh -euc 'wget -q -O /tmp/m --header "Authorization: Bearer $(cat /run/pulseai/metrics_token)" http://backend:8000/metrics
  promtool check metrics < /tmp/m; rm /tmp/m'
smoke monitoring

step "HTTPS entrance"
# Not "cp -q": the docker client in Google's build step (20.10) does not know it.
root_ca() { docker cp "$NAME-tls:/data/caddy/pki/authorities/local/root.crt" "$1" >/dev/null; }
root_ca "$WORK/root.crt"
smoke tls
dc up -d --no-build --wait --force-recreate tls >/dev/null 2>&1   # what an update does
root_ca "$WORK/root-after.crt"
cmp "$WORK/root.crt" "$WORK/root-after.crt"
echo "  PASS  a new container keeps the certificate authority that the clients trust"

if [ "${BROWSER:-1}" = 1 ]; then
  step "the dashboard in real browsers: sign-in, consent, person, replay"
  mkdir "$WORK/browser"
  cp "$WORK/root.crt" scripts/demo/replay_demo.py scripts/demo/requirements-browser.lock "$WORK/browser/"
  printf 'username=smoke-operator\npassword=%s\n' "$(sed -n 's/^operator=//p' "$WORK/passwords")" > "$WORK/browser/login"
  # On the host's network, so that it uses the published ports like a user does.
  # shellcheck disable=SC2016  # expanded in the container
  docker run --rm --init --network host --shm-size 1g --add-host "$PULSEAI_DOMAIN:127.0.0.1" -v "$WORK/browser:/b:ro" \
    -e PLAIN="http://localhost:$UI" -e SECURE="$SECURE" ${BROWSER_ARGS[@]:+"${BROWSER_ARGS[@]}"} "$BROWSERS" bash -euc '
      pip install -q --root-user-action=ignore --break-system-packages --require-hashes -r /b/requirements-browser.lock
      replay() { echo "  $*"; python3 /b/replay_demo.py --dashboard "$1" --backend "$1" --credentials /b/login --runs 1 --pause-ms 0 "${@:2}" | sed "s/^/    /"; }
      set -o pipefail
      replay "$PLAIN" --cases A01376
      export SSL_CERT_FILE=/b/root.crt
      replay "$SECURE" --ignore-tls-errors
      replay "$SECURE" --ignore-tls-errors --cases A01376 --browser firefox --no-webgl
      replay "$SECURE" --ignore-tls-errors --cases A01376 --browser webkit'
else
  step "the dashboard in real browsers: SKIPPED (BROWSER=0)"
fi

step "monitoring: a real alert arrives (no device sends any more)"
smoke alert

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
