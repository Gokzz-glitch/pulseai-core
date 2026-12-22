#!/usr/bin/env python3
"""Compare a regenerated evaluation report with the committed one, field by field.

Pure standard library (no numpy), so it runs anywhere and is unit-tested without data.

    python scripts/reproduce/compare_reports.py COMMITTED.json REGENERATED.json
        [--tol 1e-6] [--ignore generated_utc --ignore ...] [--max-diffs 40]

Rules
- Both files are walked recursively. Every key, list position and leaf is compared.
- Numbers differ when |a - b| > tol (default 1e-6). Booleans, strings and None must be equal.
  Integers (counts) therefore have to match exactly whenever tol < 1.
- A key present in only one file, a different list length or a different type is a difference.
- Keys named by --ignore are skipped at any depth. Default: generated_utc (a wall-clock stamp).
- Nothing is rounded, "fixed" or tolerated beyond --tol.

Exit code: 0 = reproduced, 1 = REPRODUCTION FAILURE (differences listed), 2 = unreadable input.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

DEFAULT_TOL = 1e-6
DEFAULT_IGNORE = ("generated_utc",)

# Headline numbers quoted in the README, as (label, path into the report).
HEADLINES = {
    "qrs": [
        ("QRS sensitivity, all 44 records", ("all", "se")),
        ("QRS positive predictivity, all 44 records", ("all", "ppv")),
        ("QRS sensitivity, DS2", ("ds2", "se")),
        ("QRS positive predictivity, DS2", ("ds2", "ppv")),
    ],
    "cinc": [
        ("AF sensitivity when classified", ("metrics", "af_sensitivity_when_classified", "value")),
        ("AF sensitivity 95% CI (Wilson)", ("metrics", "af_sensitivity_when_classified", "ci95_wilson")),
        ("AF specificity vs normal when classified", ("metrics", "af_specificity_vs_normal_when_classified", "value")),
        ("AF specificity 95% CI (Wilson)", ("metrics", "af_specificity_vs_normal_when_classified", "ci95_wilson")),
    ],
}


def _is_number(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def compare(a, b, tol: float = DEFAULT_TOL, ignore=DEFAULT_IGNORE, path: str = "") -> list:
    """Return a list of difference records (dicts); an empty list means identical within tol."""
    here = path or "<root>"
    out: list = []
    if isinstance(a, dict) and isinstance(b, dict):
        for key in sorted(set(a) | set(b)):
            if key in ignore:
                continue
            sub = f"{path}/{key}"
            if key not in a:
                out.append({"path": sub, "kind": "only_in_regenerated", "committed": None, "regenerated": _short(b[key])})
            elif key not in b:
                out.append({"path": sub, "kind": "only_in_committed", "committed": _short(a[key]), "regenerated": None})
            else:
                out.extend(compare(a[key], b[key], tol, ignore, sub))
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            out.append({"path": here, "kind": "list_length", "committed": len(a), "regenerated": len(b)})
        for i, (x, y) in enumerate(zip(a, b)):
            out.extend(compare(x, y, tol, ignore, f"{path}[{i}]"))
    elif _is_number(a) and _is_number(b):
        if math.isnan(a) and math.isnan(b):
            return out
        diff = abs(a - b)
        if math.isnan(diff) or diff > tol:
            out.append({"path": here, "kind": "number", "committed": a, "regenerated": b, "abs_diff": diff})
    elif type(a) is not type(b):
        out.append({"path": here, "kind": "type", "committed": _short(a), "regenerated": _short(b)})
    elif a != b:
        out.append({"path": here, "kind": "value", "committed": _short(a), "regenerated": _short(b)})
    return out


def _short(x, limit: int = 80):
    text = json.dumps(x, sort_keys=True) if isinstance(x, (dict, list)) else repr(x)
    return text if len(text) <= limit else text[: limit - 3] + "..."


def count_leaves(x) -> int:
    if isinstance(x, dict):
        return sum(count_leaves(v) for v in x.values())
    if isinstance(x, list):
        return sum(count_leaves(v) for v in x)
    return 1


def lookup(report: dict, path):
    cur = report
    for key in path:
        cur = cur[key]
    return cur


def detect_kind(report: dict) -> str | None:
    if "per_record" in report and "ds1" in report:
        return "qrs"
    if "confusion" in report and "metrics" in report:
        return "cinc"
    return None


def headline_rows(committed: dict, regenerated: dict) -> list:
    """(label, committed value, regenerated value) for the figures the README quotes."""
    kind = detect_kind(committed)
    rows = []
    for label, path in HEADLINES.get(kind, []):
        try:
            rows.append((label, lookup(committed, path), lookup(regenerated, path)))
        except (KeyError, TypeError):
            rows.append((label, "<missing>", "<missing>"))
    return rows


def load(path: str):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("committed")
    ap.add_argument("regenerated")
    ap.add_argument("--tol", type=float, default=DEFAULT_TOL)
    ap.add_argument("--ignore", action="append", default=None, help="key to skip at any depth (repeatable)")
    ap.add_argument("--max-diffs", type=int, default=40, help="differences to print (all are counted)")
    args = ap.parse_args(argv)
    ignore = tuple(args.ignore) if args.ignore else DEFAULT_IGNORE
    try:
        a, b = load(args.committed), load(args.regenerated)
    except (OSError, ValueError) as exc:
        print(f"cannot read input: {exc}", file=sys.stderr)
        return 2

    diffs = compare(a, b, args.tol, ignore)
    name = Path(args.committed).name
    compared = count_leaves(a)
    print(f"{name}: {compared} committed leaf values compared, tol {args.tol:g}, ignored keys {list(ignore)}")
    for label, old, new in headline_rows(a, b) if isinstance(a, dict) and isinstance(b, dict) else []:
        print(f"  {label}: committed {old}  regenerated {new}")
    if not diffs:
        print("REPRODUCED: no difference beyond tolerance")
        return 0
    print(f"REPRODUCTION FAILURE: {len(diffs)} difference(s)")
    for d in diffs[: args.max_diffs]:
        extra = f"  |diff| {d['abs_diff']:.3g}" if "abs_diff" in d else ""
        print(f"  {d['kind']:<20} {d['path']}: committed {d['committed']!r}  regenerated {d['regenerated']!r}{extra}")
    if len(diffs) > args.max_diffs:
        print(f"  ... {len(diffs) - args.max_diffs} more not shown")
    return 1


if __name__ == "__main__":
    sys.exit(main())
