#!/usr/bin/env bash
# Local CI: run the same commands as .github/workflows/ci.yml, one stage per job step group, and
# write a Markdown + JSON evidence file (scripts/ci_evidence.py -> docs/regulatory/evidence/).
# GitHub Actions does not run for this repository (billing), so this script is the CI evidence.
#
#   scripts/ci_local.sh                  # all stages, stop at the first FAIL
#   CONTINUE=1 scripts/ci_local.sh       # run every stage even after a FAIL
#   scripts/ci_local.sh --only compile,claims
#   scripts/ci_local.sh --list           # stage <TAB> ci.yml job <TAB> command (drift-tested)
#   scripts/ci_local.sh --no-evidence    # skip the evidence file
#
# Stages: compile, claims, traceability, threat-model, manifest (job checks); pytest (job tests); frontend (job frontend);
# audit (job audit). The sbom job (anchore/sbom-action) only exists on GitHub and is listed as "-".
# Results: PASS, FAIL, WARN (expected, explained), SKIPPED (with reason; never counts as PASS).
# Exit status: 0 no FAIL, 1 a stage FAILed, 2 usage error or evidence rendering failed. No sudo, no Docker.
#
# Environment:
#   PYTHON=/path/to/python            interpreter to use (its directory is put first on PATH); default: python on PATH
#   CONTINUE=1                        keep going after a FAIL
#   CI_LOCAL_OUT=dir                  logs and results.tsv (default: ${TMPDIR:-/tmp}/pulseai-ci-local)
#   CI_LOCAL_EVIDENCE_DIR=dir         where the evidence files go (default: docs/regulatory/evidence)
#   CI_LOCAL_NOTE="text"              free text copied into the evidence file (e.g. how the venv was built)
#   CI_LOCAL_MANIFEST_REGEN_LAST=1    a failing `release_manifest.py --check` (exit 1) is recorded as WARN: the
#                                     integrator regenerates release/manifest.json last. Never set this for a release.
# Needs network for: npm ci (frontend) and the audit stage (audit is SKIPPED, not failed, without network or uv).
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 2

STAGES=(compile claims traceability threatmodel manifest pytest frontend audit)
declare -A JOB CMD
JOB[compile]=checks;      CMD[compile]='python -m compileall -q backend scripts tests'
JOB[claims]=checks;       CMD[claims]='python scripts/check_claims.py'
JOB[traceability]=checks; CMD[traceability]='python scripts/regulatory/trace.py'
JOB[threatmodel]=checks;  CMD[threatmodel]='python scripts/security/check_threat_model.py'
JOB[manifest]=checks;     CMD[manifest]='python scripts/release_manifest.py --check'
JOB[pytest]=tests;        CMD[pytest]='python -m pytest -q tests'
JOB[frontend]=frontend;   CMD[frontend]='cd frontend && npm ci && npm run lint && npm run build && npm run notices -- --check && npm test'
JOB[audit]=audit;         CMD[audit]='bash scripts/deps/audit_all.sh'

usage() { sed -n '2,/^set -u/p' "$0" | sed '$d;s/^# \{0,1\}//'; }

LIST=0; EVIDENCE=1; ONLY=""
while [ $# -gt 0 ]; do
  case "$1" in
    --list) LIST=1 ;;
    --no-evidence) EVIDENCE=0 ;;
    --only) shift; ONLY="${1:-}" ;;
    --only=*) ONLY="${1#--only=}" ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1 (try --help)" >&2; exit 2 ;;
  esac
  shift
done

if [ "$LIST" = 1 ]; then
  for s in "${STAGES[@]}"; do printf '%s\t%s\t%s\n' "$s" "${JOB[$s]}" "${CMD[$s]}"; done
  printf -- '-\tsbom\t(GitHub only: anchore/sbom-action; no local equivalent, not run here)\n'
  exit 0
fi

SELECTED=("${STAGES[@]}")
if [ -n "$ONLY" ]; then
  SELECTED=()
  IFS=',' read -r -a want <<<"$ONLY"
  for w in "${want[@]}"; do
    [ -n "${CMD[$w]:-}" ] || { echo "unknown stage: $w (stages: ${STAGES[*]})" >&2; exit 2; }
    SELECTED+=("$w")
  done
fi

case "${PYTHON:-}" in */*) PATH="$(dirname "$PYTHON"):$PATH"; export PATH ;; esac
command -v python >/dev/null 2>&1 || { echo "python not found on PATH (set PYTHON=/path/to/python)" >&2; exit 2; }

CONTINUE="${CONTINUE:-0}"
OUT="${CI_LOCAL_OUT:-${TMPDIR:-/tmp}/pulseai-ci-local}"
mkdir -p "$OUT" || exit 2
RESULTS="$OUT/results.tsv"
: >"$RESULTS"
export NO_COLOR=1 FORCE_COLOR=0 CI=1

now() { date +%s.%N; }
strip() { sed 's/\x1b\[[0-9;]*[A-Za-z]//g'; }

record() { # name status rc seconds summary
  local sum="${5//$'\t'/ }"; sum="${sum//$'\n'/ }"; sum="${sum:0:200}"
  printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$4" "$sum" "${CMD[$1]}" >>"$RESULTS"
  printf '%-13s %-8s rc=%-3s %7ss  %s\n' "$1" "$2" "$3" "$4" "$sum"
}

net_ok() { # url -> 0 reachable (proxy env honoured); prints the error otherwise
  python - "$1" <<'EOF'
import sys, urllib.request
try:
    urllib.request.urlopen(sys.argv[1], timeout=8).close()
except Exception as exc:  # any failure means "cannot reach it"
    print((type(exc).__name__ + ": " + str(exc))[:90])
    sys.exit(1)
EOF
}

precheck() { # prints the SKIPPED reason and returns 1 when the stage cannot run here
  case "$1" in
    frontend)
      command -v node >/dev/null 2>&1 && command -v npm >/dev/null 2>&1 || { echo "node/npm not found on PATH"; return 1; } ;;
    audit)
      command -v uv >/dev/null 2>&1 || { echo "uv not found (scripts/deps/audit_all.sh needs it)"; return 1; }
      command -v npm >/dev/null 2>&1 || { echo "npm not found (scripts/deps/audit_all.sh needs it)"; return 1; }
      local u r
      for u in https://pypi.org/simple/pip/ https://registry.npmjs.org/pip; do
        r="$(net_ok "$u")" || { echo "no network: $u unreachable ($r)"; return 1; }
      done ;;
  esac
  return 0
}

summarize() { # name rc logfile -> one short line with a count
  local name="$1" rc="$2" log="$3" l
  if [ "$rc" -ne 0 ]; then
    case "$name" in
      frontend) l="$(grep -E '^> ' "$log" | tail -n1)"; echo "exit $rc; last npm script: ${l:-npm ci}" ;;
      manifest) echo "exit $rc; $(head -n1 "$log"); $(grep -c '^  - ' "$log") problem line(s)" ;;
      *)        echo "exit $rc; $(grep -v '^\s*$' "$log" | tail -n1)" ;;
    esac
    return
  fi
  case "$name" in
    compile)  echo "$(find backend scripts tests -name '*.py' -not -path '*/node_modules/*' | wc -l) .py files under backend scripts tests compiled" ;;
    frontend) echo "npm ci, lint, build, licence texts, test ok; $(grep -E '^ *Test Files' "$log" | tail -n1 | tr -s ' '); $(grep -E '^ *Tests ' "$log" | tail -n1 | tr -s ' ')" ;;
    audit)    echo "pip-audit clean in $(grep -c 'No known vulnerabilities found' "$log") run(s); npm audit 0 vulnerabilities in $(grep -c 'found 0 vulnerabilities' "$log") run(s)" ;;
    manifest) head -n1 "$log" ;;
    *)        grep -v '^\s*$' "$log" | tail -n1 ;;
  esac
}

nfail=0; failed_stage=""
for s in "${SELECTED[@]}"; do
  if [ -n "$failed_stage" ] && [ "$CONTINUE" != 1 ]; then
    record "$s" SKIPPED - 0 "not run: stage $failed_stage failed (CONTINUE=1 keeps going)"
    continue
  fi
  if ! reason="$(precheck "$s")"; then record "$s" SKIPPED - 0 "$reason"; continue; fi
  log="$OUT/$s.log"
  t0="$(now)"
  bash -c "${CMD[$s]}" 2>&1 | strip >"$log"
  rc="${PIPESTATUS[0]}"
  secs="$(awk -v a="$t0" -v b="$(now)" 'BEGIN { printf "%.1f", b - a }')"
  status=PASS; [ "$rc" -ne 0 ] && status=FAIL
  summary="$(summarize "$s" "$rc" "$log")"
  if [ "$status" = FAIL ] && [ "$s" = manifest ] && [ "$rc" -eq 1 ] && [ "${CI_LOCAL_MANIFEST_REGEN_LAST:-0}" = 1 ]; then
    status=WARN; summary="expected: release/manifest.json is regenerated last by the integrator; $summary"
  fi
  record "$s" "$status" "$rc" "$secs" "$summary"
  if [ "$status" = FAIL ]; then nfail=$((nfail + 1)); [ -z "$failed_stage" ] && failed_stage="$s"; fi
done

ev_rc=0
if [ "$EVIDENCE" = 1 ]; then
  python scripts/ci_evidence.py --results "$RESULTS" --logs-dir "$OUT" \
    --out-dir "${CI_LOCAL_EVIDENCE_DIR:-docs/regulatory/evidence}" ${CI_LOCAL_NOTE:+--note "$CI_LOCAL_NOTE"} || ev_rc=2
fi
echo "logs: $OUT"
[ "$nfail" -gt 0 ] && exit 1
exit "$ev_rc"
