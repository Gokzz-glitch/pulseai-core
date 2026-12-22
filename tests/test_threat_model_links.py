"""The threat-model link checker: it passes on the repository and fails on deliberately broken copies.

The checker (scripts/security/check_threat_model.py) proves that cited tests and files exist. These tests prove the
checker itself notices a missing test function, a missing file, an undefined open gap, a row without evidence,
an incomplete STRIDE coverage and a forbidden phrase.
"""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "security" / "check_threat_model.py"
_spec = importlib.util.spec_from_file_location("check_threat_model", SCRIPT)
ctm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ctm)

HEADER = "| ID | STRIDE | Threat | Control in repo | Evidence | Status |\n|---|---|---|---|---|---|\n"
GOOD_EVIDENCE = "`tests/test_x.py::test_a`"


def _rows(evidence=GOOD_EVIDENCE, status="PARTIAL (OG-01)", letters="STRIDE", boundary=1):
    return "".join(f"| TB{boundary}-{c} | {c} | threat | control | {evidence} | {status} |\n" for c in letters)


def make_repo(tmp_path, rows=None, residual=None, extra_text=""):
    d = tmp_path / "docs" / "security" / "cybersecurity-file"
    d.mkdir(parents=True)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text("def test_a():\n    pass\n", encoding="utf-8")
    (tmp_path / "frontend.test.ts").write_text("it('keeps the token in memory only', () => {})\n", encoding="utf-8")
    (d / "02-threat-model.md").write_text(
        "# Threat model\n\n## TB1. Boundary\n\n" + HEADER + (rows if rows is not None else _rows()) + extra_text,
        encoding="utf-8")
    (d / "04-residual-risk.md").write_text(
        "# Residual\n\n| ID | Gap |\n|---|---|\n"
        + (residual if residual is not None else "| OG-01 | not pen-tested |\n"), encoding="utf-8")
    return tmp_path


def kinds(report):
    return {p["kind"] for p in report["problems"]}


def test_repository_documents_pass_the_checker():
    report = ctm.check(REPO)
    assert report["problems"] == [], json.dumps(report["problems"][:5], indent=1)
    s = report["stats"]
    assert s["boundaries"] == 6 and s["threat_rows"] >= 36
    assert s["test_refs"] >= 60 and s["og_defined"] >= 15


def test_a_minimal_valid_repository_passes(tmp_path):
    make_repo(tmp_path)
    report = ctm.check(tmp_path, boundaries=1)
    assert report["ok"] and report["problems"] == []
    assert report["stats"]["threat_rows"] == 6


def test_a_test_name_that_does_not_exist_is_reported(tmp_path):
    make_repo(tmp_path, rows=_rows(evidence="`tests/test_x.py::test_renamed_away`"))
    report = ctm.check(tmp_path, boundaries=1)
    assert "broken_reference" in kinds(report)
    assert any("test_renamed_away" in p["message"] for p in report["problems"])


def test_a_file_that_does_not_exist_is_reported(tmp_path):
    make_repo(tmp_path, rows=_rows(evidence="`tests/test_missing.py::test_a`; `backend/nope.py`"))
    report = ctm.check(tmp_path, boundaries=1)
    msgs = " ".join(p["message"] for p in report["problems"])
    assert "tests/test_missing.py" in msgs and "backend/nope.py" in msgs


def test_non_python_test_reference_must_name_text_in_the_file(tmp_path):
    make_repo(tmp_path)
    make_repo_dir = tmp_path / "frontend"
    make_repo_dir.mkdir()
    (make_repo_dir / "a.test.ts").write_text("it('keeps the token in memory only', () => {})\n", encoding="utf-8")
    (tmp_path / "docs" / "security" / "cybersecurity-file" / "02-threat-model.md").write_text(
        "## TB1. B\n\n" + HEADER + _rows(evidence="`frontend/a.test.ts::keeps the token in memory only`"),
        encoding="utf-8")
    assert ctm.check(tmp_path, boundaries=1)["ok"] is True
    (make_repo_dir / "a.test.ts").write_text("it('something else', () => {})\n", encoding="utf-8")
    assert "broken_reference" in kinds(ctm.check(tmp_path, boundaries=1))


def test_an_open_gap_id_that_is_not_defined_is_reported(tmp_path):
    make_repo(tmp_path, rows=_rows(status="PARTIAL (OG-77)"))
    report = ctm.check(tmp_path, boundaries=1)
    assert "unknown_og" in kinds(report)


def test_duplicate_gap_definition_is_reported(tmp_path):
    make_repo(tmp_path, residual="| OG-01 | a |\n| OG-01 | b |\n")
    assert "duplicate_og" in kinds(ctm.check(tmp_path, boundaries=1))


def test_rows_without_the_required_evidence_are_reported(tmp_path):
    rows = (_rows(evidence="none", status="IMPLEMENTED", letters="S")
            + _rows(evidence="none", status="PARTIAL (OG-01)", letters="T")
            + _rows(evidence=GOOD_EVIDENCE, status="PARTIAL", letters="R")
            + _rows(evidence="none", status="OPEN GAP", letters="I")
            + _rows(evidence="none", status="N/A", letters="D")
            + _rows(evidence="none", status="MAYBE", letters="E"))
    report = ctm.check(make_repo(tmp_path, rows=rows), boundaries=1)
    assert {"no_test", "partial_incomplete", "gap_without_og", "na_without_reason", "bad_status"} <= kinds(report)


def test_open_gap_and_na_rows_are_accepted_when_complete(tmp_path):
    rows = (_rows(evidence="none", status="OPEN GAP (OG-01)", letters="S")
            + _rows(evidence="none", status="N/A (no such interface)", letters="T")
            + _rows(letters="RIDE"))
    assert ctm.check(make_repo(tmp_path, rows=rows), boundaries=1)["ok"]


def test_missing_stride_letter_and_missing_boundary_are_reported(tmp_path):
    report = ctm.check(make_repo(tmp_path, rows=_rows(letters="STRID")), boundaries=1)
    assert "stride_coverage" in kinds(report)
    assert any("E" in p["message"] for p in report["problems"] if p["kind"] == "stride_coverage")
    report = ctm.check(tmp_path, boundaries=2)  # the same repo, but two boundaries are expected
    assert any("TB2" in p["message"] for p in report["problems"])


def test_duplicate_ids_and_stride_mismatch_are_reported(tmp_path):
    rows = _rows(letters="STRIDE") + "| TB1-S | T | dup | c | " + GOOD_EVIDENCE + " | PARTIAL (OG-01) |\n"
    assert {"duplicate_id", "stride_mismatch"} <= kinds(ctm.check(make_repo(tmp_path, rows=rows), boundaries=1))


@pytest.mark.parametrize("phrase", ["certified", "compliant", "secure by design", "unhackable"])
def test_forbidden_phrases_are_reported(tmp_path, phrase):
    make_repo(tmp_path, extra_text=f"\nThe device is {phrase}.\n")
    assert "forbidden_phrase" in kinds(ctm.check(tmp_path, boundaries=1))


def test_compliance_and_hyphenated_words_are_not_false_positives(tmp_path):
    make_repo(tmp_path, extra_text="\nCompliance work is not done; non-certified parts exist.\n")
    assert "forbidden_phrase" not in kinds(ctm.check(tmp_path, boundaries=1))


def test_broken_markdown_link_and_fenced_blocks(tmp_path):
    make_repo(tmp_path, extra_text="\nSee [x](missing.md).\n\n```\n`backend/not_checked_in_fences.py`\n```\n")
    report = ctm.check(tmp_path, boundaries=1)
    assert kinds(report) == {"broken_link"}


def test_missing_documentation_directory_is_a_problem(tmp_path):
    report = ctm.check(tmp_path, boundaries=1)
    assert not report["ok"] and "missing" in kinds(report)


def test_cli_exit_codes_and_json(tmp_path):
    make_repo(tmp_path)
    ok = subprocess.run([sys.executable, str(SCRIPT), "--root", str(tmp_path), "--boundaries", "1", "--json"],
                        capture_output=True, text=True, timeout=30)
    assert ok.returncode == 0 and json.loads(ok.stdout)["ok"] is True
    (tmp_path / "tests" / "test_x.py").write_text("def test_other():\n    pass\n", encoding="utf-8")
    bad = subprocess.run([sys.executable, str(SCRIPT), "--root", str(tmp_path), "--boundaries", "1", "--json"],
                         capture_output=True, text=True, timeout=30)
    assert bad.returncode == 1 and json.loads(bad.stdout)["problems"]
    usage = subprocess.run([sys.executable, str(SCRIPT), "--root", str(tmp_path / "nope")],
                           capture_output=True, text=True, timeout=30)
    assert usage.returncode == 2
