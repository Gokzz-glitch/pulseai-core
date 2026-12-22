"""Unit tests for scripts/reproduce/compare_reports.py.

These test the comparison logic with small fixtures and the committed reports only.
They never download data and never re-run an evaluation (see scripts/reproduce/run_all.sh).
"""
import copy
import importlib.util
import json
import math
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("compare_reports", ROOT / "scripts" / "reproduce" / "compare_reports.py")
cr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cr)

QRS = ROOT / "test_results" / "qrs_eval_mitdb.json"
CINC = ROOT / "test_results" / "rhythm_eval_cinc2017.json"


def _load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _write(tmp_path, name, obj):
    p = tmp_path / name
    p.write_text(json.dumps(obj), encoding="utf-8")
    return str(p)


# ---------------------------------------------------------------- comparison logic

def test_identical_reports_have_no_differences():
    r = {"a": 1, "b": [0.5, {"c": "x"}], "d": None, "e": True}
    assert cr.compare(r, copy.deepcopy(r)) == []


def test_generated_utc_ignored_by_default_but_not_other_stamps():
    a = {"generated_utc": "2026-12-06T22:29:17+00:00", "params_fitted_utc": "t1", "n": 1}
    b = {"generated_utc": "2026-12-21T23:00:00+00:00", "params_fitted_utc": "t2", "n": 1}
    diffs = cr.compare(a, b)
    assert [d["path"] for d in diffs] == ["/params_fitted_utc"]
    assert cr.compare(a, b, ignore=("generated_utc", "params_fitted_utc")) == []


def test_integer_count_off_by_one_is_a_difference():
    diffs = cr.compare({"all": {"tp": 100122}}, {"all": {"tp": 100121}})
    assert len(diffs) == 1
    assert diffs[0]["path"] == "/all/tp" and diffs[0]["kind"] == "number"
    assert diffs[0]["abs_diff"] == 1


def test_float_tolerance_boundary():
    assert cr.compare({"se": 0.9939}, {"se": 0.9939 + 5e-7}) == []
    assert len(cr.compare({"se": 0.9939}, {"se": 0.9939 + 2e-6})) == 1
    # an explicit, looser tolerance is honoured
    assert cr.compare({"se": 0.9939}, {"se": 0.9940}, tol=1e-3) == []


def test_missing_keys_in_either_direction():
    kinds = {d["kind"]: d["path"] for d in cr.compare({"a": 1, "b": 2}, {"a": 1, "c": 3})}
    assert kinds == {"only_in_committed": "/b", "only_in_regenerated": "/c"}


def test_list_length_and_element_differences():
    d = cr.compare({"ci": [0.9329, 0.9823]}, {"ci": [0.9329, 0.9830]})
    assert [x["path"] for x in d] == ["/ci[1]"]
    d = cr.compare({"ci": [0.1, 0.2]}, {"ci": [0.1]})
    assert d[0]["kind"] == "list_length" and (d[0]["committed"], d[0]["regenerated"]) == (2, 1)


def test_type_changes_are_differences_even_when_values_look_equal():
    assert cr.compare({"x": 1}, {"x": "1"})[0]["kind"] == "type"
    assert cr.compare({"x": True}, {"x": 1})[0]["kind"] == "type"   # bool is not a number here
    assert cr.compare({"x": None}, {"x": 0})[0]["kind"] == "type"
    assert cr.compare({"x": "REGULAR_NO_AF"}, {"x": "POSSIBLE_AF"})[0]["kind"] == "value"


def test_nan_equals_nan_but_not_a_number():
    nan = float("nan")
    assert cr.compare({"x": nan}, {"x": nan}) == []
    assert len(cr.compare({"x": nan}, {"x": 0.5})) == 1


def test_nested_path_is_reported():
    a = {"per_record": {"108": {"tp": 1700}}}
    b = {"per_record": {"108": {"tp": 1699}}}
    assert cr.compare(a, b)[0]["path"] == "/per_record/108/tp"


# ---------------------------------------------------------------- command line

def test_cli_exit_codes(tmp_path, capsys):
    base = {"generated_utc": "x", "all": {"se": 0.9939, "tp": 5}}
    same = _write(tmp_path, "same.json", {**base, "generated_utc": "y"})
    bad = _write(tmp_path, "bad.json", {**base, "all": {"se": 0.9939, "tp": 4}})
    ref = _write(tmp_path, "ref.json", base)

    assert cr.main([ref, same]) == 0
    assert "REPRODUCED" in capsys.readouterr().out

    assert cr.main([ref, bad]) == 1
    out = capsys.readouterr().out
    assert "REPRODUCTION FAILURE: 1 difference" in out and "/all/tp" in out

    assert cr.main([ref, str(tmp_path / "missing.json")]) == 2
    (tmp_path / "broken.json").write_text("{not json", encoding="utf-8")
    assert cr.main([ref, str(tmp_path / "broken.json")]) == 2


def test_cli_truncates_long_diff_lists_but_still_fails(tmp_path, capsys):
    a = {"v": list(range(10))}
    b = {"v": [x + 1 for x in range(10)]}
    assert cr.main([_write(tmp_path, "a.json", a), _write(tmp_path, "b.json", b), "--max-diffs", "3"]) == 1
    out = capsys.readouterr().out
    assert "10 difference(s)" in out and "7 more not shown" in out


# ---------------------------------------------------------------- the committed reports as fixtures

@pytest.mark.parametrize("path", [QRS, CINC])
def test_committed_report_compared_with_itself_reproduces(path):
    r = _load(path)
    assert cr.compare(r, copy.deepcopy(r)) == []
    assert cr.main([str(path), str(path)]) == 0


def test_one_flipped_confusion_count_in_the_committed_cinc_report_is_caught():
    a = _load(CINC)
    b = copy.deepcopy(a)
    b["confusion"]["A"]["POSSIBLE_AF"] -= 1
    diffs = cr.compare(a, b)
    assert [d["path"] for d in diffs] == ["/confusion/A/POSSIBLE_AF"]


def test_headline_rows_for_both_report_kinds():
    q, c = _load(QRS), _load(CINC)
    assert cr.detect_kind(q) == "qrs" and cr.detect_kind(c) == "cinc" and cr.detect_kind({}) is None
    rows = {label: (old, new) for label, old, new in cr.headline_rows(q, q)}
    assert rows["QRS sensitivity, all 44 records"] == (0.9939, 0.9939)
    assert rows["QRS positive predictivity, all 44 records"] == (0.9853, 0.9853)
    rows = {label: old for label, old, _ in cr.headline_rows(c, c)}
    assert rows["AF sensitivity when classified"] == 0.9652
    assert rows["AF specificity vs normal when classified"] == 0.9773
    # a regenerated report missing a headline field is shown as missing, not an exception
    assert cr.headline_rows(q, {})[0][2] == "<missing>"


# ---------------------------------------------------------------- committed reports are self-consistent

def test_committed_qrs_report_pools_match_per_record_rows():
    r = _load(QRS)
    per = r["per_record"]
    assert len(per) == 44 and not {"102", "104", "107", "217"} & set(per)
    for rec, row in per.items():
        assert row["se"] == round(row["tp"] / max(1, row["tp"] + row["fn"]), 4), rec
        assert row["ppv"] == round(row["tp"] / max(1, row["tp"] + row["fp"]), 4), rec
    for field in ("tp", "fn", "fp"):
        assert r["all"][field] == sum(row[field] for row in per.values()), field
    # DS1 and DS2 partition the 44 records
    for field in ("records", "tp", "fn", "fp"):
        assert r["ds1"][field] + r["ds2"][field] == r["all"][field], field
    a = r["all"]
    assert a["se"] == round(a["tp"] / (a["tp"] + a["fn"]), 4)
    assert a["ppv"] == round(a["tp"] / (a["tp"] + a["fp"]), 4)


def _wilson(k, n, z=1.959964):
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return [round(c - h, 4), round(c + h, 4)]


def test_committed_cinc_report_rates_confusion_and_wilson_intervals_agree():
    r = _load(CINC)
    conf, rec = r["confusion"], r["records"]
    for label, row in conf.items():
        assert sum(row.values()) == rec[label], label
    for name, m in r["metrics"].items():
        assert 0 <= m["k"] <= m["n"], name
        assert m["value"] == round(m["k"] / m["n"], 4), name
        assert m["ci95_wilson"] == _wilson(m["k"], m["n"]), name
    m = r["metrics"]
    a_called = conf["A"]["POSSIBLE_AF"] + conf["A"]["REGULAR_NO_AF"]
    n_called = conf["N"]["POSSIBLE_AF"] + conf["N"]["REGULAR_NO_AF"]
    assert (m["af_sensitivity_when_classified"]["k"], m["af_sensitivity_when_classified"]["n"]) == (conf["A"]["POSSIBLE_AF"], a_called)
    assert (m["af_specificity_vs_normal_when_classified"]["k"], m["af_specificity_vs_normal_when_classified"]["n"]) == (conf["N"]["REGULAR_NO_AF"], n_called)
    assert sum(rec.values()) == 4229
