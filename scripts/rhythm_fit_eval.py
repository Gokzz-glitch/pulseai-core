"""Fit the AF screen on one half of PhysioNet/CinC 2017, freeze it, score the other half.

    # data (99 MB, ODC-By 1.0): https://physionet.org/content/challenge-2017/1.0.0/
    python scripts/rhythm_fit_eval.py --data PATH/training2017 [--fit]

Split: a record goes to the development half when the first byte of
sha256(record name) is even, otherwise to the held-out half. The split never
changes and needs no random seed.

--fit   On the development half only: choose the signal-quality thresholds, fit
        a logistic regression (AF vs everything else) on RR-interval features,
        and pick the two decision thresholds. Writes backend/rhythm_params.json.
Always  Scores the held-out half through backend/rhythm.analyze_strip (the code
        path the API runs) with the frozen parameters, and writes
        test_results/rhythm_eval_cinc2017.json.

Recordings are 300 Hz AliveCor single-lead strips (9-61 s); they are resampled
to 500 Hz, the backend's rate, before analysis. Labels: N normal, A AF,
O other rhythm, ~ noisy.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from scipy import io as sio
from scipy import signal as sps

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
import rhythm  # noqa: E402

FS = 500
FS_IN = 300
PARAMS_OUT = ROOT / "backend" / "rhythm_params.json"
REPORT_OUT = ROOT / "test_results" / "rhythm_eval_cinc2017.json"


def half(name: str) -> str:
    return "dev" if hashlib.sha256(name.encode()).digest()[0] % 2 == 0 else "test"


def load(data: Path, name: str) -> np.ndarray:
    v = sio.loadmat(str(data / f"{name}.mat"))["val"][0].astype(np.float64)
    return sps.resample_poly(v, FS // 100, FS_IN // 100)


def wilson(k: int, n: int, z: float = 1.959964) -> list:
    if n == 0:
        return [None, None]
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return [round(c - h, 4), round(c + h, 4)]


def rate(k: int, n: int) -> dict:
    return {"k": k, "n": n, "value": round(k / n, 4) if n else None, "ci95_wilson": wilson(k, n)}


def dev_features(data: Path, names: list) -> list:
    rows = []
    for i, nm in enumerate(names):
        raw = load(data, nm)
        x = rhythm._notch(raw - raw.mean(), FS, 50.0)   # same steps as rhythm.analyze_strip
        wide = rhythm._bandpass(x, FS, 0.5, 40.0)
        beats = rhythm.detect_qrs(x, FS)
        q = rhythm.signal_quality(raw, FS, beats, wide)
        row = {"name": nm, "n": raw.size, "q": q, "feats": None, "hr": None}
        if beats.size >= rhythm.MIN_BEATS:
            rr = np.diff(beats) / FS
            row["feats"] = rhythm.rr_features(rr, wide, beats, FS)
            row["hr"] = float(60.0 / np.median(rr))
        rows.append(row)
        if (i + 1) % 500 == 0:
            print(f"  features {i + 1}/{len(names)}")
    return rows


def passes(row: dict, qp: dict) -> bool:
    q = row["q"]
    return (row["n"] >= rhythm.MIN_STRIP_S * FS and not q["flat"]
            and q["saturated_fraction"] <= qp["max_saturated_fraction"]
            and q["n_beats"] >= rhythm.MIN_BEATS and row["feats"] is not None
            and q["template_corr"] >= qp["min_template_corr"] and q["kurtosis"] >= qp["min_kurtosis"])


def fit_logistic(X: np.ndarray, y: np.ndarray, l2: float = 1.0, iters: int = 50) -> tuple:
    """IRLS with an L2 penalty on the weights (not the intercept)."""
    Xb = np.hstack([X, np.ones((X.shape[0], 1))])
    w = np.zeros(Xb.shape[1])
    pen = np.eye(Xb.shape[1]) * l2
    pen[-1, -1] = 0.0
    for _ in range(iters):
        p = 1.0 / (1.0 + np.exp(-np.clip(Xb @ w, -40, 40)))
        g = Xb.T @ (p - y) + pen @ w
        H = (Xb * (p * (1 - p))[:, None]).T @ Xb + pen
        step = np.linalg.solve(H, g)
        w -= step
        if np.max(np.abs(step)) < 1e-8:
            break
    return w[:-1], float(w[-1])


def do_fit(data: Path, labels: dict) -> dict:
    names = sorted(n for n in labels if half(n) == "dev")
    print(f"dev half: {len(names)} records {dict(Counter(labels[n] for n in names))}")
    rows = dev_features(data, names)

    # 1) quality thresholds: catch as many '~' as possible while rejecting <= 5% of N and A.
    best = None
    for sat in (0.02, 0.05, 0.10):
        for tc in np.arange(0.30, 0.86, 0.05):
            for ku in np.arange(2.0, 6.01, 0.5):
                qp = {"max_saturated_fraction": sat, "min_template_corr": round(float(tc), 2),
                      "min_kurtosis": round(float(ku), 2)}
                good = [r for r in rows if labels[r["name"]] in "NA"]
                noisy = [r for r in rows if labels[r["name"]] == "~"]
                lost = sum(not passes(r, qp) for r in good) / len(good)
                caught = sum(not passes(r, qp) for r in noisy) / len(noisy)
                if lost <= 0.05 and (best is None or caught > best[0] or (caught == best[0] and lost < best[1])):
                    best = (caught, lost, qp)
    qp = best[2]
    print(f"quality: {qp}  noisy caught {best[0]:.3f}, N/A rejected {best[1]:.3f}")

    # 2) logistic AF score on records that pass quality and sit in the analysable HR band.
    usable = [r for r in rows if passes(r, qp) and rhythm.HR_LOW <= r["hr"] <= rhythm.HR_AF_HIGH
              and labels[r["name"]] in "NAO"]
    X = np.array([[r["feats"][k] for k in rhythm.FEATURE_NAMES] for r in usable])
    y = np.array([1.0 if labels[r["name"]] == "A" else 0.0 for r in usable])
    mu, sd = X.mean(axis=0), X.std(axis=0) + 1e-9
    coef, icpt = fit_logistic((X - mu) / sd, y)
    model = {"features": list(rhythm.FEATURE_NAMES), "mean": mu.round(6).tolist(),
             "scale": sd.round(6).tolist(), "coef": coef.round(6).tolist(), "intercept": round(icpt, 6)}
    scores = np.array([rhythm.af_score(r["feats"], {"af_model": model}) for r in usable])
    lab = np.array([labels[r["name"]] for r in usable])

    # 3) thresholds: AF call flags <= 2% of N; regular call misses <= 2% of A.
    t_af = float(np.quantile(scores[lab == "N"], 0.98))
    t_reg = float(np.quantile(scores[lab == "A"], 0.02))
    if t_reg >= t_af:  # no gap left: collapse to one threshold
        t_reg = t_af = (t_reg + t_af) / 2
    print(f"thresholds: af >= {t_af:.4f}, regular <= {t_reg:.4f}; usable dev records {len(usable)}")

    params = {
        "algorithm": rhythm.ALGORITHM_VERSION,
        "quality": qp,
        "af_model": model,
        "thresholds": {"af": round(t_af, 6), "regular": round(t_reg, 6)},
        "provenance": {
            "dataset": "PhysioNet/CinC Challenge 2017 training set v1.0.0 (ODC-By 1.0)",
            "split": "development half = first byte of sha256(record name) even",
            "dev_records": len(names), "dev_records_used_for_af_model": len(usable),
            "rules": "quality: maximise noisy-record rejection with <=5% of N/A rejected; "
                     "AF threshold = 98th percentile of N scores; regular threshold = 2nd percentile of A scores",
            "fitted_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "fitted_by": "scripts/rhythm_fit_eval.py --fit",
        },
    }
    PARAMS_OUT.write_text(json.dumps(params, indent=2) + "\n")
    print(f"wrote {PARAMS_OUT.relative_to(ROOT)}")
    return params


def evaluate(data: Path, labels: dict, params: dict) -> dict:
    names = sorted(n for n in labels if half(n) == "test")
    print(f"held-out half: {len(names)} records {dict(Counter(labels[n] for n in names))}")
    conf = {c: Counter() for c in "NAO~"}
    for i, nm in enumerate(names):
        res = rhythm.analyze_strip(load(data, nm), FS, params=params)
        conf[labels[nm]][res["category"]] += 1
        if (i + 1) % 500 == 0:
            print(f"  scored {i + 1}/{len(names)}")
    rhythm_calls = ("POSSIBLE_AF", "REGULAR_NO_AF")
    A, N, O, Z = conf["A"], conf["N"], conf["O"], conf["~"]
    nA, nN, nO, nZ = (sum(c.values()) for c in (A, N, O, Z))
    a_called = A["POSSIBLE_AF"] + A["REGULAR_NO_AF"]
    n_called = N["POSSIBLE_AF"] + N["REGULAR_NO_AF"]
    flagged = sum(conf[c]["POSSIBLE_AF"] for c in "NAO~")
    report = {
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "algorithm": rhythm.ALGORITHM_VERSION,
        "dataset": "PhysioNet/CinC Challenge 2017 training set v1.0.0, held-out half (never used for fitting)",
        "params_fitted_utc": params.get("provenance", {}).get("fitted_utc"),
        "records": {"N": nN, "A": nA, "O": nO, "~": nZ},
        "confusion": {k: dict(v) for k, v in conf.items()},
        "metrics": {
            "af_sensitivity_when_classified": rate(A["POSSIBLE_AF"], a_called),
            "af_specificity_vs_normal_when_classified": rate(N["REGULAR_NO_AF"], n_called),
            "af_detected_of_all_af_records": rate(A["POSSIBLE_AF"], nA),
            "normal_flagged_as_af_of_all_normal": rate(N["POSSIBLE_AF"], nN),
            "other_rhythm_flagged_as_af": rate(O["POSSIBLE_AF"], nO),
            "noisy_reported_as_poor_recording": rate(Z["POOR_RECORDING"], nZ),
            "noisy_given_a_rhythm_call": rate(sum(Z[c] for c in rhythm_calls), nZ),
            "ppv_of_possible_af_at_dataset_prevalence": rate(A["POSSIBLE_AF"], flagged),
            "inconclusive_or_poor_af": rate(nA - a_called, nA),
            "inconclusive_or_poor_normal": rate(nN - n_called, nN),
        },
        "notes": [
            "Scores and thresholds were frozen on the development half before this half was scored.",
            "CinC 2017 strips were recorded with AliveCor hand-held devices; performance on AD8232 chest "
            "electrodes is not measured. Recordings are not guaranteed one per patient.",
            "Reference labels are the dataset's expert labels, not a 12-lead ECG read.",
            "History: the held-out half was scored once before, with the six RR features only "
            "(AF sensitivity when classified 0.971, normal inconclusive 0.339). The P-wave-region "
            "feature was then chosen by 5-fold cross-validation inside the development half only, "
            "and this half was scored a second time (sensitivity 0.965, normal inconclusive 0.282). "
            "This third run only aligns the fitting script with the deployed steps (50 Hz notch, "
            "quality measured on the raw strip); nothing was changed in response to test results.",
        ],
    }
    REPORT_OUT.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report["metrics"], indent=2))
    print(f"wrote {REPORT_OUT.relative_to(ROOT)}")
    return report


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True, help="folder with REFERENCE.csv and the .mat files")
    ap.add_argument("--fit", action="store_true")
    args = ap.parse_args()
    data = Path(args.data)
    with open(data / "REFERENCE.csv", newline="") as fh:
        labels = {r[0]: r[1] for r in csv.reader(fh)}
    params = do_fit(data, labels) if args.fit else rhythm.load_params(PARAMS_OUT)
    evaluate(data, labels, params)
    return 0


if __name__ == "__main__":
    sys.exit(main())
