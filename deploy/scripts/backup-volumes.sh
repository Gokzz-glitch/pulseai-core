#!/usr/bin/env bash
# Back up the PULSEAI data volumes (audit chain, consent ledger, audit receipt anchor) as
# gzip tarballs with a SHA-256 manifest.
#
# Usage: deploy/scripts/backup-volumes.sh [-o OUT_ROOT] [-q] [-h]
#   -o OUT_ROOT  directory that receives pulseai-backup-<UTC time>/  (default ./backups)
#   -q           quiesce: stop the backend while copying, start it again afterwards, so the
#                audit log cannot be caught mid-append (recommended for the audit volume)
#   -h           this help
#
# Environment:
#   PULSEAI_NAME          volume/container name prefix, default "pulseai" (matches compose)
#   PULSEAI_COMPOSE_FILE  compose file used by -q, default docker-compose.prod.yml
#   PULSEAI_VOLUME_ROOT   read volumes from <root>/<volume>/_data instead of asking Docker
#                         (tests, or a host where the Docker data root is mounted elsewhere)
#
# Not backed up on purpose: .env, the users file and any key material. Keep those in a
# secrets manager or an encrypted store, never next to the data they protect.
# The archives are NOT encrypted. They hold pseudonymous audit and consent records, so
# encrypt them (for example with age or gpg) before they leave this host.
set -euo pipefail
umask 077

usage() { sed -n '2,/^set -euo/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'; }

OUT_ROOT="./backups"
QUIESCE=0
while getopts ":o:qh" opt; do
  case "$opt" in
    o) OUT_ROOT="$OPTARG" ;;
    q) QUIESCE=1 ;;
    h) usage; exit 0 ;;
    *) echo "unknown option: -$OPTARG" >&2; usage >&2; exit 2 ;;
  esac
done

NAME="${PULSEAI_NAME:-pulseai}"
COMPOSE_FILE="${PULSEAI_COMPOSE_FILE:-docker-compose.prod.yml}"
VOLUME_ROOT="${PULSEAI_VOLUME_ROOT:-}"
VOLUMES=("${NAME}-audit" "${NAME}-consent" "${NAME}-anchor")

volume_dir() {
  if [[ -n "$VOLUME_ROOT" ]]; then
    printf '%s/%s/_data\n' "$VOLUME_ROOT" "$1"
  else
    docker volume inspect --format '{{ .Mountpoint }}' "$1"
  fi
}

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
DEST="${OUT_ROOT%/}/pulseai-backup-${STAMP}"
PARTIAL="${DEST}.partial"
if [[ -e "$DEST" || -e "$PARTIAL" ]]; then
  echo "refusing to overwrite ${DEST}" >&2
  exit 1
fi
mkdir -p "$PARTIAL"

STOPPED=0
cleanup() {
  local rc=$?
  if [[ "$STOPPED" -eq 1 ]]; then
    docker compose -f "$COMPOSE_FILE" start backend >&2 || echo "WARNING: backend did not restart; start it by hand" >&2
  fi
  if [[ -d "$PARTIAL" ]]; then
    rm -rf "$PARTIAL"
  fi
  exit "$rc"
}
trap cleanup EXIT

if [[ "$QUIESCE" -eq 1 ]]; then
  docker compose -f "$COMPOSE_FILE" stop backend >&2
  STOPPED=1
fi

for vol in "${VOLUMES[@]}"; do
  dir="$(volume_dir "$vol")"
  if [[ ! -d "$dir" ]]; then
    echo "volume directory not found for ${vol}: ${dir}" >&2
    exit 1
  fi
  # --sort=name and numeric owners make two backups of unchanged data byte-comparable in content.
  tar --sort=name --numeric-owner -C "$dir" -czf "${PARTIAL}/${vol}.tar.gz" .
  echo "archived ${vol}" >&2
done

(cd "$PARTIAL" && sha256sum -- *.tar.gz > SHA256SUMS)

{
  echo "pulseai-backup 1"
  echo "created_utc: ${STAMP}"
  echo "host: $(hostname)"
  echo "volumes: ${VOLUMES[*]}"
  echo "image_tag: ${PULSEAI_IMAGE_TAG:-unknown}"
  echo "tar: $(tar --version | head -n 1)"
  echo "quiesced: ${QUIESCE}"
} > "${PARTIAL}/MANIFEST.txt"

mv "$PARTIAL" "$DEST"
echo "backup written to ${DEST}"
echo "verify with: (cd '${DEST}' && sha256sum -c SHA256SUMS)"
