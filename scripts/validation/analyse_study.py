#!/usr/bin/env python3
"""Pre-specified analysis of the PULSEAI AF spot-check accuracy study (docs/validation/analysis-plan.md).

Reads one CSV row per participant (analysed strip = the first attempt), computes sensitivity and
specificity with exact Clopper-Pearson intervals, unclassified-result rates, subgroup tables and
a Bland-Altman style heart-rate comparison, and writes JSON plus Markdown. Standard library only.

    python scripts/validation/analyse_study.py study.csv --prereg prereg.json --out report.json --md report.md
    python scripts/validation/analyse_study.py --print-prereg-stub > prereg.json   # freeze BEFORE data collection
    python scripts/validation/analyse_study.py --make-synthetic synth.csv --n 300 --seed 1
    python scripts/validation/analyse_study.py synth.csv --out r.json             # ids start with SYN-

Synthetic files exist only to test this program. Their numbers are arbitrary and are not performance.
Exit status: 0 done, 2 bad input or a frozen-parameter mismatch.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import random
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sample_size import PLAN, cp_interval, headline  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
REQUIRED = ["id", "age", "sex", "reference_label", "device_category", "device_score",
            "recording_quality", "site"]
OPTIONAL = ["skin_tone", "motion", "device_hr_bpm", "reference_hr_bpm"]
REF_LABELS = {"AF", "SINUS", "OTHER_RHYTHM", "PACED_RHYTHM", "UNREADABLE", "RHYTHM_CHANGED"}
EXCLUDED_REF = ("PACED_RHYTHM", "UNREADABLE", "RHYTHM_CHANGED")  # counted in the flow, not in accuracy
DEVICE = ["POSSIBLE_AF", "REGULAR_NO_AF", "INCONCLUSIVE_HR_LOW", "INCONCLUSIVE_HR_HIGH",
          "INCONCLUSIVE", "POOR_RECORDING", "not_analysed", "timing_failed"]
CLASSIFIED = ("POSSIBLE_AF", "REGULAR_NO_AF")
ENUMS = {"sex": {"F", "M", "O"}, "recording_quality": {"adequate", "marginal", "inadequate", "not_graded"},
         "skin_tone": {"I", "II", "III", "IV", "V", "VI", "not_recorded"},
         "motion": {"none", "mild", "moderate", "not_recorded"}}


class InputError(ValueError):
    pass


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prereg_stub() -> dict:
    manifest = ROOT / "release" / "manifest.json"
    manifest_hash = None
    if manifest.exists():
        manifest_hash = json.loads(manifest.read_text())["content"]["files"]["backend/rhythm_params.json"]["sha256"]
    return {"rhythm_params_sha256": sha256_file(ROOT / "backend" / "rhythm_params.json"),
            "release_manifest_content_sha256": json.loads(manifest.read_text())["content_sha256"] if manifest.exists() else None,
            "rhythm_params_sha256_in_release_manifest": manifest_hash,
            "rhythm_py_sha256": sha256_file(ROOT / "backend" / "rhythm.py"),
            "git_commit": "FILL: commit id of the frozen release",
            "targets": {"se_lower": PLAN["se_lower_target"], "sp_lower": PLAN["sp_lower_target"],
                        "alpha_one_sided": PLAN["alpha_one_sided"]},
            "planned_classified": {"af": headline()["n_se_classified"], "non_af": headline()["n_sp_classified"]},
            "registered_on": "FILL: date, before the first participant is enrolled"}


def read_rows(path: str) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        missing = [c for c in REQUIRED if c not in (reader.fieldnames or [])]
        if missing:
            raise InputError(f"missing columns: {missing}")
        rows = list(reader)
    seen = set()
    for i, r in enumerate(rows, start=2):
        for col in REQUIRED:
            if col not in ("device_score",) and (r[col] or "").strip() == "":
                raise InputError(f"line {i}: empty {col}")
        if r["id"] in seen:
            raise InputError(f"line {i}: duplicate id {r['id']}")
        seen.add(r["id"])
        if r["reference_label"] not in REF_LABELS:
            raise InputError(f"line {i}: reference_label {r['reference_label']!r} not in {sorted(REF_LABELS)}")
        if r["device_category"] not in DEVICE:
            raise InputError(f"line {i}: device_category {r['device_category']!r} not in {DEVICE}")
        for col, allowed in ENUMS.items():
            if col in r and r[col] not in (None, "") and r[col] not in allowed:
                raise InputError(f"line {i}: {col} {r[col]!r} not in {sorted(allowed)}")
        for col in ("age", "device_score", "device_hr_bpm", "reference_hr_bpm"):
            v = r.get(col)
            if v not in (None, ""):
                try:
                    r[col] = float(v)
                except ValueError:
                    raise InputError(f"line {i}: {col} {v!r} is not a number") from None
                if not math.isfinite(r[col]):
                    raise InputError(f"line {i}: {col} is not finite")
            else:
                r[col] = None
        if r["age"] is None or not 18 <= r["age"] <= 110:
            raise InputError(f"line {i}: age must be 18-110 (the eligibility gate refuses others)")
    return rows


def age_band(age: float) -> str:
    return "18-39" if age < 40 else "40-59" if age < 60 else "60-74" if age < 75 else "75+"


def ci(x: int, n: int):
    if n == 0:
        return None
    lo, hi = cp_interval(x, n)
    return [round(lo, 4), round(hi, 4)]


def prop(x: int, n: int) -> dict:
    return {"x": x, "n": n, "estimate": round(x / n, 4) if n else None, "ci95_exact": ci(x, n)}


def accuracy(rows: list[dict]) -> dict:
    af = [r for r in rows if r["reference_label"] == "AF"]
    non = [r for r in rows if r["reference_label"] in ("SINUS", "OTHER_RHYTHM")]
    tp = sum(r["device_category"] == "POSSIBLE_AF" for r in af)
    fn = sum(r["device_category"] == "REGULAR_NO_AF" for r in af)
    fp = sum(r["device_category"] == "POSSIBLE_AF" for r in non)
    tn = sum(r["device_category"] == "REGULAR_NO_AF" for r in non)
    return {
        "n_af": len(af), "n_non_af": len(non), "tp": tp, "fn": fn, "fp": fp, "tn": tn,
        "af_unclassified": len(af) - tp - fn, "non_af_unclassified": len(non) - fp - tn,
        "sensitivity_classified": prop(tp, tp + fn),
        "specificity_classified": prop(tn, tn + fp),
        "sensitivity_all_attempts": prop(tp, len(af)),
        "specificity_all_attempts_unclassified_as_failure": prop(tn, len(non)),
        "specificity_all_attempts_unclassified_as_not_flagged": prop(len(non) - fp, len(non)),
        "unclassified_rate_af": prop(len(af) - tp - fn, len(af)),
        "unclassified_rate_non_af": prop(len(non) - fp - tn, len(non)),
    }


def by_device_outcome(rows: list[dict]) -> dict:
    out = {}
    for label in ("AF", "SINUS", "OTHER_RHYTHM", "PACED_RHYTHM", "UNREADABLE", "RHYTHM_CHANGED"):
        sub = [r for r in rows if r["reference_label"] == label]
        out[label] = {c: sum(r["device_category"] == c for r in sub) for c in DEVICE}
        out[label]["total"] = len(sub)
    return out


def subgroup_tables(rows: list[dict]) -> dict:
    keys = {
        "age_band": lambda r: age_band(r["age"]), "sex": lambda r: r["sex"],
        "skin_tone_group": lambda r: ("I-III" if r.get("skin_tone") in ("I", "II", "III") else
                                      "IV-VI" if r.get("skin_tone") in ("IV", "V", "VI") else "not_recorded"),
        "motion": lambda r: r.get("motion") or "not_recorded", "site": lambda r: r["site"],
        "reader_quality": lambda r: r["recording_quality"],
        "non_af_type": lambda r: r["reference_label"] if r["reference_label"] in ("SINUS", "OTHER_RHYTHM") else None,
    }
    out = {}
    for name, fn in keys.items():
        groups = {}
        for r in rows:
            if r["reference_label"] in EXCLUDED_REF:
                continue
            g = fn(r)
            if g is not None:
                groups.setdefault(g, []).append(r)
        out[name] = {g: accuracy(sub) for g, sub in sorted(groups.items())}
    return out


def heart_rate(rows: list[dict]) -> dict:
    pairs = [(r["device_hr_bpm"], r["reference_hr_bpm"]) for r in rows
             if r["device_hr_bpm"] is not None and r["reference_hr_bpm"] is not None
             and r["reference_label"] != "UNREADABLE"]
    if len(pairs) < 2:
        return {"pairs": len(pairs), "note": "fewer than two pairs; no limits of agreement"}
    d = [a - b for a, b in pairs]
    bias, sd = statistics.mean(d), statistics.stdev(d)
    return {"pairs": len(d), "bias_bpm": round(bias, 2), "sd_bpm": round(sd, 2),
            "limits_of_agreement_bpm": [round(bias - 1.96 * sd, 2), round(bias + 1.96 * sd, 2)],
            "mae_bpm": round(statistics.mean(abs(x) for x in d), 2),
            "definition": "device minus 12-lead heart rate per participant; sample SD; normal approximation"}


def analyse(rows: list[dict], targets: dict | None = None) -> dict:
    t = targets or {"se_lower": PLAN["se_lower_target"], "sp_lower": PLAN["sp_lower_target"]}
    plan = headline()
    primary_pop = [r for r in rows if r["reference_label"] not in EXCLUDED_REF]
    acc = accuracy(primary_pop)
    se_lo = (acc["sensitivity_classified"]["ci95_exact"] or [None])[0]
    sp_lo = (acc["specificity_classified"]["ci95_exact"] or [None])[0]
    classified_all = sum(r["device_category"] in CLASSIFIED for r in primary_pop)
    return {
        "synthetic_input": all(r["id"].startswith("SYN-") for r in rows),
        "flow": {"enrolled_rows": len(rows),
                 "reference_unreadable": sum(r["reference_label"] == "UNREADABLE" for r in rows),
                 "paced_rhythm_found_on_12_lead": sum(r["reference_label"] == "PACED_RHYTHM" for r in rows),
                 "rhythm_changed_between_12_leads": sum(r["reference_label"] == "RHYTHM_CHANGED" for r in rows),
                 "in_primary_population": len(primary_pop)},
        "cross_tab_reference_by_device_outcome": by_device_outcome(rows),
        "primary": acc,
        "classification_rate_all_participants": prop(classified_all, len(primary_pop)),
        "targets_pre_registered": t,
        "lower_bound_at_or_above_target": {
            "sensitivity_classified": None if se_lo is None else se_lo >= t["se_lower"],
            "specificity_classified": None if sp_lo is None else sp_lo >= t["sp_lower"]},
        "sample_adequacy": {"classified_af_observed": acc["tp"] + acc["fn"], "classified_af_planned": plan["n_se_classified"],
                            "classified_non_af_observed": acc["tn"] + acc["fp"], "classified_non_af_planned": plan["n_sp_classified"]},
        "subgroups_descriptive_only": subgroup_tables(rows),
        "heart_rate_agreement": heart_rate(rows),
        "paced_rhythm_participants_device_outcomes": by_device_outcome(
            [r for r in rows if r["reference_label"] == "PACED_RHYTHM"])["PACED_RHYTHM"],
    }


def fmt(p: dict | None) -> str:
    if not p or p["n"] == 0:
        return "n/a (0)"
    lo, hi = p["ci95_exact"]
    return f"{p['x']}/{p['n']} = {p['estimate']:.3f} (95% exact CI {lo:.3f} to {hi:.3f})"


def to_markdown(rep: dict) -> str:
    a, out = rep["primary"], []
    if rep["synthetic_input"]:
        out.append("**SYNTHETIC INPUT: arbitrary generated numbers used to test the program. Not a result.**\n")
    f = rep["flow"]
    out += ["# Study report (generated by scripts/validation/analyse_study.py)", "",
            f"Rows {f['enrolled_rows']}; reference unreadable {f['reference_unreadable']}; paced rhythm on 12-lead "
            f"{f['paced_rhythm_found_on_12_lead']}; rhythm changed {f['rhythm_changed_between_12_leads']}; primary population {f['in_primary_population']}.", "",
            "## Primary (classified results only)", "",
            f"- Sensitivity when classified: {fmt(a['sensitivity_classified'])}",
            f"- Specificity when classified: {fmt(a['specificity_classified'])}",
            f"- Lower bound at or above pre-registered target: {rep['lower_bound_at_or_above_target']} "
            f"(targets {rep['targets_pre_registered']})", "",
            "## Same endpoints over all attempts (never omitted)", "",
            f"- Sensitivity, all AF participants: {fmt(a['sensitivity_all_attempts'])}",
            f"- Specificity, unclassified counted as failure: {fmt(a['specificity_all_attempts_unclassified_as_failure'])}",
            f"- Specificity, unclassified counted as not flagged: {fmt(a['specificity_all_attempts_unclassified_as_not_flagged'])}",
            f"- Unclassified among AF: {fmt(a['unclassified_rate_af'])}",
            f"- Unclassified among non-AF: {fmt(a['unclassified_rate_non_af'])}",
            f"- Classified among all participants: {fmt(rep['classification_rate_all_participants'])}", "",
            "## Reference by device outcome", "", "| Reference | " + " | ".join(DEVICE) + " | total |",
            "|---|" + "---|" * (len(DEVICE) + 1)]
    for lab, row in rep["cross_tab_reference_by_device_outcome"].items():
        out.append(f"| {lab} | " + " | ".join(str(row[c]) for c in DEVICE) + f" | {row['total']} |")
    out += ["", "## Subgroups (descriptive; no hypothesis tests; small cells are shown, not hidden)", ""]
    for name, groups in rep["subgroups_descriptive_only"].items():
        out += [f"### {name}", "", "| Group | AF n | non-AF n | Se (classified) | Sp (classified) | Unclassified AF | Unclassified non-AF |",
                "|---|---|---|---|---|---|---|"]
        for g, s in groups.items():
            out.append(f"| {g} | {s['n_af']} | {s['n_non_af']} | {fmt(s['sensitivity_classified'])} | "
                       f"{fmt(s['specificity_classified'])} | {fmt(s['unclassified_rate_af'])} | "
                       f"{fmt(s['unclassified_rate_non_af'])} |")
        out.append("")
    out += ["## Heart rate (device minus 12-lead)", "", "```", json.dumps(rep["heart_rate_agreement"], indent=1), "```"]
    return "\n".join(out) + "\n"


def make_synthetic(n: int, seed: int) -> list[dict]:
    """Arbitrary generated rows to exercise the program. The probabilities below are NOT performance."""
    rng = random.Random(seed)
    rows = []
    for i in range(n):
        ref = rng.choices(["AF", "SINUS", "OTHER_RHYTHM", "PACED_RHYTHM", "UNREADABLE", "RHYTHM_CHANGED"], [38, 50, 8, 1, 3, 2])[0]
        weights = {"AF": [55, 10, 8, 8, 8, 8, 2, 1], "PACED_RHYTHM": [10, 30, 10, 10, 20, 20, 0, 0]}.get(
            ref, [4, 70, 8, 4, 4, 8, 1, 1])
        cat = rng.choices(DEVICE, weights)[0]
        hr = round(rng.uniform(45, 130), 1)
        rows.append({
            "id": f"SYN-{i + 1:04d}", "age": rng.randint(18, 92), "sex": rng.choice("FMO" if rng.random() < .01 else "FM"),
            "reference_label": ref, "device_category": cat,
            "device_score": "" if cat in ("not_analysed", "timing_failed") else round(rng.random(), 3),
            "recording_quality": rng.choice(["adequate", "adequate", "marginal", "inadequate"]),
            "site": rng.choice(["SITE-A", "SITE-A", "SITE-B"]), "skin_tone": rng.choice(["III", "IV", "V", "VI", "not_recorded"]),
            "motion": rng.choice(["none", "none", "mild", "moderate"]),
            "device_hr_bpm": "" if cat in ("not_analysed", "timing_failed") else round(hr + rng.gauss(0, 3), 1),
            "reference_hr_bpm": hr})
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv", nargs="?")
    ap.add_argument("--prereg")
    ap.add_argument("--out")
    ap.add_argument("--md")
    ap.add_argument("--print-prereg-stub", action="store_true")
    ap.add_argument("--make-synthetic")
    ap.add_argument("--n", type=int, default=300)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args(argv)
    if a.print_prereg_stub:
        print(json.dumps(prereg_stub(), indent=2))
        return 0
    if a.make_synthetic:
        rows = make_synthetic(a.n, a.seed)
        with open(a.make_synthetic, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=REQUIRED + OPTIONAL)
            w.writeheader()
            w.writerows(rows)
        return 0
    if not a.csv:
        ap.error("a CSV file is required")
    try:
        rows = read_rows(a.csv)
        targets, frozen = None, None
        if a.prereg:
            pre = json.loads(Path(a.prereg).read_text())
            now = sha256_file(ROOT / "backend" / "rhythm_params.json")
            if pre.get("rhythm_params_sha256") != now:
                raise InputError(f"rhythm_params.json sha256 {now} differs from the pre-registered "
                                 f"{pre.get('rhythm_params_sha256')}: the algorithm is not the frozen one")
            targets = {"se_lower": pre["targets"]["se_lower"], "sp_lower": pre["targets"]["sp_lower"]}
            frozen = now
        elif not all(r["id"].startswith("SYN-") for r in rows):
            raise InputError("real data requires --prereg (frozen parameters and targets)")
        rep = analyse(rows, targets)
        rep["rhythm_params_sha256_checked"] = frozen
    except (InputError, OSError, KeyError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if a.out:
        Path(a.out).write_text(json.dumps(rep, indent=2, sort_keys=True))
    md = to_markdown(rep)
    if a.md:
        Path(a.md).write_text(md)
    else:
        print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
