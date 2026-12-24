#!/bin/sh
# Start Caddy, or say which setting is missing. Caddy itself only answers "server block without any key".
set -eu
stop() { echo "pulseai-tls: $*" >&2; exit 1; }
case "${PULSEAI_DOMAIN:-}" in
  "") stop "set PULSEAI_DOMAIN in .env to the name people type, for example pulseai.example.org" ;;
  *[!A-Za-z0-9.-]*) stop "PULSEAI_DOMAIN is a name only, without https://, port or path: $PULSEAI_DOMAIN" ;;
esac
case "${PULSEAI_TLS:-}" in
  internal) ;;
  *[!A-Za-z0-9.@_+-]*) stop "PULSEAI_TLS is 'internal' or one e-mail address: $PULSEAI_TLS" ;;
  ?*@?*.?*) ;;
  *) stop "set PULSEAI_TLS in .env to 'internal' (own certificate authority) or to an e-mail address (public certificate)" ;;
esac
exec caddy run --config /etc/caddy/Caddyfile --adapter caddyfile
