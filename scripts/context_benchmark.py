"""Offline record-level comparison with fixed validation-only F1 selection."""
import hashlib
import json
import sys
from pathlib import Path
import numpy as np
from sklearn.ensemble import GradientBoostingClassifier
from sklearn.metrics import precision_recall_curve
from recorded_benchmark import (ROOT, SPLITS, verify, read_signal, window_labels,
                                prepare, metrics, scores)
from context_screen import context_features, predict_scores, review_actions

EXTRA = "105 116 121 123 201 220 222"


def validate(root):
    verify(root)
    ids = (" ".join(SPLITS.values())+" "+EXTRA).split()
    if len(ids) != len(set(ids)) or {"201", "202"} <= set(ids):
        raise ValueError("Overlapping subjects")
    for line in (ROOT/"research/replication.sha256").read_text().splitlines():
        digest, name = line.split()
        if hashlib.sha256((root/name).read_bytes()).hexdigest() != digest:
            raise ValueError(name)


def export(clf, threshold):
    trees = []
    for estimator in clf.estimators_[:, 0]:
        t = estimator.tree_
        trees.append(np.column_stack([t.feature, t.threshold, t.children_left,
                                      t.children_right, t.value[:, 0, 0]*clf.learning_rate]).tolist())
    neg, pos = clf.init_.class_prior_
    return dict(bias=float(np.log(pos/neg)), trees=trees, threshold=float(threshold))


def rows(path, compare):
    raw = read_signal(path)
    f = context_features(raw)
    if compare:
        x, y, rejected, indices = prepare(path, with_indices=True)
        return f[indices], y, x, rejected
    labels = window_labels(path, len(raw))
    indices = [j for j, kinds in enumerate(labels) if kinds and kinds <= {1, 5}]
    return f[indices], np.array([int(5 in labels[j]) for j in indices]), None, 0


def report(y, p, threshold):
    m = metrics(y, p, threshold)
    m["f1"] = 2*m["tp"]/max(1, 2*m["tp"]+m["fp"]+m["fn"])
    m["false_flags_per_scored_hour"] = m["fp"]*1800/len(y)
    return m


def run(root, out):
    validate(root)
    out.mkdir(parents=True, exist_ok=True)
    baseline = json.loads((ROOT/"research/screen.json").read_text())
    gate = json.loads((ROOT/"research/quality.json").read_text())
    result = {}
    for part, ids in {**SPLITS, "replication": EXTRA}.items():
        compare = part in ("test", "replication")
        records = [rows(root/"data"/rid, compare) for rid in ids.split()]
        f, y = [np.concatenate([row[i] for row in records]) for i in range(2)]
        if part == "train":
            clf = GradientBoostingClassifier(n_estimators=70, max_depth=3,
                min_samples_leaf=24, learning_rate=.08, random_state=42).fit(f, y)
            result[part] = dict(n=len(y), positive=int(y.sum()))
        elif part == "validation":
            p = clf.predict_proba(f)[:, 1]
            pr, rc, cuts = precision_recall_curve(y, p)
            threshold = cuts[np.argmax((2*pr*rc/(pr+rc+1e-12))[:-1])]
            model = export(clf, threshold)
            (out/"context_model.json").write_text(json.dumps(model, separators=(",",":"))+"\n")
            result[part] = report(y, p, threshold)
        else:
            p = predict_scores(model, f)
            np.testing.assert_allclose(p, clf.predict_proba(f)[:, 1], atol=1e-10, rtol=0)
            windows = np.concatenate([row[2] for row in records])
            old = scores(baseline, windows)
            actions = review_actions(old >= baseline["threshold"], p >= threshold,
                                     scores(gate, windows) >= gate["threshold"])
            result[part+"_exploratory_review"] = {
                action: dict(n=int((actions == action).sum()), positive=int(y[actions == action].sum()))
                for action in ("reacquire", "review", "both_flag", "neither_flags")}
            result[part] = dict(baseline=report(y, old, baseline["threshold"]),
                                context=report(y, p, threshold))
            details = {}
            start = 0
            for rid, (_, target, _, rejected) in zip(ids.split(), records):
                sl = slice(start, start+len(target))
                start += len(target)
                details[rid] = dict(sqi_rejected=rejected, excluded=902-len(target)-rejected,
                    baseline=report(target, old[sl], baseline["threshold"]),
                    context=report(target, p[sl], threshold))
            result[part+"_records"] = details
        print(part, result[part], flush=True)
    result["noise_only"] = {}
    for rid in ("bw", "em", "ma"):
        f = context_features(read_signal(root/"noise"/rid))
        windows, _, _, indices = prepare(root/"noise"/rid, with_indices=True)
        keep = scores(gate, windows) < gate["threshold"]
        late = np.asarray(indices) >= 452
        flags = predict_scores(model, f) >= threshold
        result["noise_only"][rid] = dict(n=len(f), flags=int(flags.sum()),
            later_flags=int(flags[indices][late].sum()),
            later_flags_after_gate=int((flags[indices] & keep & late).sum()))
    (out/"context_results.json").write_text(json.dumps(result, indent=2, allow_nan=False)+"\n")


if __name__ == "__main__":
    run(Path(sys.argv[1]), Path(sys.argv[2]))
