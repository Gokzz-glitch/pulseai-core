#!/usr/bin/env bash
# Re-run the two published evaluations from raw PhysioNet data and compare with the committed reports.
#
#   scripts/reproduce/run_all.sh [--with-refit]
#
# What it does (nothing here edits your checkout; the evaluation scripts write into a throw-away snapshot):
#   1. snapshot the committed code (git archive HEAD) into $PULSE_OUT/work, so test_results/ and
#      backend/rhythm_params.json in your checkout are never overwritten
#   2. create a venv (python 3.10-3.12) with requirements-ci.txt + wfdb, unless $PYTHON is set
#   3. download MIT-BIH 1.0.0 and CinC 2017 training set 1.0.0 (both ODC-By 1.0) into $PULSE_DATA,
#      check sizes/SHA-256 and extract
#   4. python scripts/qrs_eval_mitdb.py                         (MIT-BIH QRS, Se / +P)
#      python scripts/rhythm_fit_eval.py --data <training2017>  (CinC 2017 held-out half; NO --fit)
#   5. compare every field with the committed test_results/*.json via compare_reports.py
#   --with-refit also refits on the development half in the snapshot and compares the parameters
#   with backend/rhythm_params.json (never scores the held-out half again).
#
# Exit code 0 only if every comparison reproduced. Needs bash, tar, python 3.10-3.12 (git optional).
# About 176 MB of downloads (done by python, not curl) and about a minute of compute on 1 core.
# Tested on Linux only; on Windows use WSL or Git Bash.
#
# Environment: PULSE_DATA (default /tmp/pulse-data)  PULSE_OUT (default /tmp/pulseai-reproduction)
#              PULSE_VENV (default /tmp/pulseai-repro-venv)  PYTHON (use this interpreter, skip venv)
#              NICE_LEVEL (default 10)
set -uo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
DATA=${PULSE_DATA:-/tmp/pulse-data}
OUT=${PULSE_OUT:-/tmp/pulseai-reproduction}
VENV=${PULSE_VENV:-/tmp/pulseai-repro-venv}
NICE_LEVEL=${NICE_LEVEL:-10}
WITH_REFIT=0
[ "${1:-}" = "--with-refit" ] && WITH_REFIT=1

die() { echo "run_all.sh: $*" >&2; exit 2; }
now() { date +%s.%N; }
elapsed() { awk -v a="$1" -v b="$2" 'BEGIN{printf "%.1f", b-a}'; }

mkdir -p "$OUT" "$DATA" || die "cannot create $OUT / $DATA"
WORK="$OUT/work"; COMMITTED="$OUT/committed"; REGEN="$OUT/regenerated"
rm -rf "$WORK" "$COMMITTED" "$REGEN"; mkdir -p "$WORK" "$COMMITTED" "$REGEN"

# 1. snapshot of the committed code ------------------------------------------------------------
if git -C "$REPO" rev-parse HEAD >/dev/null 2>&1; then
  git -C "$REPO" archive HEAD | tar -x -C "$WORK" || die "git archive failed"
  if [ -n "$(git -C "$REPO" status --porcelain -- backend scripts 2>/dev/null)" ]; then
    echo "WARNING: backend/ or scripts/ have uncommitted changes; this run uses the committed HEAD, not your working tree."
  fi
else
  (cd "$REPO" && tar --exclude=.git -cf - .) | tar -x -C "$WORK" || die "copy failed"
fi
cp "$WORK/test_results/qrs_eval_mitdb.json" "$WORK/test_results/rhythm_eval_cinc2017.json" "$COMMITTED/" || die "committed reports missing"

# 2. interpreter -------------------------------------------------------------------------------
if [ -z "${PYTHON:-}" ]; then
  if [ ! -x "$VENV/bin/python" ] && [ ! -x "$VENV/Scripts/python.exe" ]; then
    BASE=""
    for c in python3.10 python3.11 python3.12; do command -v "$c" >/dev/null 2>&1 && { BASE=$c; break; }; done
    [ -n "$BASE" ] || die "need python 3.10-3.12 (numpy==1.26.4 has no wheel for newer); or set PYTHON=/path/to/python"
    "$BASE" -m venv "$VENV" || die "venv creation failed"
  fi
  PYTHON="$VENV/bin/python"; [ -x "$PYTHON" ] || PYTHON="$VENV/Scripts/python.exe"
  "$PYTHON" -m pip install -q -r "$WORK/requirements-ci.txt" wfdb || die "pip install failed"
fi
"$PYTHON" -c "import numpy, scipy, wfdb" || die "$PYTHON lacks numpy/scipy/wfdb"

# 3. data + environment ------------------------------------------------------------------------
"$PYTHON" -I "$HERE/prepare.py" env --repo "$WORK" --git "$REPO" --out "$OUT/environment.json" >/dev/null
"$PYTHON" -I "$HERE/prepare.py" data --dest "$DATA" | tee "$OUT/data.log"
DATA_RC=${PIPESTATUS[0]}
MITDB=$(sed -n 's/^MITDB_DIR=//p' "$OUT/data.log"); CINC=$(sed -n 's/^CINC_DIR=//p' "$OUT/data.log")
[ -d "$MITDB" ] && [ -d "$CINC" ] || die "data preparation failed (see $OUT/data.log)"
cp "$DATA/data_manifest.json" "$OUT/"

# 4. evaluations (inside the snapshot) -----------------------------------------------------------
cd "$WORK" || die "no snapshot"
t0=$(now)
nice -n "$NICE_LEVEL" "$PYTHON" -I scripts/qrs_eval_mitdb.py --db "$MITDB" > "$OUT/qrs_eval.log" 2>&1; QRS_RC=$?
t1=$(now)
nice -n "$NICE_LEVEL" "$PYTHON" -I scripts/rhythm_fit_eval.py --data "$CINC" > "$OUT/rhythm_eval.log" 2>&1; CINC_RC=$?
t2=$(now)
cp test_results/qrs_eval_mitdb.json test_results/rhythm_eval_cinc2017.json "$REGEN/" 2>/dev/null
QRS_S=$(elapsed "$t0" "$t1"); CINC_S=$(elapsed "$t1" "$t2")

# 5. compare ----------------------------------------------------------------------------------
echo; echo "=== comparison with the committed reports ==="
"$PYTHON" -I "$HERE/compare_reports.py" "$COMMITTED/qrs_eval_mitdb.json" "$REGEN/qrs_eval_mitdb.json" | tee "$OUT/compare_qrs.txt"
CMP_QRS=${PIPESTATUS[0]}
"$PYTHON" -I "$HERE/compare_reports.py" "$COMMITTED/rhythm_eval_cinc2017.json" "$REGEN/rhythm_eval_cinc2017.json" | tee "$OUT/compare_cinc.txt"
CMP_CINC=${PIPESTATUS[0]}

REFIT_RC="skipped"
if [ "$WITH_REFIT" = 1 ]; then
  nice -n "$NICE_LEVEL" "$PYTHON" -I "$HERE/refit_check.py" --work "$WORK" --data "$CINC" | tee "$OUT/compare_params.txt"
  REFIT_RC=${PIPESTATUS[0]}
fi

echo; echo "=== summary ==="
echo "evaluation exit codes: qrs=$QRS_RC cinc=$CINC_RC  | data check exit: $DATA_RC"
echo "wall time: qrs ${QRS_S}s, cinc ${CINC_S}s   outputs: $OUT"
echo "compare: qrs=$CMP_QRS cinc=$CMP_CINC refit=$REFIT_RC   (0 = reproduced, 1 = REPRODUCTION FAILURE, 2 = error)"
{ echo "{\"qrs_eval_s\": $QRS_S, \"cinc_eval_s\": $CINC_S}"; } > "$OUT/timing.json"
FAIL=0
for rc in "$QRS_RC" "$CINC_RC" "$CMP_QRS" "$CMP_CINC" "$DATA_RC"; do [ "$rc" = 0 ] || FAIL=1; done
[ "$REFIT_RC" = skipped ] || [ "$REFIT_RC" = 0 ] || FAIL=1
[ "$FAIL" = 0 ] && echo "RESULT: REPRODUCED" || echo "RESULT: NOT REPRODUCED (see above)"
exit "$FAIL"
