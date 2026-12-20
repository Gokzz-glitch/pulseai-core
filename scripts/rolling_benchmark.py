"""Reproduce the bounded-history candidate. Stage the same inputs as context_benchmark."""
import json
import sys
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor
import numpy as np
from scipy.signal import resample_poly
from sklearn.ensemble import GradientBoostingClassifier
from sklearn.metrics import precision_recall_curve
from context_benchmark import validate, EXTRA, SPLITS, export, report, ROOT
from recorded_benchmark import read_signal, prepare, scores
from rolling_screen import RollingScreen, combined, predict_scores


# Relative RR, shape similarity, relative amplitude and slope. Keep both block extrema.
SELECT = [start + i for start in (1, 16) for i in (2,3,4,5,6,7,8,9,10,13,14)]


def extract(path):
    raw = read_signal(path)
    screen = RollingScreen()
    # Resample each complete block independently so future data cannot leak in.
    context = np.array([screen.push(resample_poly(block, 25, 18))
                        for block in raw[:902*720].reshape(-1, 720)])
    x, y, _, idx = prepare(path, with_indices=True)
    gate = json.loads((ROOT/"research/quality.json").read_text())
    keep = scores(gate, x) < gate["threshold"]
    return combined(context[idx], x), y, keep


def run(root, out, workers, relative=False):
    validate(root)
    out.mkdir(exist_ok=True, parents=True)
    result = {}
    prefix = "relative" if relative else "rolling"
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for name, ids in {**SPLITS, "replication": EXTRA, "noise": "bw em ma"}.items():
            folder = "noise" if name == "noise" else "data"
            records = list(pool.map(extract, [root/folder/r for r in ids.split()]))
            x, y, keep = map(np.concatenate, zip(*records))
            # Balance each record's contribution without oversampling rare beats.
            if relative:
                x = x[:, SELECT]
                records = [(f[:, SELECT], labels, mask) for f,labels,mask in records]
            if name == "train":
                weights = np.concatenate([np.full(len(labels), len(y)/len(records)/len(labels))
                                          for _, labels, _ in records if len(labels)])
                clf = GradientBoostingClassifier(n_estimators=48, learning_rate=.1,
                    max_depth=3, min_samples_leaf=60 if relative else 24, random_state=42).fit(
                        x, y, sample_weight=weights if relative else None)
                result[name] = dict(n=len(y), positives=int(y.sum()))
                continue
            if name == "validation":
                pr, rc, cuts = precision_recall_curve(y, clf.predict_proba(x)[:, 1])
                threshold = float(cuts[np.argmax((2*pr*rc/(pr+rc+1e-12))[:-1])])
                model = export(clf, threshold)
                model["feature_count"] = x.shape[1]
                if relative:
                    model["columns"] = SELECT
                (out/f"{prefix}_model.json").write_text(json.dumps(model, separators=(",",":"))+"\n")
            p = predict_scores(model, x)
            np.testing.assert_allclose(p, clf.predict_proba(x)[:, 1], rtol=0, atol=1e-10)
            if name == "noise":
                late = np.arange(len(p)) % 902 >= 452
                result[name] = dict(late_n=int(late.sum()), late_flags=int((p[late]>=threshold).sum()),
                    late_flags_after_gate=int((p[late & keep]>=threshold).sum()))
            else:
                result[name] = report(y, p, threshold)
                result[name]["after_gate"] = report(y[keep], p[keep], threshold)
                result[name]["rejected_positive"] = int(y[~keep].sum())
                result[name]["all_positive_recall_after_gate"] = float(((p>=threshold)&keep&y.astype(bool)).sum()/y.sum())
                result[name+"_records"] = {rid:report(labels, predict_scores(model, f), threshold)
                    for rid,(f,labels,_) in zip(ids.split(), records)}
            print(name, result[name], flush=True)
    (out/f"{prefix}_results.json").write_text(json.dumps(result, indent=2, allow_nan=False)+"\n")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--relative", action="store_true")
    run(**vars(parser.parse_args()))
