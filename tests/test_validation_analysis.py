"""Study analysis program checks on hand-built and synthetic rows (A19). No real data, no results."""
import importlib.util
import json
import statistics
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / "validation" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


an = _load("analyse_study")


def row(i, ref, cat, **kw):
    r = {"id": f"P-{i:04d}", "age": 50.0, "sex": "F", "reference_label": ref, "device_category": cat,
         "device_score": 0.5, "recording_quality": "adequate", "site": "S1", "skin_tone": "IV", "motion": "none",
         "device_hr_bpm": None, "reference_hr_bpm": None}
    r.update(kw)
    return r


def hand_rows():
    rows, i = [], 0
    for ref, cat, n in (("AF", "POSSIBLE_AF", 6), ("AF", "REGULAR_NO_AF", 1), ("AF", "INCONCLUSIVE", 1),
                        ("AF", "POOR_RECORDING", 1), ("AF", "timing_failed", 1),
                        ("SINUS", "REGULAR_NO_AF", 10), ("OTHER_RHYTHM", "REGULAR_NO_AF", 5),
                        ("SINUS", "POSSIBLE_AF", 1), ("OTHER_RHYTHM", "POSSIBLE_AF", 1),
                        ("SINUS", "not_analysed", 1), ("OTHER_RHYTHM", "INCONCLUSIVE_HR_HIGH", 1),
                        ("SINUS", "INCONCLUSIVE_HR_LOW", 1),
                        ("UNREADABLE", "POSSIBLE_AF", 2), ("RHYTHM_CHANGED", "REGULAR_NO_AF", 1),
                        ("PACED_RHYTHM", "POSSIBLE_AF", 1)):
        for _ in range(n):
            i += 1
            rows.append(row(i, ref, cat))
    return rows


def test_exact_counts_and_intervals_by_hand():
    rep = an.analyse(hand_rows())
    p = rep["primary"]
    assert (p["tp"], p["fn"], p["af_unclassified"], p["n_af"]) == (6, 1, 3, 10)
    assert (p["tn"], p["fp"], p["non_af_unclassified"], p["n_non_af"]) == (15, 2, 3, 20)
    assert p["sensitivity_classified"]["estimate"] == round(6 / 7, 4)
    assert p["specificity_classified"]["estimate"] == round(15 / 17, 4)
    stats = pytest.importorskip("scipy.stats")
    lo = stats.beta.ppf(0.025, 6, 2)
    hi = stats.beta.ppf(0.975, 7, 1)
    assert p["sensitivity_classified"]["ci95_exact"] == [round(lo, 4), round(hi, 4)]
    f = rep["flow"]
    assert (f["enrolled_rows"], f["reference_unreadable"], f["paced_rhythm_found_on_12_lead"],
            f["rhythm_changed_between_12_leads"], f["in_primary_population"]) == (34, 2, 1, 1, 30)


def test_all_attempt_denominators_include_unclassified():
    p = an.analyse(hand_rows())["primary"]
    assert (p["sensitivity_all_attempts"]["x"], p["sensitivity_all_attempts"]["n"]) == (6, 10)
    strict = p["specificity_all_attempts_unclassified_as_failure"]
    flag = p["specificity_all_attempts_unclassified_as_not_flagged"]
    assert (strict["x"], strict["n"]) == (15, 20) and (flag["x"], flag["n"]) == (18, 20)
    assert (p["unclassified_rate_af"]["x"], p["unclassified_rate_af"]["n"]) == (3, 10)
    cross = an.analyse(hand_rows())["cross_tab_reference_by_device_outcome"]
    assert cross["AF"]["POOR_RECORDING"] == 1 and cross["AF"]["timing_failed"] == 1
    assert cross["SINUS"]["not_analysed"] == 1 and cross["UNREADABLE"]["total"] == 2
    assert cross["AF"]["total"] == 10 and sum(cross["AF"][c] for c in an.DEVICE) == 10
    md = an.to_markdown(an.analyse(hand_rows()))
    assert "all attempts" in md and "Unclassified among AF: 3/10" in md


def test_subgroup_cells_are_not_suppressed_and_counted():
    rows = hand_rows()
    rows[0]["age"] = 80.0
    sub = an.analyse(rows)["subgroups_descriptive_only"]
    assert sub["age_band"]["75+"]["n_af"] == 1 and sub["age_band"]["40-59"]["n_af"] == 9
    assert sub["skin_tone_group"]["IV-VI"]["n_af"] == 10
    assert set(sub["non_af_type"]) == {"SINUS", "OTHER_RHYTHM"}
    assert "UNREADABLE" not in json.dumps(sub)


def test_heart_rate_agreement_by_hand():
    rows = [row(i, "SINUS", "REGULAR_NO_AF", device_hr_bpm=70.0 + d, reference_hr_bpm=70.0)
            for i, d in enumerate((2, -2, 4, 0), start=1)]
    hr = an.analyse(rows)["heart_rate_agreement"]
    sd = statistics.stdev((2, -2, 4, 0))
    assert hr["pairs"] == 4 and hr["bias_bpm"] == 1.0 and hr["sd_bpm"] == round(sd, 2)
    assert hr["limits_of_agreement_bpm"] == [round(1 - 1.96 * sd, 2), round(1 + 1.96 * sd, 2)]
    assert hr["mae_bpm"] == 2.0
    assert an.heart_rate(rows[:1])["pairs"] == 1


def write_csv(path, rows):
    import csv
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=an.REQUIRED + an.OPTIONAL)
        w.writeheader()
        for r in rows:
            w.writerow({k: ("" if r.get(k) is None else r[k]) for k in an.REQUIRED + an.OPTIONAL})


def test_bad_input_is_rejected_not_repaired(tmp_path):
    good = hand_rows()[:3]
    for mutate, msg in ((lambda rs: rs[0].update(device_category="MAYBE_AF"), "device_category"),
                        (lambda rs: rs[1].update(id=rs[0]["id"]), "duplicate"),
                        (lambda rs: rs[0].update(age=17), "age"),
                        (lambda rs: rs[0].update(reference_label="af"), "reference_label"),
                        (lambda rs: rs[0].update(sex="X"), "sex")):
        rows = [dict(r) for r in good]
        mutate(rows)
        path = tmp_path / "x.csv"
        write_csv(path, rows)
        with pytest.raises(an.InputError, match=msg):
            an.read_rows(str(path))
    path = tmp_path / "nocol.csv"
    path.write_text("id,age\nP-1,40\n")
    with pytest.raises(an.InputError, match="missing columns"):
        an.read_rows(str(path))


def test_prereg_hash_mismatch_refused(tmp_path, capsys):
    path = tmp_path / "real.csv"
    write_csv(path, hand_rows())
    assert an.main([str(path)]) == 2  # real ids, no pre-registration
    assert "requires --prereg" in capsys.readouterr().err
    stub = an.prereg_stub()
    pre = tmp_path / "prereg.json"
    pre.write_text(json.dumps(dict(stub, rhythm_params_sha256="0" * 64)))
    assert an.main([str(path), "--prereg", str(pre), "--out", str(tmp_path / "o.json")]) == 2
    assert "not the frozen one" in capsys.readouterr().err
    pre.write_text(json.dumps(stub))
    assert an.main([str(path), "--prereg", str(pre), "--out", str(tmp_path / "o.json"), "--md", str(tmp_path / "o.md")]) == 0
    out = json.loads((tmp_path / "o.json").read_text())
    assert out["rhythm_params_sha256_checked"] == stub["rhythm_params_sha256"] and not out["synthetic_input"]
    assert "SYNTHETIC" not in (tmp_path / "o.md").read_text()


def test_synthetic_run_is_labelled_and_deterministic(tmp_path):
    a, b = tmp_path / "a.csv", tmp_path / "b.csv"
    assert an.main(["--make-synthetic", str(a), "--n", "120", "--seed", "5"]) == 0
    assert an.main(["--make-synthetic", str(b), "--n", "120", "--seed", "5"]) == 0
    assert a.read_text() == b.read_text()
    rep = an.analyse(an.read_rows(str(a)))
    assert rep["synthetic_input"] and rep["sample_adequacy"]["classified_af_planned"] == 149
    assert an.to_markdown(rep).startswith("**SYNTHETIC INPUT")
    assert an.main([str(a), "--out", str(tmp_path / "r.json"), "--md", str(tmp_path / "r.md")]) == 0


def test_stub_has_frozen_hashes_and_targets():
    stub = an.prereg_stub()
    assert len(stub["rhythm_params_sha256"]) == 64 and len(stub["rhythm_py_sha256"]) == 64
    assert stub["rhythm_params_sha256"] == stub["rhythm_params_sha256_in_release_manifest"]
    assert stub["targets"]["se_lower"] == 0.80 and stub["targets"]["sp_lower"] == 0.90
