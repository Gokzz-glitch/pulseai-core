"""QRS detector check on MIT-BIH with EC57-style beat-by-beat matching.

    python scripts/fetch_mitdb.py                 # once
    pip install wfdb
    python scripts/qrs_eval_mitdb.py [--db PATH]

- Signal: channel 0 (MLII in most records), resampled 360 -> 500 Hz, the backend rate.
- A detection matches a reference beat within 150 ms (the window ANSI/AAMI EC57
  uses; we did not have the standard text, so this is "EC57-style", not a claim
  of conformance).
- Records with paced beats (102, 104, 107, 217) are excluded, as is common
  practice for EC57-style reporting. Ventricular flutter episodes ('[' to ']')
  are excluded from both reference and detections.
- Reports gross sensitivity and positive predictivity, per record and pooled,
  and for the de Chazal DS1/DS2 halves. Nothing is tuned on DS2.

Writes test_results/qrs_eval_mitdb.json.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from scipy import signal as sps

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from rhythm import ALGORITHM_VERSION, detect_qrs  # noqa: E402

FS_OUT = 500
MATCH_S = 0.150
BEAT_SYMBOLS = set("NLRBAaJSVrFejnE/fQ?")
PACED = {"102", "104", "107", "217"}
DS1 = "101 106 108 109 112 114 115 116 118 119 122 124 201 203 205 207 208 209 215 220 223 230".split()
DS2 = "100 103 105 111 113 117 121 123 200 202 210 212 213 214 219 221 222 228 231 232 233 234".split()


def match(ref: np.ndarray, det: np.ndarray, tol: int) -> tuple[int, int, int]:
    used = np.zeros(det.size, dtype=bool)
    tp = 0
    j = 0
    for r in ref:
        while j < det.size and det[j] < r - tol:
            j += 1
        k = j
        best = -1
        while k < det.size and det[k] <= r + tol:
            if not used[k] and (best < 0 or abs(det[k] - r) < abs(det[best] - r)):
                best = k
            k += 1
        if best >= 0:
            used[best] = True
            tp += 1
    return tp, ref.size - tp, int((~used).sum())


def main() -> int:
    import wfdb  # evaluation-only dependency

    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(ROOT / "mit-bih-arrhythmia-database-1.0.0"))
    args = ap.parse_args()
    db = Path(args.db)
    records = [r for r in (db / "RECORDS").read_text().split() if r not in PACED]
    per = {}
    for rec in records:
        sig, fields = wfdb.rdsamp(str(db / rec), channels=[0])
        ann = wfdb.rdann(str(db / rec), "atr")
        fs_in = fields["fs"]
        x = sps.resample_poly(sig[:, 0], FS_OUT, int(fs_in))
        scale = FS_OUT / fs_in
        samples = np.asarray(ann.sample) * scale
        syms = np.asarray(ann.symbol)
        excl = []
        start = None
        for s, sym in zip(samples, syms):
            if sym == "[":
                start = s
            elif sym == "]" and start is not None:
                excl.append((start, s))
                start = None
        ref = np.array([s for s, sym in zip(samples, syms) if sym in BEAT_SYMBOLS])
        det = detect_qrs(x, FS_OUT).astype(float)
        for a, b in excl:
            ref = ref[(ref < a) | (ref > b)]
            det = det[(det < a) | (det > b)]
        tp, fn, fp = match(np.round(ref).astype(int), np.round(det).astype(int), int(MATCH_S * FS_OUT))
        per[rec] = {"tp": tp, "fn": fn, "fp": fp,
                    "se": round(tp / max(1, tp + fn), 4), "ppv": round(tp / max(1, tp + fp), 4)}
        print(f"{rec}: Se {per[rec]['se']:.4f}  +P {per[rec]['ppv']:.4f}  (TP {tp} FN {fn} FP {fp})")

    def pool(keys):
        tp = sum(per[k]["tp"] for k in keys if k in per)
        fn = sum(per[k]["fn"] for k in keys if k in per)
        fp = sum(per[k]["fp"] for k in keys if k in per)
        return {"records": len([k for k in keys if k in per]), "tp": tp, "fn": fn, "fp": fp,
                "se": round(tp / max(1, tp + fn), 4), "ppv": round(tp / max(1, tp + fp), 4)}

    report = {
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "algorithm": ALGORITHM_VERSION,
        "database": "MIT-BIH Arrhythmia Database 1.0.0 (PhysioNet, ODC-By 1.0)",
        "method": "channel 0 resampled to 500 Hz; 150 ms match window; paced records 102/104/107/217 "
                  "and ventricular-flutter episodes excluded; EC57-style, not a conformance claim",
        "all": pool(records), "ds1": pool(DS1), "ds2": pool(DS2),
        "worst_records_by_se": sorted(per, key=lambda k: per[k]["se"])[:5],
        "per_record": per,
    }
    out = ROOT / "test_results" / "qrs_eval_mitdb.json"
    out.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({k: report[k] for k in ("all", "ds1", "ds2")}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
