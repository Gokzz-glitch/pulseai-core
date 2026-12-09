"""Build the demo replay pack: 8 public CinC 2017 strips the dashboard can replay offline.

    # data (99 MB, ODC-By 1.0): https://physionet.org/content/challenge-2017/1.0.0/
    python scripts/build_replay_pack.py --data PATH/training2017

Selection is a fixed rule, not a choice of cases that look good: from the
held-out half used by scripts/rhythm_fit_eval.py (first byte of sha256(record
name) is odd), keep only 30 s recordings (9000 samples at 300 Hz), sort by
sha256(name), and take the first 2 normal (N), 3 AF (A), 2 other rhythm (O) and
1 noisy (~) record. Whatever the AF screen says about them is stored as the
expected result, including the cases where it does not agree with the label.

The pack keeps the original 300 Hz integer samples (base64 little-endian int16,
1000 units per mV as distributed) and the dataset's own label. It carries the
attribution that the ODC-By 1.0 licence asks for.
"""
from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import json
import sys
from pathlib import Path

import numpy as np
from scipy import io as sio

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
import replay  # noqa: E402
import rhythm  # noqa: E402

PACK = ROOT / "backend" / "replay_data" / "cinc2017-replay-pack.json"
WANT = {"N": 2, "A": 3, "O": 2, "~": 1}
LABELS = {"N": "normal rhythm", "A": "atrial fibrillation", "O": "other rhythm", "~": "too noisy to classify"}


def sha(name: str) -> str:
    return hashlib.sha256(name.encode()).hexdigest()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", required=True, help="folder with REFERENCE.csv and the .mat files")
    data = Path(ap.parse_args().data)
    with open(data / "REFERENCE.csv", newline="") as fh:
        ref = {row[0]: row[1] for row in csv.reader(fh)}
    held_out = sorted((n for n in ref if int(sha(n)[:2], 16) % 2 == 1), key=sha)
    want = dict(WANT)
    records = []
    for name in held_out:
        label = ref[name]
        if want.get(label, 0) == 0:
            continue
        raw = sio.loadmat(str(data / f"{name}.mat"))["val"][0]
        if len(raw) != 9000:
            continue
        want[label] -= 1
        ints = np.asarray(raw, dtype="<i2")
        assert np.array_equal(ints.astype(np.int64), raw.astype(np.int64)), "sample out of int16 range"
        rec = {
            "name": name,
            "label": label,
            "label_text": LABELS[label],
            "fs": 300,
            "seconds": len(raw) / 300,
            "samples_b64_int16le": base64.b64encode(ints.tobytes()).decode(),
        }
        res = rhythm.analyze_strip(replay.to_backend_rate(replay.decode(rec)), replay.FS_OUT)
        rec["expected"] = {"category": res["category"], "reason": res.get("reason")}
        records.append(rec)
        if not any(want.values()):
            break
    pack = {
        "pack": "cinc2017-replay-pack",
        "version": 1,
        "algorithm_at_build": rhythm.ALGORITHM_VERSION,
        "selection": ("held-out half of scripts/rhythm_fit_eval.py, 30 s recordings only, sorted by "
                      "sha256(name), first 2 N, 3 A, 2 O, 1 ~ (scripts/build_replay_pack.py)"),
        "source": "PhysioNet/Computing in Cardiology Challenge 2017, training set v1.0.0",
        "source_url": "https://physionet.org/content/challenge-2017/1.0.0/",
        "licence": "Open Data Commons Attribution License v1.0 (ODC-By 1.0)",
        "attribution": [
            "Clifford GD, Liu C, Moody B, Lehman LH, Silva I, Li Q, Johnson AE, Mark RG. AF classification "
            "from a short single lead ECG recording: the PhysioNet/Computing in Cardiology Challenge 2017. "
            "Computing in Cardiology 2017;44.",
            "Goldberger AL, Amaral LAN, Glass L, et al. PhysioBank, PhysioToolkit, and PhysioNet. "
            "Circulation 2000;101(23):e215-e220.",
        ],
        "caveat": ("Hand-held AliveCor recordings labelled by dataset annotators, not by a 12-lead read. "
                   "Eight strips show how the screen behaves; they are not a measure of accuracy "
                   "(see test_results/rhythm_eval_cinc2017.json for the 4,229-record evaluation)."),
        "records": records,
    }
    PACK.parent.mkdir(parents=True, exist_ok=True)
    PACK.write_text(json.dumps(pack, indent=1) + "\n")
    for r in records:
        print(r["name"], r["label"], "->", r["expected"]["category"], r["expected"]["reason"])
    print("wrote", PACK.relative_to(ROOT))


if __name__ == "__main__":
    main()
