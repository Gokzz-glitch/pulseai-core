#!/usr/bin/env python3
"""
Synthetic-signal validation benchmark for PulseAI's real ArrhythmiaEngine.

Nothing here hardcodes a result. It:
  1. builds ground-truth-labelled ECG windows using the repo's OWN generators,
  2. runs the real backend pipeline (process_ecg -> ArrhythmiaEngine.predict),
  3. computes sensitivity / specificity / accuracy / abstention from the
     real predictions versus the known labels.

Signals are synthetic (labelled); the classifier and every number below are real.
Swap `make_*` for a MIT-BIH loader (wfdb) when network access is available to
run the identical harness on real recordings.
"""
import os, sys, json, random
from pathlib import Path
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT))

from signal_processing import process_ecg, extract_beat_window, FS, SEGMENT_LEN  # real DSP
from ml_model import ArrhythmiaEngine                               # real engine
# reuse the repository's own signal generators (no bespoke tuning here)
from test_10cases_age_variety import (
    generate_ecg_normal_rhythm,
    generate_ecg_afib_pattern,
)

RNG = random.Random(20261202)
N_PER_CLASS = int(os.getenv("BENCH_N", "150"))
SECS = SEGMENT_LEN / FS  # window length the engine expects


def _window(sig: np.ndarray) -> np.ndarray:
    """Exact real inference pipeline: clean -> R-peak-centred beat window."""
    cleaned = process_ecg(np.asarray(sig, dtype=float).tolist())
    window = extract_beat_window(cleaned)        # same call the passing tests use
    return np.asarray(window, dtype=float)


def make_nsr():
    hr = RNG.randint(60, 95)
    return _window(generate_ecg_normal_rhythm(SECS + 1.0, heart_rate=hr))

def make_brady():
    hr = RNG.randint(38, 54)
    return _window(generate_ecg_normal_rhythm(SECS + 1.0, heart_rate=hr))

def make_afib():
    amp = RNG.uniform(40.0, 60.0)
    return _window(generate_ecg_afib_pattern(SECS + 1.0, amp))

def make_leadsoff():
    # disconnected lead: flat line + broadband noise (true label = unreadable)
    base = np.zeros(SEGMENT_LEN)
    base += np.random.default_rng(RNG.randint(0, 1 << 30)).normal(0, RNG.uniform(0.5, 1.4), SEGMENT_LEN)
    return _window(base)


GROUPS = {
    "NSR":        make_nsr,
    "Bradycardia": make_brady,
    "AFib":       make_afib,
    "Leads-off":  make_leadsoff,
}

def bucket(pred: str) -> str:
    p = (pred or "").lower()
    if "don't know" in p or "review required" in p:
        return "ABSTAIN"
    if "atrial fib" in p or "afib" in p:
        return "AFib"
    if "normal sinus" in p:
        return "NSR"
    return "OTHER/REVIEW"


def main():
    engine = ArrhythmiaEngine()
    records = []
    for truth, gen in GROUPS.items():
        for _ in range(N_PER_CLASS):
            try:
                res = engine.predict(gen())
            except Exception as e:  # never hide a real failure as a pass
                records.append({"truth": truth, "pred_bucket": "ERROR", "err": str(e), "conf": 0.0})
                continue
            records.append({
                "truth": truth,
                "pred_raw": res.get("classification"),
                "pred_bucket": bucket(res.get("classification")),
                "conf": float(res.get("confidence", 0.0) or 0.0),
                "hr": res.get("heart_rate_bpm"),
                "rr_cv": res.get("rr_cv"),
                "ood": res.get("ood_flag"),
                "review": res.get("needs_manual_review"),
            })

    # ---- compute metrics from the REAL predictions ----
    buckets = ["NSR", "AFib", "OTHER/REVIEW", "ABSTAIN", "ERROR"]
    truths = list(GROUPS)
    conf = {t: {b: 0 for b in buckets} for t in truths}
    for r in records:
        conf[r["truth"]][r["pred_bucket"]] += 1

    def rate(num, den): return round(100.0 * num / den, 1) if den else 0.0

    # AFib detection as a binary task (positive = AFib)
    tp = conf["AFib"]["AFib"]
    fn = N_PER_CLASS - tp
    fp = sum(conf[t]["AFib"] for t in truths if t != "AFib")
    neg_total = N_PER_CLASS * (len(truths) - 1)
    tn = neg_total - fp
    afib_sens = rate(tp, N_PER_CLASS)
    afib_spec = rate(tn, neg_total)

    nsr_correct = conf["NSR"]["NSR"]
    leadsoff_abstain = conf["Leads-off"]["ABSTAIN"] + conf["Leads-off"]["OTHER/REVIEW"]
    mean_conf = {t: round(float(np.mean([r["conf"] for r in records if r["truth"] == t])), 3) for t in truths}

    report = {
        "harness": "synthetic-signal (repo generators) + real ArrhythmiaEngine (heuristic fallback)",
        "n_per_class": N_PER_CLASS,
        "fs": FS, "segment_len": SEGMENT_LEN,
        "confusion_true_x_pred": conf,
        "afib_detection": {"sensitivity_pct": afib_sens, "specificity_pct": afib_spec,
                           "tp": tp, "fn": fn, "fp": fp, "tn": tn},
        "nsr_recall_pct": rate(nsr_correct, N_PER_CLASS),
        "leadsoff_flagged_not_normal_pct": rate(leadsoff_abstain, N_PER_CLASS),
        "mean_confidence_by_truth": mean_conf,
    }

    out = ROOT / "test_results" / "synthetic_benchmark.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(report, indent=2))

    # ---- print ----
    print("\n=== PulseAI synthetic-signal benchmark (real engine) ===")
    print(f"samples/class={N_PER_CLASS}  fs={FS}  window={SEGMENT_LEN}")
    print("\nConfusion  (rows = true label, cols = predicted bucket)")
    hdr = "true\\pred".ljust(13) + "".join(b.ljust(14) for b in buckets)
    print(hdr); print("-" * len(hdr))
    for t in truths:
        print(t.ljust(13) + "".join(str(conf[t][b]).ljust(14) for b in buckets))
    print(f"\nAFib detection   sensitivity={afib_sens}%   specificity={afib_spec}%  (tp={tp} fn={fn} fp={fp} tn={tn})")
    print(f"NSR recall                 = {report['nsr_recall_pct']}%")
    print(f"Leads-off flagged (not 'normal') = {report['leadsoff_flagged_not_normal_pct']}%")
    print(f"mean confidence by truth   = {mean_conf}")
    print(f"\nsaved -> {out}")


if __name__ == "__main__":
    main()
