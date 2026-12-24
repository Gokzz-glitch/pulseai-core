#!/usr/bin/env bash
# Restore PULSEAI data volumes from a backup made by backup-volumes.sh.
#
# Usage: deploy/scripts/restore-volumes.sh [-f] [-h] BACKUP_DIR
#   -f   replace non-empty target volumes. The current content is first saved to
#        pre-restore-<UTC time>-<volume>.tar.gz next to BACKUP_DIR, then removed.
#   -h   this help
#
# Without -f the script refuses to touch a volume that already holds files.
#
# What it checks before writing anything:
#   1. SHA256SUMS verifies (sha256sum -c) for every archive.
#   2. Every archive member is a plain file or directory with a relative path that stays inside
#      the volume: absolute paths, "..", symlinks, hard links and device nodes are rejected.
#   3. The backend container is not running (set PULSEAI_RESTORE_ALLOW_RUNNING=1 to override;
#      restoring under a running API corrupts the hash-chained audit log).
#
# Environment: PULSEAI_NAME (default pulseai) and PULSEAI_VOLUME_ROOT, as in backup-volumes.sh.
# After restoring the audit volume, check the hash chain (see docs/ops/deployment.md).
set -euo pipefail
umask 077

usage() { sed -n '2,/^set -euo/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'; }

FORCE=0
while getopts ":fh" opt; do
  case "$opt" in
    f) FORCE=1 ;;
    h) usage; exit 0 ;;
    *) echo "unknown option: -$OPTARG" >&2; usage >&2; exit 2 ;;
  esac
done
shift $((OPTIND - 1))
if [[ $# -ne 1 ]]; then
  usage >&2
  exit 2
fi
BACKUP_DIR="${1%/}"

NAME="${PULSEAI_NAME:-pulseai}"
VOLUME_ROOT="${PULSEAI_VOLUME_ROOT:-}"

[[ -d "$BACKUP_DIR" ]] || { echo "not a directory: ${BACKUP_DIR}" >&2; exit 1; }
[[ -f "${BACKUP_DIR}/SHA256SUMS" ]] || { echo "missing ${BACKUP_DIR}/SHA256SUMS" >&2; exit 1; }

# 1. integrity
(cd "$BACKUP_DIR" && sha256sum --check --strict SHA256SUMS) >&2

mapfile -t ARCHIVES < <(cd "$BACKUP_DIR" && ls -1 -- *.tar.gz 2>/dev/null)
[[ ${#ARCHIVES[@]} -gt 0 ]] || { echo "no *.tar.gz archives in ${BACKUP_DIR}" >&2; exit 1; }

# Only this volume set may be restored: names must be <prefix>-audit|consent|anchor.
for a in "${ARCHIVES[@]}"; do
  v="${a%.tar.gz}"
  case "$v" in
    "${NAME}-audit"|"${NAME}-consent"|"${NAME}-anchor") ;;
    *) echo "unexpected archive ${a} (expected ${NAME}-audit|consent|anchor)" >&2; exit 1 ;;
  esac
  # 2. archive member checks. Never "tar | grep -q": grep stops at the first hit, a long listing then
  # ends in a broken pipe, and with pipefail that reads as "nothing found".
  names="$(tar -tzf "${BACKUP_DIR}/${a}")"
  kinds="$(tar -tvzf "${BACKUP_DIR}/${a}" | cut -c1)"
  if grep -Eq '(^/|(^|/)\.\.(/|$))' <<< "$names"; then
    echo "unsafe path in ${a}; refusing" >&2
    exit 1
  fi
  if grep -Evq '^[-d]$' <<< "$kinds"; then
    echo "${a} contains links or special files; refusing" >&2
    exit 1
  fi
done

# 3. backend must be stopped
if [[ -z "$VOLUME_ROOT" && "${PULSEAI_RESTORE_ALLOW_RUNNING:-0}" != "1" ]]; then
  if [[ -n "$(docker ps --quiet --filter "name=^${NAME}-backend$" --filter status=running)" ]]; then
    echo "backend container ${NAME}-backend is running; stop it first (docker compose stop backend)" >&2
    exit 1
  fi
fi

volume_dir() {
  if [[ -n "$VOLUME_ROOT" ]]; then
    printf '%s/%s/_data\n' "$VOLUME_ROOT" "$1"
  else
    # `create` leaves an existing volume alone. Do not test for the volume with `inspect` first: on a
    # missing one it fails but still prints an empty line, which used to end up in the path.
    docker volume create "$1" >/dev/null
    docker volume inspect --format '{{ .Mountpoint }}' "$1"
  fi
}

# Resolve and check every target first, so a refusal cannot leave a half-restored set.
declare -A TARGET
for a in "${ARCHIVES[@]}"; do
  vol="${a%.tar.gz}"
  dir="$(volume_dir "$vol")"
  if [[ -n "$VOLUME_ROOT" ]]; then
    mkdir -p "$dir"
  elif [[ "$dir" != /* || ! -d "$dir" ]]; then
    echo "cannot reach the directory of volume ${vol} (${dir}): run this as root on the Docker host" >&2
    exit 1
  fi
  TARGET["$vol"]="$dir"
  if [[ "$FORCE" -ne 1 && -n "$(find "$dir" -mindepth 1 -print -quit)" ]]; then
    echo "${vol} is not empty (${dir}); use -f to replace it. Nothing was restored." >&2
    exit 1
  fi
done

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
for a in "${ARCHIVES[@]}"; do
  vol="${a%.tar.gz}"
  dir="${TARGET[$vol]}"
  if [[ -n "$(find "$dir" -mindepth 1 -print -quit)" ]]; then
    safety="$(dirname "$BACKUP_DIR")/pre-restore-${STAMP}-${vol}.tar.gz"
    tar --numeric-owner -C "$dir" -czf "$safety" .
    echo "saved current ${vol} to ${safety}" >&2
    find "$dir" -mindepth 1 -delete
  fi
  tar -xzf "${BACKUP_DIR}/${a}" -C "$dir" --numeric-owner
  echo "restored ${vol}" >&2
done
echo "restore finished. Start the stack, then verify the audit chain (docs/ops/deployment.md)."
