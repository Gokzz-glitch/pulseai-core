#!/usr/bin/env bash
# Create a private CA, a broker (server) certificate with SAN, and optional device certificates.
# Uses openssl only. Output directory is created with mode 0700; private keys are 0600.
#
#   deploy/mosquitto/gen_certs.sh -o ./certs -n broker.example.org [-n broker] [-i 203.0.113.10] [-d device-01]
#
# -n may be repeated: the first name is the certificate's CN, all of them go into its SAN. The compose
# stack needs the extra name "broker", because that is how the backend container reaches the broker.
# Files: ca.crt (give to devices and the backend: PULSEAI_MQTT_CA_FILE), ca.key (keep OFFLINE after
# signing), server.crt/server.key (broker), <device>.crt/<device>.key (only for mutual TLS).
# Re-running reuses an existing CA; it never overwrites an existing server or device certificate
# unless -f is given. Server certificates are valid 397 days: renew by re-running with -f.
set -euo pipefail
umask 077

OUT=""; NAMES=(); IP=""; FORCE=0; DEVICES=()
usage() { sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-2}"; }
while getopts "o:n:i:d:fh" opt; do
  case "$opt" in
    o) OUT="$OPTARG" ;; n) NAMES+=("$OPTARG") ;; i) IP="$OPTARG" ;; d) DEVICES+=("$OPTARG") ;; f) FORCE=1 ;; h) usage 0 ;; *) usage 2 ;;
  esac
done
[[ -n "$OUT" && "${#NAMES[@]}" -gt 0 ]] || usage 2
for n in "${NAMES[@]}"; do
  [[ "$n" =~ ^[A-Za-z0-9.-]+$ ]] || { echo "error: -n must be a DNS name ([A-Za-z0-9.-])" >&2; exit 2; }
done
[[ -z "$IP" || "$IP" =~ ^[0-9A-Fa-f:.]+$ ]] || { echo "error: -i must be an IP address" >&2; exit 2; }
for d in "${DEVICES[@]:-}"; do
  [[ -z "$d" || "$d" =~ ^[A-Za-z0-9_-]{1,32}$ ]] || { echo "error: bad device id '$d'" >&2; exit 2; }
done
command -v openssl >/dev/null || { echo "error: openssl not found" >&2; exit 1; }

mkdir -p "$OUT"; chmod 700 "$OUT"; cd "$OUT"
CA_BITS="${CA_KEY_BITS:-3072}"; LEAF_BITS="${LEAF_KEY_BITS:-2048}"

# Our own configuration, never the host's: OpenSSL 1.1.1 adds the CA extensions of /etc/ssl/openssl.cnf
# to the ones given on the command line, and a CA with basicConstraints twice is refused by every client.
OPENSSL_CONF="$(mktemp)"; export OPENSSL_CONF
trap 'rm -f "$OPENSSL_CONF"' EXIT
cat > "$OPENSSL_CONF" <<'CNF'
[req]
distinguished_name = subject
[subject]
[ca]
basicConstraints = critical,CA:TRUE,pathlen:0
keyUsage = critical,keyCertSign,cRLSign
subjectKeyIdentifier = hash
CNF

if [[ ! -f ca.key || ! -f ca.crt ]]; then
  openssl genrsa -out ca.key "$CA_BITS" 2>/dev/null
  openssl req -x509 -new -key ca.key -sha256 -days 3650 -subj "/O=PULSEAI/CN=PULSEAI MQTT CA" \
    -extensions ca -out ca.crt
  echo "created CA (ca.key: move it offline once you have issued the certificates you need)"
else
  echo "reusing existing CA"
fi

issue() {  # issue <basename> <subject CN> <extfile contents>
  local base="$1" cn="$2" ext="$3"
  if [[ -f "$base.crt" && "$FORCE" -ne 1 ]]; then echo "skip $base.crt (exists; -f to replace)"; return; fi
  openssl genrsa -out "$base.key" "$LEAF_BITS" 2>/dev/null
  openssl req -new -key "$base.key" -subj "/O=PULSEAI/CN=$cn" -out "$base.csr"
  printf '%s\n' "$ext" > "$base.ext"
  openssl x509 -req -in "$base.csr" -CA ca.crt -CAkey ca.key -CAcreateserial -sha256 -days 397 \
    -extfile "$base.ext" -out "$base.crt" 2>/dev/null
  rm -f "$base.csr" "$base.ext"
  if ! openssl verify -CAfile ca.crt "$base.crt" >/dev/null; then
    rm -f "$base.crt" "$base.key"
    echo "error: clients will refuse $base.crt. If ca.crt in $OUT is from an earlier run, move ca.crt and ca.key away and run again" >&2
    exit 1
  fi
  chmod 600 "$base.key"; chmod 644 "$base.crt"
  echo "issued $base.crt (CN=$cn)"
}

SAN="$(printf ',DNS:%s' "${NAMES[@]}")"; SAN="${SAN#,}"; [[ -n "$IP" ]] && SAN="$SAN,IP:$IP"
issue server "${NAMES[0]}" "basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=$SAN
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid"

for d in "${DEVICES[@]:-}"; do
  [[ -n "$d" ]] || continue
  issue "$d" "$d" "basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=clientAuth
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid"
done

chmod 644 ca.crt
echo
echo "CA SHA-256 fingerprint (compare on the device and the backend host):"
openssl x509 -in ca.crt -noout -fingerprint -sha256
echo "Broker: give it ca.crt, server.crt and server.key only (never ca.key); server.key must not be world-readable."
