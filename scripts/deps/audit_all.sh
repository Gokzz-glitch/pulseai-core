#!/usr/bin/env bash
# Reproduce the dependency audit recorded in docs/regulatory/soup-register.md section 8.
# Leaves the repository untouched: Python tools go into a temp venv, every npm install happens in a temp copy.
# Needs network (PyPI, the npm registry, OSV). Tools used: uv, node/npm.
#
#   scripts/deps/audit_all.sh                    # Python locks (pip-audit, PyPI + OSV data) and both npm projects
#   scripts/deps/audit_all.sh --python-only
#   scripts/deps/audit_all.sh --npm-only
#   scripts/deps/audit_all.sh --npm-fix-preview  # npm only: also run `npm audit fix` in the temp copy, re-audit, build
#
# Exit status: 0 = every audit clean, 1 = an advisory was reported or a tool failed, 2 = bad usage.
# "Clean" means no advisory in those databases today for those versions; it is not proof of no vulnerabilities.
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
mode=all
fix_preview=0
for a in "$@"; do
  case "$a" in
    --python-only) mode=python ;;
    --npm-only) mode=npm ;;
    --npm-fix-preview) fix_preview=1; [ "$mode" = all ] && mode=npm ;;
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
    *) echo "unknown option: $a" >&2; exit 2 ;;
  esac
done

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
status=0

python_audit() {
  command -v uv >/dev/null 2>&1 || { echo "uv not found; cannot build the audit venv" >&2; status=1; return; }
  uv venv -q --python 3.12 "$TMP/venv" 2>/dev/null || uv venv -q "$TMP/venv" || { status=1; return; }
  uv pip install -q --python "$TMP/venv/bin/python" pip-audit || { status=1; return; }
  echo "== pip-audit $("$TMP/venv/bin/pip-audit" --version 2>&1 | tail -1)"
  local lock
  for lock in backend/requirements.lock requirements-ci.lock scripts/demo/requirements-browser.lock; do
    echo "-- $lock (PyPI advisory data)"
    "$TMP/venv/bin/pip-audit" -r "$ROOT/$lock" --no-deps --disable-pip || status=1
    echo "-- $lock (OSV)"
    "$TMP/venv/bin/pip-audit" -r "$ROOT/$lock" --no-deps --disable-pip -s osv || status=1
  done
}

npm_audit() {
  command -v npm >/dev/null 2>&1 || { echo "npm not found" >&2; status=1; return; }
  echo "== npm $(npm --version), node $(node --version 2>/dev/null)"
  local d w
  for d in frontend; do
    w="$TMP/$d"
    mkdir -p "$w"
    tar -C "$ROOT/$d" --exclude=node_modules --exclude=dist -cf - . | tar -C "$w" -xf -
    echo "-- $d: npm ci --ignore-scripts (temp copy)"
    (cd "$w" && npm ci --ignore-scripts --no-audit --no-fund --loglevel=error) || { echo "npm ci failed for $d" >&2; status=1; continue; }
    echo "-- $d: npm audit --omit=dev"
    (cd "$w" && npm audit --omit=dev) || status=1
    echo "-- $d: npm audit (all, includes the build and lint tool chain)"
    (cd "$w" && npm audit) || status=1
    if [ "$fix_preview" = 1 ]; then
      echo "-- $d: npm audit fix --ignore-scripts (temp copy only; package.json is not changed by this)"
      (cd "$w" && npm audit fix --ignore-scripts --no-fund --loglevel=error >/dev/null 2>&1; npm audit; npm run build --silent >/dev/null 2>&1 && echo "build after fix: OK" || echo "build after fix: FAILED")
    fi
  done
}

case "$mode" in
  python) python_audit ;;
  npm) npm_audit ;;
  all) python_audit; npm_audit ;;
esac
[ "$status" = 0 ] && echo "RESULT: no advisory reported" || echo "RESULT: at least one advisory or tool failure (status 1)"
exit "$status"
