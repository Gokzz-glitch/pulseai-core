"""Offline CPU benchmark. Requires pre-staged, checksum-pinned PhysioNet files."""
import hashlib
import json
import sys
from pathlib import Path
import numpy as np
from scipy.signal import resample_poly
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler
from sklearn.metrics import (average_precision_score, confusion_matrix,
                             roc_auc_score, precision_recall_curve)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from signal_processing import process_ecg, compute_signal_quality_index
from ventricular_screen import features, scores, explain
from fhir_generator import generate_fhir_diagnostic_report

SPLITS = {"train": "100 101 106 108 112 115 119 124 200 203 205 208",
          "validation": "210 213 215 219", "test": "221 223 228 230 233 234"}


def verify(root):
    ids = " ".join(SPLITS.values()).split()
    if len(set(ids)) != len(ids) or {"201", "202"} <= set(ids):
        raise ValueError("Subject overlap")
    for line in (ROOT / "research/records.sha256").read_text().splitlines():
        digest, name = line.split()
        if hashlib.sha256((root / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"Wrong input: {name}")


def read_signal(path):
    # Restricted WFDB 212 decoder for the pinned two-channel records only.
    header = path.with_suffix(".hea").read_text().splitlines()
    lead = header[1].split()
    if header[0].split()[1:4] != ["2", "360", "650000"] or lead[1] != "212":
        raise ValueError("Unsupported header")
    buf = np.fromfile(path.with_suffix(".dat"), dtype=np.uint8).reshape(650000, 3)
    raw = buf[:, 0].astype(np.int32) + (buf[:, 1].astype(np.int32) % 16)*256
    raw[raw >= 2048] -= 4096
    if raw[0] != int(lead[5]) or (raw.sum()-int(lead[6])) % 65536:
        raise ValueError("WFDB checksum failure")
    if lead[-1] == "MLII":
        return (raw - int(lead[4])) / float(lead[2])
    if lead[-1] != "noise1":
        raise ValueError("Unrecognized channel")
    return raw.astype(float)


def annotations(data):
    i = t = 0
    while i+2 <= len(data):
        word = int.from_bytes(data[i:i+2], "little")
        i += 2
        kind, dt = divmod(word, 1024)
        if not word:
            return
        if kind == 59:
            t += int.from_bytes(data[i+2:i+4]+data[i:i+2], "little", signed=True)
            i += 4
        elif kind == 63:
            i += dt + dt % 2
        elif kind < 59:
            t += dt
            yield t, kind
    raise ValueError("Incomplete annotation file")


def window_labels(path, length):
    labels = [set() for _ in range(length//720)]
    noise = path.parent.name == "noise"
    if not noise:
        for t, kind in annotations(path.with_suffix(".atr").read_bytes()):
            if 0 <= t//720 < len(labels) and kind in {*range(1,17), 30, 34, 35, 38, 41}:
                labels[t//720].add(kind)
    return labels


def prepare(path, with_indices=False):
    signal = read_signal(path)
    labels = window_labels(path, len(signal))
    noise = path.parent.name == "noise"
    x, y, rejected, indices = [], [], 0, []
    for j, kinds in enumerate(labels):
        if not noise and (not kinds or kinds - {1, 5}):
            continue
        raw = resample_poly(signal[j*720:(j+1)*720], 25, 18)
        clean = process_ecg(raw, filter_config={"mains_hz": 60})
        if compute_signal_quality_index(raw, clean) < .45:
            rejected += 1
            continue
        indices.append(j)
        x.append(clean)
        y.append(int(5 in kinds))
    result = np.asarray(x), np.asarray(y), rejected
    return (*result, indices) if with_indices else result


def metrics(y, p, threshold):
    tn, fp, fn, tp = map(int, confusion_matrix(y, p >= threshold, labels=[0, 1]).ravel())
    return dict(n=len(y), tn=tn, fp=fp, fn=fn, tp=tp,
                sensitivity=tp/(tp+fn) if tp+fn else None,
                specificity=tn/(tn+fp) if tn+fp else None,
                precision=tp/(tp+fp) if tp+fp else None,
                auc=float(roc_auc_score(y, p)) if len(set(y))==2 else None,
                average_precision=float(average_precision_score(y, p)) if y.any() else None)


def run(root, out):
    verify(root)
    out.mkdir(exist_ok=True, parents=True)
    result = {"split": SPLITS, "records": {}, "noise_only": {}}
    for part, ids in SPLITS.items():
        rows = [prepare(root/"data"/rid) for rid in ids.split()]
        x = np.concatenate([r[0] for r in rows if len(r[0])])
        y = np.concatenate([r[1] for r in rows if len(r[1])])
        if part == "train":
            f = features(x)
            scale = StandardScaler().fit(f)
            fit = LogisticRegression(class_weight="balanced", max_iter=2000).fit(scale.transform(f), y)
            model = dict(mean=scale.mean_.tolist(), scale=scale.scale_.tolist(),
                         bias=float(fit.intercept_[0]), weights=fit.coef_[0].tolist())
            result["train"] = dict(n=len(y), positive=int(y.sum()))
        else:
            p = scores(model, x)
            if part == "validation":
                pr, rc, thresholds = precision_recall_curve(y, p)
                model["threshold"] = float(thresholds[np.argmax((2*pr*rc/(pr+rc+1e-12))[:-1])])
                (out/"screen.json").write_text(json.dumps(model, indent=2)+"\n")
            result[part] = metrics(y, p, model["threshold"])
            if part == "test":
                saliency = explain(model, x[p.argmax()])
                result["example_attribution"] = saliency
                if saliency["score"] >= model["threshold"]:
                    report = generate_fhir_diagnostic_report("research-example", "Ventricular ectopy screen - review",
                                                             saliency["score"], saliency, "model_output")
                    json.dumps(report, allow_nan=False)
        for rid, (a, b, rejected) in zip(ids.split(), rows):
            detail = dict(n=len(b), positive=int(b.sum()), sqi_rejected=rejected,
                          excluded=902-len(b)-rejected)
            if part == "test" and len(b):
                detail.update(metrics(b, scores(model, a), model["threshold"]))
            result["records"][rid] = detail
        print(part, result[part], flush=True)
    for rid in ("bw", "em", "ma"):
        a, _, rejected = prepare(root/"noise"/rid)
        result["noise_only"][rid] = dict(rejected=rejected, admitted=len(a),
            flagged=int((scores(model, a) >= model["threshold"]).sum()) if len(a) else 0)
    (out/"benchmark.json").write_text(json.dumps(result, indent=2, allow_nan=False)+"\n")
    print(result["noise_only"])


if __name__ == "__main__":
    run(Path(sys.argv[1]), Path(sys.argv[2]))
