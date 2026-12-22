"""The study documents must agree with the programs that produced their numbers (A19).

No clinical data are involved: these tests check arithmetic, document/code agreement and wording.
"""
import ast
import hashlib
import importlib.util
import json
import math
import re
import statistics
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
VAL = ROOT / "docs" / "validation"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / "validation" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


ss = _load("sample_size")
an = _load("analyse_study")


def text(name):
    return (VAL / name).read_text(encoding="utf-8")


def test_generated_blocks_match_script():
    for doc, required in (("protocol.md", {"headline", "recruitment"}),
                          ("sample-size.md", set(ss.BLOCKS))):
        body = text(doc)
        for name in required:
            found = ss.extract_block(body, name)
            assert found is not None, f"{doc} lacks block {name}"
            assert found == ss.BLOCKS[name](), f"{doc} block {name} differs from scripts/validation/sample_size.py"
        assert ss.main(["--check-doc", str(VAL / doc)]) == 0
    h = ss.headline()
    assert f"**{h['n_total_enrol']}**" in text("protocol.md")
    assert str(h["n_se_classified"]) in text("sample-size.md") and str(h["n_sp_classified"]) in text("sample-size.md")


def test_exact_binomial_matches_scipy():
    stats = pytest.importorskip("scipy.stats")
    for x, n in ((0, 10), (1, 10), (7, 10), (10, 10), (129, 149), (295, 316), (3, 400)):
        a = 0.025
        lo = 0.0 if x == 0 else stats.beta.ppf(a, x, n - x + 1)
        hi = 1.0 if x == n else stats.beta.ppf(1 - a, x + 1, n - x)
        got = ss.cp_interval(x, n)
        assert got[0] == pytest.approx(lo, abs=1e-9) and got[1] == pytest.approx(hi, abs=1e-9)
    for k, n, p in ((1, 5, 0.3), (129, 149, 0.8), (50, 316, 0.1), (0, 9, 0.5), (10, 9, 0.5)):
        assert ss.binom_sf(k, n, p) == pytest.approx(stats.binom.sf(k - 1, n, p), abs=1e-10)


def _brute_sf(k, n, p):
    return sum(math.comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(max(k, 0), n + 1))


@pytest.mark.parametrize("p1,l0,hand", [(0.90, 0.80, 136.5), (0.95, 0.90, 300.9)])
def test_lower_bound_design_closed_form(p1, l0, hand):
    plan = ss.PLAN
    a, pw = plan["alpha_one_sided"], plan["power"]
    n = ss.min_n_lower_bound(p1, l0, pw, a, plan["guard"])
    k = ss.k_critical(n, l0, a)
    # critical count by brute-force summation, independent of the incomplete beta code
    assert _brute_sf(k, n, l0) <= a < _brute_sf(k - 1, n, l0)
    assert ss.power_lower_bound(n, p1, l0, a) == pytest.approx(_brute_sf(k, n, p1), abs=1e-9)
    assert all(ss.power_lower_bound(m, p1, l0, a) >= pw for m in range(n, n + plan["guard"] + 1))
    assert ss.power_lower_bound(n - 1, p1, l0, a) < pw or not all(
        ss.power_lower_bound(m, p1, l0, a) >= pw for m in range(n - 1, n + plan["guard"]))
    # the exact interval at k* clears the target and at k*-1 does not
    assert ss.cp_lower(k, n, a) > l0 >= ss.cp_lower(k - 1, n, a)
    # hand arithmetic quoted in docs/validation/sample-size.md
    z = statistics.NormalDist().inv_cdf
    normal = ((z(1 - a) * math.sqrt(l0 * (1 - l0)) + z(pw) * math.sqrt(p1 * (1 - p1))) / (p1 - l0)) ** 2
    assert round(normal, 1) == hand and f"{hand}" in text("sample-size.md")
    assert normal <= n <= 1.2 * normal


def test_precision_table_closed_form():
    for p in (0.90, 0.95, 0.97):
        for d in (0.05, 0.075, 0.10):
            n = ss.min_n_precision(p, d)
            assert all(ss.half_width(m, p) <= d for m in range(n, n + 26))
            assert not all(ss.half_width(m, p) <= d for m in range(n - 1, n + 25))
    # exact interval is wider than the normal one, so n >= the normal-approximation n
    n = ss.min_n_precision(0.90, 0.05)
    assert n >= math.ceil(1.95996 ** 2 * 0.9 * 0.1 / 0.05 ** 2)


def test_recruitment_arithmetic():
    assert ss.enrol(149, 0.60, 0.05) == math.ceil(149 / (0.60 * 0.95))
    assert ss.approached(262, 0.10) == 2620
    h = ss.headline()
    assert h["n_total_enrol"] == h["n_af_enrol"] + h["n_non_af_enrol"]
    assert h["joint_power"] == pytest.approx(0.81)


def _tables(md):
    """Yield (header cells, rows) for each pipe table."""
    lines, out, cur = md.splitlines(), [], []
    for ln in lines + [""]:
        if ln.startswith("|"):
            cur.append([c.strip() for c in ln.strip().strip("|").split("|")])
        elif cur:
            out.append((cur[0], [r for r in cur[2:]]))
            cur = []
    return out


def test_data_dictionary_matches_consumers(tmp_path):
    rows = []
    for header, body in _tables(text("crf-and-data-dictionary.md")):
        if header[:1] == ["Field"]:
            rows += body
    assert rows and all(len(r) == 6 for r in rows)
    by = {}
    for r in rows:
        for token in (t.strip() for t in r[4].split(",")):
            by.setdefault(token, set()).update(re.findall(r"`([^`]+)`", r[0]))
    assert by["analysis-required"] == set(an.REQUIRED)
    assert by["analysis-optional"] == set(an.OPTIONAL)
    # harness columns come from the loader's own error message
    import reference_validation as rv
    bad = tmp_path / "bad.csv"
    bad.write_text("x\n1\n2\n")
    for ref, token in ((False, "harness-device-csv"), (True, "harness-reference-csv")):
        with pytest.raises(ValueError) as exc:
            rv.load_csv(bad, reference=ref)
        cols = set(ast.literal_eval(re.search(r"\[.*\]", str(exc.value)).group(0)))
        assert by[token] == cols
    # harness options come from the CLI help
    help_out = subprocess.run([sys.executable, str(ROOT / "scripts" / "reference_validation.py"), "--help"],
                              capture_output=True, text=True, cwd=ROOT, timeout=60).stdout
    cli = set(re.findall(r"--[a-z][a-z-]*", help_out)) - {"--help"}
    notes = " ".join(r[5] for r in rows if "harness-option" in r[4])
    assert cli == set(re.findall(r"--[a-z][a-z-]*", notes))
    assert by["harness-option"] == {"fs", "tolerance_ms", "max_lag_s", "quality_window_s"}
    # closed lists in the dictionary equal the program's
    cell = {r[0].strip("`"): r[2] for r in rows}
    assert set(re.findall(r"`([^`]+)`", cell["device_category"])) == set(an.DEVICE)
    assert set(re.findall(r"`([^`]+)`", cell["reference_label"])) == an.REF_LABELS
    syn = tmp_path / "syn.csv"
    assert an.main(["--make-synthetic", str(syn), "--n", "30", "--seed", "2"]) == 0
    assert syn.read_text().splitlines()[0].split(",") == an.REQUIRED + an.OPTIONAL


def test_protocol_gates_and_wording():
    proto = text("protocol.md")
    for needle in ("G3", "isolation review", "GAP-01", "no interim look", "UNVERIFIED", "not shown to the participant",
                   "cannot show", "RHYTHM_CHANGED", "blinded", "adjudicat", "not_analysed", "timing_failed",
                   "POOR_RECORDING", "Proposed traceability additions"):
        assert needle.lower() in proto.lower(), needle
    # frozen-parameter hash quoted in the protocol is the current one and the release manifest's
    params = hashlib.sha256((ROOT / "backend" / "rhythm_params.json").read_bytes()).hexdigest()
    assert params in proto
    manifest = json.loads((ROOT / "release" / "manifest.json").read_text())
    assert manifest["content"]["files"]["backend/rhythm_params.json"]["sha256"] == params
    # every analysis-plan outcome row exists
    plan = text("analysis-plan.md")
    for cat in an.DEVICE:
        assert f"| `{cat}` |" in plan
    # required traceability section parses as JSON
    block = re.search(r"```json\n(.*?)\n```", proto, re.S).group(1)
    frag = json.loads(block)
    for req in frag["requirements"]:
        for t in req["tests"]:
            path, name = t.split("::")
            assert name in (ROOT / path).read_text(), t


def test_no_forbidden_wording_and_unverified_marked():
    banned = ("validated", "certified", "compliant", "clinically proven", "clinical-grade")
    for path in list(VAL.glob("*.md")) + [ROOT / "scripts" / "validation" / n for n in ("sample_size.py", "analyse_study.py")]:
        low = path.read_text(encoding="utf-8").lower()
        for word in banned:
            assert word not in low, f"{path.name} contains {word!r}"
    # every row of the framework table in the ethics checklist is explicitly unverified
    ethics = text("ethics-and-registration-checklist.md")
    first = next(body for header, body in _tables(ethics) if header[:1] == ["Item"] and "Verified" in header)
    assert first and all(r[2].startswith(("No", "Not applicable")) for r in first)
    stard = text("stard-ai-checklist.md")
    assert "not been checked" in stard and "not verified" in stard.lower()
    ids = set(re.findall(r"^\| (\d+[ab]?) \|", stard, re.M))
    with_sub = {"10", "12", "13", "21"}
    assert {str(i) for i in range(1, 31)} - with_sub <= ids
    assert {"10a", "10b", "12a", "12b", "13a", "13b", "21a", "21b"} <= ids
