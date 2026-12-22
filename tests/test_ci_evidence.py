"""Unit tests for scripts/ci_evidence.py (renderer for scripts/ci_local.sh results). No network, no subprocess."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import ci_evidence as ev  # noqa: E402

META = {
    "date": "2026-12-22", "utc": "2026-12-22 10:00:00Z", "sha": "abc1234" * 5 + "abcde", "branch": "prod/test",
    "dirty": "0", "python": "3.10.20 (/x/python)", "node": "v22.1.0", "npm": "10.9.9",
    "machine": "Linux 6.1, x86_64, 4 vCPU", "note": "venv from lock",
}
TSV = "\n".join([
    "compile\tPASS\t0\t1.2\t120 .py files compiled\tpython -m compileall -q backend scripts tests",
    "pytest\tPASS\t0\t58.4\t1427 passed in 58.1s\tpython -m pytest -q tests",
    "manifest\tWARN\t1\t0.3\texpected: regenerate last | x\tpython scripts/release_manifest.py --check",
    "audit\tSKIPPED\t-\t0.0\tno network: pypi unreachable\tbash scripts/deps/audit_all.sh",
])


def test_render_contains_required_evidence():
    md = ev.render_markdown(ev.parse_results(TSV), META)
    assert META["sha"] in md and "3.10.20" in md and "v22.1.0" in md and "10.9.9" in md and "4 vCPU" in md
    assert "python -m pytest -q tests" in md and "1427 passed in 58.1s" in md
    assert "| pytest | PASS | 0 | 58.4 |" in md
    for needle in ("Docker image builds", "GitHub Actions: no workflow ran", "Real browsers", "Hardware"):
        assert needle in md
    assert "What was NOT run" in md and "Expected warning: regenerate the release manifest last" in md
    assert "expected: regenerate last \\| x" in md  # pipes inside a cell must not break the table


def test_skipped_is_never_a_pass():
    st = ev.parse_results(TSV)
    assert ev.overall(st) == "INCOMPLETE"
    assert ev.overall([s for s in st if s.status != "SKIPPED"]) == "PASS WITH WARNINGS"
    assert ev.overall([s for s in st if s.status == "PASS"]) == "PASS"
    assert ev.overall(st + ev.parse_results("x\tFAIL\t1\t0.1\tboom\tfalse")) == "FAIL"
    assert ev.overall([]) == "NO RESULTS"
    md = ev.render_markdown(st, META)
    assert "**Overall: INCOMPLETE**" in md and "SKIPPED means the stage did not run" in md


@pytest.mark.parametrize("bad", [
    "compile\tPASS\t0\t1.2\tonly five fields",
    "compile\tOK\t0\t1.2\tsummary\tcmd",
    "compile\tPASS\t0\tfast\tsummary\tcmd",
])
def test_malformed_results_are_rejected(bad):
    with pytest.raises(ValueError):
        ev.parse_results(bad)


def test_fail_tail_comes_from_the_log_without_ansi(tmp_path):
    (tmp_path / "claims.log").write_text("\x1b[31mline one\x1b[0m\n" + "\n".join(f"l{i}" for i in range(40)) + "\n")
    st = ev.parse_results("claims\tFAIL\t1\t0.2\texit 1\tpython scripts/check_claims.py", tmp_path)
    assert st[0].tail.splitlines()[-1] == "l39" and len(st[0].tail.splitlines()) == ev.TAIL_LINES
    assert "\x1b" not in st[0].tail
    assert "### claims (FAIL)" in ev.render_markdown(st, META)


def test_write_evidence_names_files_by_utc_date(tmp_path):
    md, js = ev.write_evidence(ev.parse_results(TSV), META, tmp_path)
    assert md.name == "ci-local-2026-12-22.md" and js.name == "ci-local-2026-12-22.json"
    data = json.loads(js.read_text())
    assert data["overall"] == "INCOMPLETE" and [s["name"] for s in data["stages"]][0] == "compile"
    assert data["not_run"] == list(ev.NOT_RUN)


def test_main_returns_2_on_bad_input(tmp_path, capsys):
    bad = tmp_path / "r.tsv"
    bad.write_text("garbage\n")
    assert ev.main(["--results", str(bad), "--out-dir", str(tmp_path / "o")]) == 2
    assert "ci_evidence:" in capsys.readouterr().err
