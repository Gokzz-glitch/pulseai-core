"""Exploratory noise rejection. Separate time blocks, same noise sources."""
import sys
import json
from pathlib import Path
import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler
from recorded_benchmark import verify, prepare, SPLITS, features, scores, metrics, explain


def run(root, out):
    verify(root)
    screen = json.loads((out/"screen.json").read_text())
    train = np.concatenate([prepare(root/"data"/r)[0] for r in SPLITS["train"].split()])
    noise = [prepare(root/"noise"/r)[0] for r in ("bw", "em", "ma")]
    if any(len(a) != 902 for a in noise):
        raise ValueError("Time split requires all 902 source windows")
    x = np.concatenate([train] + [a[:450] for a in noise])
    y = (np.arange(len(x)) >= len(train)).astype(int)
    f = features(x)
    scaler = StandardScaler().fit(f)
    fit = LogisticRegression(class_weight="balanced", max_iter=2000).fit(scaler.transform(f), y)
    gate = dict(mean=scaler.mean_.tolist(), scale=scaler.scale_.tolist(),
                bias=float(fit.intercept_[0]), weights=fit.coef_[0].tolist(), threshold=.5)
    (out/"quality.json").write_text(json.dumps(gate, indent=2)+"\n")
    result = {}
    for name, a in zip(("bw", "em", "ma"), noise):
        # Leave two windows unused between temporal partitions.
        a = a[452:]
        keep = scores(gate, a) < gate["threshold"]
        flagged = scores(screen, a) >= screen["threshold"]
        result[name] = dict(total=len(a), admitted=int(keep.sum()),
                            flags_before=int(flagged.sum()), flags_after=int((keep & flagged).sum()))
    rows = [prepare(root/"data"/r) for r in SPLITS["test"].split()]
    x = np.concatenate([r[0] for r in rows])
    y = np.concatenate([r[1] for r in rows])
    keep = scores(gate, x) < gate["threshold"]
    p = scores(screen, x)
    result["retained_ecg"] = metrics(y[keep], p[keep], screen["threshold"])
    result["rejected_ecg"] = dict(total=int((~keep).sum()), positive=int(y[~keep].sum()))
    result["overall_sensitivity"] = result["retained_ecg"]["tp"]/int(y.sum())
    idx = np.flatnonzero(keep & (p >= screen["threshold"]))[0]
    result["first_retained_flag"] = dict(test_index=int(idx), true_label=int(y[idx]),
                                         attribution=explain(screen, x[idx]))
    (out/"quality_evaluation.json").write_text(json.dumps(result, indent=2)+"\n")
    print(result)


if __name__ == "__main__":
    run(Path(sys.argv[1]), Path(sys.argv[2]))
