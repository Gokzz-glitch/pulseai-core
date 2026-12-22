"""Measure the pacemaker-like spike pre-filter (backend/spike_filter.py): what it costs and what it catches.

    python scripts/spike_filter_eval.py --cinc PATH/training2017 --mitdb PATH/mit-bih-arrhythmia-database-1.0.0

1. Cost: strips of PhysioNet/CinC 2017 that the filter refuses, per label and per half (split as in
   rhythm_fit_eval.py). The filter's constants were written from the shape of a pacing pulse; the upper
   interval bound was widened from 1.5 s to 2.0 s on synthetic strips. No constant was fitted on CinC data.
2. Real pacing: 30 s windows of every MIT-BIH record, both channels, at the native 360 Hz and resampled to
   500 Hz. Records 102, 104, 107 and 217 contain paced beats (MIT-BIH annotation code "/").
3. Synthetic: the `pacer_regular` family of scripts/fuzz_rhythm.py, seeds 0 to N-1.

Writes test_results/spike_filter_eval.json. Takes about 2 minutes on 4 cores.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import warnings
from collections import Counter
from multiprocessing import Pool
from pathlib import Path

import numpy as np
from scipy import signal as sps

ROOT = Path(__file__).resolve().parents[1]
for sub in ("backend", "scripts", "tests"):
    sys.path.insert(0, str(ROOT / sub))
import fuzz_rhythm as fz  # noqa: E402
import rhythm  # noqa: E402
import rhythm_fit_eval as fe  # noqa: E402
import spike_filter  # noqa: E402

PACED = ("102", "104", "107", "217")
FS = 500
MIT_FS = 360
WINDOW_S = 30


def _cinc_one(job):
    data, name, label = job
    return label, fe.half(name), spike_filter.has_spike_train(fe.load(Path(data), name), FS)


def cinc(data: Path, pool) -> dict:
    with open(data / "REFERENCE.csv", newline="", encoding="utf-8") as fh:
        jobs = [(str(data), name, label) for name, label in csv.reader(fh)]
    n, refused = Counter(), Counter()
    for label, half, hit in pool.imap_unordered(_cinc_one, jobs, chunksize=50):
        n[half, label] += 1
        refused[half, label] += hit
    return {half: {label: {"strips": n[half, label], "refused": refused[half, label]} for label in "NAO~"}
            for half in ("dev", "test")}


def read_212(path: Path) -> np.ndarray:
    b = np.frombuffer(path.read_bytes(), np.uint8).reshape(-1, 3).astype(int)
    a = b[:, 0] | ((b[:, 1] & 15) << 8)
    c = b[:, 2] | ((b[:, 1] >> 4) << 8)
    return np.stack([np.where(v > 2047, v - 4096, v) for v in (a, c)]).astype(float)


def _mit_one(job):
    folder, rec = job
    x, size = read_212(Path(folder) / f"{rec}.dat"), MIT_FS * WINDOW_S
    out = Counter()
    for ch in (0, 1):
        for i in range(0, x.shape[1] - size + 1, size):
            raw = x[ch, i:i + size]
            up = sps.resample_poly(raw, 25, 18)
            hit = spike_filter.has_spike_train(up, FS)
            out["windows"] += 1
            out["refused_360hz"] += spike_filter.has_spike_train(raw, MIT_FS)
            out["refused_500hz"] += hit
            out["possible_af_after_filter"] += (not hit) and rhythm.analyze_strip(up, FS)["category"] == "POSSIBLE_AF"
    return rec, dict(out)


def mitdb(folder: Path, pool) -> dict:
    recs = sorted(p.stem for p in folder.glob("*.dat"))
    rows = dict(pool.imap_unordered(_mit_one, [(str(folder), r) for r in recs]))
    keys = ("windows", "refused_360hz", "refused_500hz", "possible_af_after_filter")
    total = {g: {k: sum(rows[r].get(k, 0) for r in recs if (r in PACED) == (g == "paced")) for k in keys}
             for g in ("paced", "not_paced")}
    return {"records": len(recs), "paced_records": {r: {k: rows[r].get(k, 0) for k in keys} for r in PACED},
            "total": total}


def _synthetic_one(seed):
    warnings.simplefilter("ignore")
    rng = np.random.default_rng(seed)
    fs = int(rng.choice(fz.FS_VALID))
    fz.LAST_PICKS.clear()
    x, kw = fz.FAMILIES["pacer_regular"](rng, fs)
    on_ecg = bool(fz.LAST_PICKS)
    return on_ecg, fs, spike_filter.has_spike_train(x, fs), rhythm.analyze_strip(x, float(fs), **kw)["category"]


def synthetic(n: int, pool) -> dict:
    rows = pool.map(_synthetic_one, range(n), chunksize=50)
    out = {}
    for name, flag in (("spikes_on_ecg", True), ("spikes_only", False)):
        part = [r for r in rows if r[0] == flag]
        af = [r for r in part if r[3] == "POSSIBLE_AF"]
        out[name] = {"strips": len(part), "refused": sum(r[2] for r in part),
                     "possible_af_without_filter": len(af), "possible_af_with_filter": sum(not r[2] for r in af),
                     "missed_by_sampling_rate": dict(Counter(str(r[1]) for r in part if not r[2]))}
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--cinc", type=Path)
    ap.add_argument("--mitdb", type=Path)
    ap.add_argument("--synthetic", type=int, default=3000)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--out", type=Path, default=ROOT / "test_results" / "spike_filter_eval.json")
    a = ap.parse_args()
    report = {"filter": {k: getattr(spike_filter, k) for k in (
        "MIN_SPIKES", "MIN_RATIO_TO_QRS", "MIN_RATIO_TO_NOISE", "MERGE_S", "INTERVAL_RANGE_S", "REGULAR_FRACTION",
        "REGULAR_TOL", "AMPLITUDE_CV_MAX")}}
    with Pool(a.jobs) as pool:
        if a.cinc:
            report["cinc2017"] = cinc(a.cinc, pool)
        if a.mitdb:
            report["mitdb"] = mitdb(a.mitdb, pool)
        report["synthetic"] = synthetic(a.synthetic, pool)
    text = json.dumps(report, indent=2) + "\n"
    a.out.write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
