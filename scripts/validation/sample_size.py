#!/usr/bin/env python3
"""Sample-size arithmetic for the PULSEAI AF spot-check accuracy study (standard library only).

Method (docs/validation/sample-size.md): exact binomial (Clopper-Pearson) intervals.
  * Precision design: smallest n whose exact two-sided 95% interval, at the expected count
    x = floor(n*p + 0.5), has half-width (upper - lower)/2 at most d.
  * Lower-bound design (used for the pre-registered targets): smallest n such that, if the true
    proportion is p1, the exact one-sided 97.5% lower bound exceeds the target L0 with probability
    at least `power`. The lower bound exceeds L0 exactly when the number of successes X is at least
    k*, the smallest k with P(X >= k | n, L0) <= alpha. Power = P(X >= k* | n, p1).
  Because exact power is a saw-tooth in n, an n is accepted only if every n' in [n, n+guard]
    also meets the target.
All inputs are planning assumptions chosen by the study team. They are NOT predictions of device
performance and no published result is used as an input.

    python scripts/validation/sample_size.py                 # print every table
    python scripts/validation/sample_size.py --json          # machine-readable headline numbers
    python scripts/validation/sample_size.py --write-doc F   # refresh GENERATED blocks in F
    python scripts/validation/sample_size.py --check-doc F   # exit 1 if F differs from the script
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys

PLAN = {
    "alpha_one_sided": 0.025,   # exact one-sided 97.5% lower bound == two-sided 95% interval
    "power": 0.90,              # per co-primary endpoint; the two endpoints use different people
    "se_assumed": 0.90, "se_lower_target": 0.80,
    "sp_assumed": 0.95, "sp_lower_target": 0.90,
    "class_rate_af": 0.60, "class_rate_non_af": 0.85,   # planning assumptions, re-estimated by pilot
    "attrition": 0.05,          # reference unusable, withdrawn consent, protocol failure
    "guard": 50,
}


# ---- exact binomial machinery (regularised incomplete beta, Numerical Recipes continued fraction)
def _betacf(a: float, b: float, x: float) -> float:
    tiny = 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 1000):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 3e-16:
            break
    return h


def betainc(a: float, b: float, x: float) -> float:
    """Regularised incomplete beta I_x(a, b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    bt = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
                  + a * math.log(x) + b * math.log1p(-x))
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def binom_sf(k: int, n: int, p: float) -> float:
    """P(X >= k) for X ~ Binomial(n, p)."""
    if k <= 0:
        return 1.0
    if k > n:
        return 0.0
    return betainc(k, n - k + 1, p)


def binom_cdf(k: int, n: int, p: float) -> float:
    """P(X <= k)."""
    if k < 0:
        return 0.0
    if k >= n:
        return 1.0
    return 1.0 - betainc(k + 1, n - k, p)


def cp_lower(x: int, n: int, alpha: float) -> float:
    if x <= 0:
        return 0.0
    lo, hi = 0.0, 1.0
    for _ in range(100):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if binom_sf(x, n, mid) < alpha else (lo, mid)
    return (lo + hi) / 2


def cp_upper(x: int, n: int, alpha: float) -> float:
    if x >= n:
        return 1.0
    lo, hi = 0.0, 1.0
    for _ in range(100):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if binom_cdf(x, n, mid) > alpha else (lo, mid)
    return (lo + hi) / 2


def cp_interval(x: int, n: int, conf: float = 0.95) -> tuple[float, float]:
    """Clopper-Pearson two-sided interval."""
    if n <= 0 or not 0 <= x <= n:
        raise ValueError("need n > 0 and 0 <= x <= n")
    a = (1.0 - conf) / 2
    return cp_lower(x, n, a), cp_upper(x, n, a)


# ---- design calculations
def expected_count(n: int, p: float) -> int:
    return int(math.floor(n * p + 0.5))


def half_width(n: int, p: float, conf: float = 0.95) -> float:
    lo, hi = cp_interval(expected_count(n, p), n, conf)
    return (hi - lo) / 2


def _first_stable(ok, guard: int, nmax: int) -> int:
    """Smallest n such that ok(m) holds for every m in [n, n+guard]."""
    run = 0
    for n in range(1, nmax + guard + 1):
        run = run + 1 if ok(n) else 0
        if run == guard + 1:
            return n - guard
    raise ValueError("no n found up to nmax")


def min_n_precision(p: float, d: float, conf: float = 0.95, guard: int = 25, nmax: int = 5000) -> int:
    return _first_stable(lambda n: half_width(n, p, conf) <= d, guard, nmax)


def k_critical(n: int, lower_target: float, alpha: float) -> int:
    """Smallest k with P(X >= k | n, L0) <= alpha; n + 1 if none."""
    lo, hi = 0, n + 1
    while lo < hi:
        mid = (lo + hi) // 2
        if binom_sf(mid, n, lower_target) <= alpha:
            hi = mid
        else:
            lo = mid + 1
    return lo


def power_lower_bound(n: int, p_true: float, lower_target: float, alpha: float) -> float:
    return binom_sf(k_critical(n, lower_target, alpha), n, p_true)


def min_n_lower_bound(p_true: float, lower_target: float, power: float, alpha: float,
                      guard: int = 50, nmax: int = 6000) -> int:
    if not lower_target < p_true:
        raise ValueError("assumed true value must exceed the lower-bound target")
    return _first_stable(lambda n: power_lower_bound(n, p_true, lower_target, alpha) >= power,
                         guard, nmax)


def enrol(n_classified: int, class_rate: float, attrition: float) -> int:
    """Participants to enrol so that n_classified are expected to have a classified device result."""
    return math.ceil(round(n_classified / (class_rate * (1.0 - attrition)), 9))


def approached(n_af_enrolled: int, prevalence: float) -> int:
    """People to screen for eligibility to find n AF participants at an assumed prevalence."""
    return math.ceil(round(n_af_enrolled / prevalence, 9))


def headline(plan: dict | None = None) -> dict:
    p = dict(PLAN, **(plan or {}))
    a, pw, g = p["alpha_one_sided"], p["power"], p["guard"]
    n_se = min_n_lower_bound(p["se_assumed"], p["se_lower_target"], pw, a, g)
    n_sp = min_n_lower_bound(p["sp_assumed"], p["sp_lower_target"], pw, a, g)
    k_se, k_sp = k_critical(n_se, p["se_lower_target"], a), k_critical(n_sp, p["sp_lower_target"], a)
    n_af = enrol(n_se, p["class_rate_af"], p["attrition"])
    n_non = enrol(n_sp, p["class_rate_non_af"], p["attrition"])
    return {
        "plan": p, "n_se_classified": n_se, "n_sp_classified": n_sp, "k_se": k_se, "k_sp": k_sp,
        "power_se": power_lower_bound(n_se, p["se_assumed"], p["se_lower_target"], a),
        "power_sp": power_lower_bound(n_sp, p["sp_assumed"], p["sp_lower_target"], a),
        "power_se_prev": power_lower_bound(n_se - 1, p["se_assumed"], p["se_lower_target"], a),
        "power_sp_prev": power_lower_bound(n_sp - 1, p["sp_assumed"], p["sp_lower_target"], a),
        "tail_se": binom_sf(k_se, n_se, p["se_lower_target"]),
        "tail_sp": binom_sf(k_sp, n_sp, p["sp_lower_target"]),
        "n_af_enrol": n_af, "n_non_af_enrol": n_non, "n_total_enrol": n_af + n_non,
        "joint_power": pw * pw,
    }


# ---- markdown blocks (these exact strings are embedded in docs/validation/*.md and tested)
def f4(x: float) -> str:
    return f"{x:.4f}"


def block_headline() -> str:
    h = headline()
    p = h["plan"]
    rows = [
        "| Quantity | Sensitivity (AF reference) | Specificity (non-AF reference) |",
        "|---|---|---|",
        f"| Assumed true value p1 (planning assumption) | {p['se_assumed']:.2f} | {p['sp_assumed']:.2f} |",
        f"| Pre-registered lower-bound target L0 | {p['se_lower_target']:.2f} | {p['sp_lower_target']:.2f} |",
        f"| One-sided alpha (exact, = two-sided 95% interval) | {p['alpha_one_sided']} | {p['alpha_one_sided']} |",
        f"| Required power per endpoint | {p['power']:.2f} | {p['power']:.2f} |",
        f"| Participants with a classified result needed, n | {h['n_se_classified']} | {h['n_sp_classified']} |",
        f"| Critical successes k* (smallest k with P(X>=k \\| n, L0) <= alpha) | {h['k_se']} | {h['k_sp']} |",
        f"| P(X>=k* \\| n, L0), must be <= {p['alpha_one_sided']} | {f4(h['tail_se'])} | {f4(h['tail_sp'])} |",
        f"| Exact power P(X>=k* \\| n, p1) at n | {f4(h['power_se'])} | {f4(h['power_sp'])} |",
        f"| Exact power at n-1 (shows n is the smallest; stricter stability rule also applied) | {f4(h['power_se_prev'])} | {f4(h['power_sp_prev'])} |",
        f"| Assumed classified fraction (planning assumption) | {p['class_rate_af']:.2f} | {p['class_rate_non_af']:.2f} |",
        f"| Assumed loss (reference unusable, withdrawn) | {p['attrition']:.2f} | {p['attrition']:.2f} |",
        f"| Participants to enrol = ceil(n / (classified fraction x (1 - loss))) | {h['n_af_enrol']} | {h['n_non_af_enrol']} |",
        "",
        f"Total to enrol: {h['n_af_enrol']} + {h['n_non_af_enrol']} = **{h['n_total_enrol']}**. "
        f"Joint power for both co-primary endpoints = {p['power']:.2f} x {p['power']:.2f} = "
        f"{h['joint_power']:.2f} (different participants, so the two events are independent).",
    ]
    return "\n".join(rows)


def block_precision() -> str:
    rows = ["| Assumed value | Half-width 5 points | 7.5 points | 10 points |", "|---|---|---|---|"]
    for label, p in (("Sensitivity 0.90", 0.90), ("Sensitivity 0.95", 0.95),
                     ("Specificity 0.95", 0.95), ("Specificity 0.97", 0.97)):
        cells = [str(min_n_precision(p, d)) for d in (0.05, 0.075, 0.10)]
        rows.append(f"| {label} | " + " | ".join(cells) + " |")
    rows += ["", "Cells are the number of participants with a classified result in that reference group "
             "(AF for sensitivity, non-AF for specificity) at which the exact 95% interval, at the "
             "expected count, has half-width (upper - lower)/2 at most the column value."]
    return "\n".join(rows)


def block_sensitivity() -> str:
    p = PLAN
    a, pw, g = p["alpha_one_sided"], p["power"], p["guard"]
    rows = ["| Endpoint | Assumed true value | Target L0 | n classified | Enrol at planned classified fraction |",
            "|---|---|---|---|---|"]
    for p1 in (0.88, 0.90, 0.92, 0.95):
        n = min_n_lower_bound(p1, p["se_lower_target"], pw, a, g)
        rows.append(f"| Sensitivity | {p1:.2f} | {p['se_lower_target']:.2f} | {n} | "
                    f"{enrol(n, p['class_rate_af'], p['attrition'])} |")
    for p1 in (0.93, 0.95, 0.97):
        n = min_n_lower_bound(p1, p["sp_lower_target"], pw, a, g)
        rows.append(f"| Specificity | {p1:.2f} | {p['sp_lower_target']:.2f} | {n} | "
                    f"{enrol(n, p['class_rate_non_af'], p['attrition'])} |")
    rows += ["", "Effect of the classified fraction on the AF enrolment (sensitivity n fixed at the base case):", "",
             "| Classified fraction among AF | 0.50 | 0.60 | 0.70 | 0.80 |", "|---|---|---|---|---|"]
    n_se = min_n_lower_bound(p["se_assumed"], p["se_lower_target"], pw, a, g)
    rows.append("| AF participants to enrol | " + " | ".join(
        str(enrol(n_se, c, p["attrition"])) for c in (0.50, 0.60, 0.70, 0.80)) + " |")
    return "\n".join(rows)


def block_recruitment() -> str:
    h = headline()
    rows = ["| Assumed AF prevalence among eligible people approached (assumption) | People to approach to fill the AF quota |",
            "|---|---|"]
    for prev in (0.05, 0.10, 0.20):
        rows.append(f"| {prev:.2f} | {approached(h['n_af_enrol'], prev)} |")
    rows += ["", f"If both quotas are filled the AF share of the enrolled sample is {h['n_af_enrol']} / "
             f"{h['n_total_enrol']} = {h['n_af_enrol'] / h['n_total_enrol']:.3f}. This is set by the design "
             "(AF participants recruited against a quota, for example from an arrhythmia clinic or ECG "
             "laboratory; non-AF participants enrolled until their quota is filled), not by population prevalence."]
    return "\n".join(rows)


BLOCKS = {"headline": block_headline, "precision": block_precision,
          "sensitivity": block_sensitivity, "recruitment": block_recruitment}
_MARK = r"<!-- BEGIN GENERATED sample-size:{n} -->\n(.*?)\n<!-- END GENERATED sample-size:{n} -->"


def extract_block(text: str, name: str) -> str | None:
    m = re.search(_MARK.format(n=name), text, re.S)
    return m.group(1) if m else None


def render_doc(text: str) -> str:
    for name, fn in BLOCKS.items():
        pat = re.compile(_MARK.format(n=name), re.S)
        new = f"<!-- BEGIN GENERATED sample-size:{name} -->\n{fn()}\n<!-- END GENERATED sample-size:{name} -->"
        text = pat.sub(lambda _m, new=new: new, text)
    return text


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--write-doc")
    ap.add_argument("--check-doc")
    args = ap.parse_args(argv)
    if args.write_doc:
        path = args.write_doc
        text = open(path, encoding="utf-8").read()
        open(path, "w", encoding="utf-8").write(render_doc(text))
        return 0
    if args.check_doc:
        text = open(args.check_doc, encoding="utf-8").read()
        bad = [n for n, fn in BLOCKS.items() if extract_block(text, n) not in (None, fn())]
        for n in bad:
            print(f"block sample-size:{n} differs from the script output", file=sys.stderr)
        return 1 if bad else 0
    if args.json:
        print(json.dumps(headline(), indent=2, sort_keys=True))
        return 0
    for name, fn in BLOCKS.items():
        print(f"## {name}\n{fn()}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
