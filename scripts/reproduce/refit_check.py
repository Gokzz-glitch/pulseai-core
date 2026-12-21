#!/usr/bin/env python3
"""Optional check: does refitting on the development half regenerate backend/rhythm_params.json?

    python -I scripts/reproduce/refit_check.py --work DIR --data training2017_dir

Runs the repository's own do_fit() from a SNAPSHOT of the repo (--work), with its output redirected to
backend/rhythm_params.refit.json inside that snapshot, then compares every value with the committed
parameters (provenance.fitted_utc excluded). It never scores the held-out half and never writes to the
real checkout, so it does not add another look at the held-out data.

The fit is given a folder that contains ONLY the development-half recordings (plus REFERENCE.csv), so a
match also shows the committed parameters depend on nothing from the held-out half: if do_fit() tried to
read a held-out recording it would fail with FileNotFoundError.
"""
from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _load_compare():
    spec = importlib.util.spec_from_file_location("compare_reports", HERE / "compare_reports.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--work", required=True, help="snapshot of the repository (never the real checkout)")
    ap.add_argument("--data", required=True, help="folder with REFERENCE.csv and the .mat files")
    ap.add_argument("--tol", type=float, default=1e-6)
    args = ap.parse_args()
    work, data = Path(args.work).resolve(), Path(args.data)
    sys.path[:0] = [str(work / "scripts"), str(work / "backend")]
    import rhythm_fit_eval as fit  # the snapshot's copy

    committed_path = work / "backend" / "rhythm_params.json"
    fit.PARAMS_OUT = work / "backend" / "rhythm_params.refit.json"
    with open(data / "REFERENCE.csv", newline="") as fh:
        labels = {r[0]: r[1] for r in csv.reader(fh)}
    with tempfile.TemporaryDirectory() as tmp:
        dev_dir = Path(tmp)
        shutil.copy(data / "REFERENCE.csv", dev_dir / "REFERENCE.csv")
        for name in labels:
            if fit.half(name) == "dev":
                src, dst = data / f"{name}.mat", dev_dir / f"{name}.mat"
                try:
                    os.symlink(src, dst)
                except OSError:  # e.g. Windows without symlink rights
                    shutil.copy(src, dst)
        fit.do_fit(dev_dir, labels)

    cr = _load_compare()
    committed = json.loads(committed_path.read_text())
    refit = json.loads(fit.PARAMS_OUT.read_text())
    diffs = cr.compare(committed, refit, args.tol, ignore=("fitted_utc",))
    print(f"rhythm_params.json: {cr.count_leaves(committed)} committed leaf values compared, tol {args.tol:g}")
    if not diffs:
        print("REPRODUCED: refit on the development half regenerates the committed parameters")
        return 0
    print(f"REPRODUCTION FAILURE: {len(diffs)} difference(s)")
    for d in diffs[:40]:
        print(f"  {d['kind']:<20} {d['path']}: committed {d['committed']!r}  regenerated {d['regenerated']!r}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
