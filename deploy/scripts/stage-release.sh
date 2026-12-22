#!/usr/bin/env bash
# Stage the release manifest, its signature and the PUBLIC key into backend/release_data/ so the
# backend image (build context ./backend) carries them. backend/release.py reads
# /app/release_data/manifest.json when release/ is absent; without it production startup refuses.
#
# Usage: deploy/scripts/stage-release.sh [-r RELEASE_DIR] [-d DEST_DIR] [-s] [-h]
#   -r  source directory   (default <repo>/release)
#   -d  destination        (default <repo>/backend/release_data)
#   -s  strict: fail unless the signature and public key are both present
# Run `python scripts/release_manifest.py --check --verify` first; this script only copies.
# It refuses a public-key file that contains private key material. Never put a private key here.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
SRC="$repo/release"; DEST="$repo/backend/release_data"; STRICT=0
usage() { sed -n '2,/^set -euo/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'; }
while getopts "r:d:sh" opt; do
  case "$opt" in
    r) SRC="$OPTARG" ;; d) DEST="$OPTARG" ;; s) STRICT=1 ;;
    h) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
done
[ -f "$SRC/manifest.json" ] || { echo "stage-release: $SRC/manifest.json not found (python scripts/release_manifest.py --generate)" >&2; exit 1; }
sig="$SRC/manifest.json.sig"; pub="$SRC/release_public_key.pem"
if [ -f "$pub" ] && grep -q "PRIVATE KEY" "$pub"; then
  echo "stage-release: $pub contains private key material; refusing" >&2; exit 1
fi
if { [ -f "$sig" ] && [ ! -f "$pub" ]; } || { [ ! -f "$sig" ] && [ -f "$pub" ]; }; then
  echo "stage-release: signature and public key must both be present or both absent" >&2; exit 1
fi
if [ ! -f "$sig" ]; then
  [ "$STRICT" -eq 0 ] || { echo "stage-release: unsigned manifest and -s given" >&2; exit 1; }
  echo "stage-release: WARNING unsigned manifest; the image checks hashes only, not who made them" >&2
fi
mkdir -p "$DEST"
rm -f "$DEST/manifest.json" "$DEST/manifest.json.sig" "$DEST/release_public_key.pem"
cp "$SRC/manifest.json" "$DEST/manifest.json"
[ ! -f "$sig" ] || cp "$sig" "$DEST/manifest.json.sig"
[ ! -f "$pub" ] || cp "$pub" "$DEST/release_public_key.pem"
printf '*\n!.gitignore\n' > "$DEST/.gitignore"
echo "stage-release: staged into $DEST"
sha256sum "$DEST"/manifest.json* | sed 's#  .*/#  #'
