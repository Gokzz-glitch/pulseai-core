#!/usr/bin/env bash
# Create what docker-compose.prod.yml needs and git must never hold: .env with fresh random secrets
# and deploy/secrets/ with the permissions the containers can read. Nothing that exists is replaced,
# so it is safe to run again.
#
# Usage: deploy/scripts/init-secrets.sh [-n BROKER_NAME] [-i BROKER_IP] [-d DIR] [-e ENV_FILE] [-h]
#   -n  also prepare the MQTT broker: certificates for this DNS name (the name the devices connect
#       to), the backend's read-only broker user, and the PULSEAI_MQTT_* lines in ENV_FILE
#   -i  IP address to add to the broker certificate (devices that connect by address)
#   -d  secrets directory (default <repo>/deploy/secrets)
#   -e  env file          (default <repo>/.env)
#
# Layout: DIR/api    (0750) users.json, device_keys.json, mqtt-ca.crt      -> backend container
#         DIR/broker (0750) passwd, ca.crt, server.crt, server.key         -> broker container
#         DIR/prometheus   (0750) metrics_token                            -> prometheus container
#         DIR/alertmanager (0750) alertmanager.yml: who is told about an alert, plus the password or
#                                 bot token you put there                  -> alertmanager container
#         DIR/ca     (0700) the CA with its private key: mounted nowhere, move it offline
# The secret files are 0640. Their group is your primary group (make sure no one else is a member:
# `getent group "$(id -gn)"`), or the otherwise unused id 10001 when you run this as root. The
# containers get that group, and nothing else on the host, through PULSEAI_SECRETS_GID.
# Needs openssl, and python3 for -n. It prints no secret.
set -euo pipefail
umask 077
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
DIR="$repo/deploy/secrets"; ENV_FILE="$repo/.env"; NAME=""; IP=""
usage() { sed -n '2,/^set -euo/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'; }
while getopts "n:i:d:e:h" opt; do
  case "$opt" in
    n) NAME="$OPTARG" ;; i) IP="$OPTARG" ;; d) DIR="$OPTARG" ;; e) ENV_FILE="$OPTARG" ;;
    h) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
done
[ -z "$IP" ] || [ -n "$NAME" ] || { echo "init-secrets: -i needs -n" >&2; exit 2; }
command -v openssl >/dev/null || { echo "init-secrets: openssl not found" >&2; exit 1; }
[ -z "$NAME" ] || command -v python3 >/dev/null || { echo "init-secrets: -n needs python3" >&2; exit 1; }

GROUP="$(id -g)"; [ "$(id -u)" -ne 0 ] || GROUP=10001   # never put a container into group 0
say() { echo "init-secrets: $*"; }

set_env() {  # set_env KEY VALUE: replace the KEY= line in ENV_FILE, or append one
  local tmp; tmp="$(mktemp "$ENV_FILE.XXXXXX")"
  K="$1" V="$2" awk 'BEGIN { k = ENVIRON["K"] "="; done = 0 }
    index($0, k) == 1 { if (!done) print k ENVIRON["V"]; done = 1; next }
    { print }
    END { if (!done) print k ENVIRON["V"] }' "$ENV_FILE" > "$tmp"
  mv "$tmp" "$ENV_FILE"
}

seed() {  # seed FILE CONTENT: create FILE (0640) unless it exists
  if [ -e "$1" ]; then say "kept $1"; else printf '%s' "$2" > "$1"; chgrp "$GROUP" "$1"; chmod 0640 "$1"; say "created $1"; fi
}

mkdir -p "$DIR"; DIR="$(cd "$DIR" && pwd)"
for sub in api broker prometheus alertmanager; do
  mkdir -p "$DIR/$sub"; chgrp "$GROUP" "$DIR/$sub"; chmod 0750 "$DIR/$sub"
done
chgrp "$GROUP" "$DIR"; chmod 0750 "$DIR"
seed "$DIR/api/users.json" $'{}\n'
seed "$DIR/api/device_keys.json" $'{}\n'
seed "$DIR/broker/passwd" ""
seed "$DIR/alertmanager/alertmanager.yml" "$(cat "$repo/deploy/monitoring/alertmanager.example.yml")"$'\n'

if [ -e "$ENV_FILE" ]; then
  say "kept $ENV_FILE"
else
  cp "$repo/.env.example" "$ENV_FILE"; chmod 0600 "$ENV_FILE"
  set_env PULSEAI_DEPLOYMENT_ENV production
  set_env PULSEAI_TOKEN_SECRET "$(openssl rand -base64 48)"
  set_env PULSEAI_ID_KEY "$(openssl rand -base64 32)"
  printf '\n# ---- Docker stack (docker-compose.prod.yml), written by deploy/scripts/init-secrets.sh ----\n' >> "$ENV_FILE"
  set_env PULSEAI_AUDIT_RECEIPT_KEY "$(openssl rand -base64 32)"
  say "created $ENV_FILE with three random secrets"
fi
grep -q '^PULSEAI_SECRETS_GID=' "$ENV_FILE" || set_env PULSEAI_SECRETS_GID "$(stat -c %g "$DIR/api")"
grep -q '^PULSEAI_SECRETS_DIR=' "$ENV_FILE" || set_env PULSEAI_SECRETS_DIR "$DIR"

# The one value that two containers need: the backend reads it from ENV_FILE, Prometheus from its copy.
if ! grep -q '^PULSEAI_METRICS_TOKEN=.' "$ENV_FILE"; then
  set_env PULSEAI_METRICS_TOKEN "$(openssl rand -hex 32)"
  say "created the token with which Prometheus reads /metrics; a backend that runs already needs: up -d backend"
fi
tmp="$(mktemp "$DIR/prometheus/metrics_token.XXXXXX")"
sed -n 's/^PULSEAI_METRICS_TOKEN=//p' "$ENV_FILE" | tail -n 1 | tr -d '\n' > "$tmp"
chgrp "$GROUP" "$tmp"; chmod 0640 "$tmp"; mv "$tmp" "$DIR/prometheus/metrics_token"

if [ -n "$NAME" ]; then
  # "broker" is the service name: the backend container connects to that name and checks it.
  names=(-n "$NAME"); [ "$NAME" = broker ] || names+=(-n broker)
  if [ -e "$DIR/broker/server.crt" ]; then
    say "kept the broker certificate"
  else
    "$repo/deploy/mosquitto/gen_certs.sh" -o "$DIR/ca" "${names[@]}" ${IP:+-i "$IP"}
    install -m 0640 -g "$GROUP" "$DIR/ca/ca.crt" "$DIR/api/mqtt-ca.crt"
    install -m 0640 -g "$GROUP" "$DIR/ca/ca.crt" "$DIR/ca/server.crt" "$DIR/ca/server.key" "$DIR/broker/"
    rm -f "$DIR/ca/server.key"   # the broker's copy is the only one
    say "issued the broker certificate; move $DIR/ca/ca.key offline"
  fi
  if grep -q '^pulseai-backend:' "$DIR/broker/passwd"; then
    say "kept the backend's broker user"
  else
    login="$(python3 "$repo/scripts/provision_device.py" --passwd-file "$DIR/broker/passwd" --backend-user 2>/dev/null)"
    set_env PULSEAI_MQTT_HOST broker
    set_env PULSEAI_MQTT_PORT 8883
    set_env PULSEAI_MQTT_TLS 1
    set_env PULSEAI_MQTT_TOPIC pulseai/+/ecg   # every device; the backend checks each one's key and topic
    set_env PULSEAI_DEFAULT_SOURCE MQTT
    set_env PULSEAI_MQTT_USERNAME "$(sed -n 's/^PULSEAI_MQTT_USERNAME=//p' <<< "$login")"
    set_env PULSEAI_MQTT_PASSWORD "$(sed -n 's/^PULSEAI_MQTT_PASSWORD=//p' <<< "$login")"
    say "created the backend's broker user and its PULSEAI_MQTT_* lines"
  fi
fi

cat <<TXT

Next (docs/ops/deployment.md):
  1. In $ENV_FILE set PULSEAI_FIDUCIARY_NAME and PULSEAI_GRIEVANCE_CONTACT.
     Without them the API refuses to record consent (503), so no strip can be analysed.
  2. Build the images, then add at least one user: deploy/scripts/users.sh add <name> --role admin
  3. For monitoring, name the person to tell in $DIR/alertmanager/alertmanager.yml
     (deploy/monitoring/README.md). Until then nobody is told about an alert.
TXT
