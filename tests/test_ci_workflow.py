"""Drift tests: .github/workflows/ci.yml and cloudbuild.yaml vs scripts/ci_local.sh vs docs/regulatory/traceability.json.

The structural checks use regexes so they also run in the hash-locked CI venv, which has no PyYAML;
the real-YAML parse test is skipped there (it runs wherever PyYAML is installed).
"""
import json
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CI = ROOT / ".github/workflows/ci.yml"
LOCAL = ROOT / "scripts/ci_local.sh"
TRACE = ROOT / "docs/regulatory/traceability.json"


def _job_blocks() -> dict[str, str]:
    body = CI.read_text(encoding="utf-8").split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([A-Za-z0-9_-]+):\s*$", body, flags=re.M)
    return {parts[i]: parts[i + 1] for i in range(1, len(parts), 2)}


def _run_commands(block: str) -> list[str]:
    return [m.group(1).strip() for m in re.finditer(r"^[ \t]+run:[ \t]+(.+?)[ \t]*$", block, flags=re.M)]


def _local_rows() -> list[tuple[str, str, str]]:
    out = subprocess.run(["bash", str(LOCAL), "--list"], capture_output=True, text=True, check=True, timeout=30).stdout
    rows = [tuple(line.split("\t")) for line in out.splitlines() if line.strip()]
    assert rows and all(len(r) == 3 for r in rows)
    return rows  # (stage, ci job, command); stage "-" means no local equivalent


def test_workflow_yaml_parses():
    yaml = pytest.importorskip("yaml")
    doc = yaml.safe_load(CI.read_text(encoding="utf-8"))
    assert set(doc["jobs"]) == set(_job_blocks())
    assert doc.get("on") or doc.get(True)  # YAML 1.1 loads the key `on` as boolean True


def test_traceability_ci_refs_exist_as_jobs():
    refs = {t[3:] for r in json.loads(TRACE.read_text())["requirements"] for t in r["tests"] if t.startswith("ci:")}
    assert {"checks", "sbom"} <= refs
    assert refs <= set(_job_blocks()), f"traceability cites CI jobs missing from ci.yml: {refs - set(_job_blocks())}"
    assert {"checks", "tests", "sbom"} <= set(_job_blocks())  # ids documented as stable


def test_every_job_has_timeout_and_permissions():
    text = CI.read_text(encoding="utf-8")
    assert re.search(r"^permissions:\s*\n  contents: read\s*$", text, flags=re.M)  # least privilege by default
    assert re.search(r"^concurrency:", text, flags=re.M)
    for job, block in _job_blocks().items():
        assert re.search(r"^    timeout-minutes:\s*\d+\s*$", block, flags=re.M), f"{job}: no timeout-minutes"
        assert re.search(r"^    permissions:\s*\n      contents: read\s*$", block, flags=re.M), f"{job}: no permissions"
        assert "write" not in block, f"{job}: write permission or write step"


def test_hash_locked_install_and_monthly_audit():
    blocks = _job_blocks()
    assert "python -m pip install --require-hashes -r requirements-ci.lock" in _run_commands(blocks["tests"])
    assert re.search(r'cron:\s*"\S+ \S+ 1 \* \*"', CI.read_text(encoding="utf-8")), "audit must run monthly (day 1)"
    assert "bash scripts/deps/audit_all.sh" in _run_commands(blocks["audit"])


def test_ci_local_list_matches_ci_yml_jobs_and_commands():
    blocks, rows = _job_blocks(), _local_rows()
    assert {job for _, job, _ in rows} == set(blocks), "scripts/ci_local.sh --list and ci.yml disagree on the job set"
    assert [s for s, job, _ in rows if job == "sbom"] == ["-"], "sbom has no local stage; the list must say so"
    for job, block in blocks.items():
        if job == "sbom":
            continue
        ci_cmds = {c for c in _run_commands(block) if not c.startswith("python -m pip install")}
        local = {tok.strip() for s, j, cmd in rows if j == job for tok in cmd.split(" && ") if not tok.startswith("cd ")}
        assert ci_cmds and ci_cmds == local, f"job {job}: ci.yml runs {sorted(ci_cmds)}, ci_local.sh runs {sorted(local)}"


def test_cloud_build_runs_everything_and_can_publish_nothing():
    yaml = pytest.importorskip("yaml")
    doc = yaml.safe_load((ROOT / "cloudbuild.yaml").read_text(encoding="utf-8"))
    assert set(doc) == {"steps", "options", "timeout"}, "no secrets, images, artifacts or service account in the file"
    steps = {s["id"]: s for s in doc["steps"]}
    assert steps["checks"]["args"] == ["scripts/cloudbuild_checks.sh"]
    assert steps["stack"]["args"] == ["scripts/cloudbuild_smoke.sh"]
    assert steps["scan"]["args"] == ["scripts/scan_images.sh"] and steps["scan"]["waitFor"] == ["stack"]
    firmware = " ".join(steps["firmware"]["args"])
    assert "python scripts/firmware_build.py" in firmware and "||" not in firmware, "a failed compile fails the build"
    for s in doc["steps"]:
        assert "secretEnv" not in s and "allowFailure" not in s and "allowExitCodes" not in s
        assert s["name"].startswith("gcr.io/cloud-builders/") or re.search(r"@sha256:[0-9a-f]{64}$", s["name"])
    # The tests run on the Python that production runs.
    base = re.search(r"^FROM (python:\S+) AS runtime", (ROOT / "backend/Dockerfile").read_text(encoding="utf-8"), flags=re.M)[1]
    assert steps["checks"]["name"] == base

    checks, stack = (re.sub(r"^\s*#.*$", "", (ROOT / f"scripts/cloudbuild_{n}.sh").read_text(encoding="utf-8"), flags=re.M)
                     for n in ("checks", "smoke"))
    assert "scripts/ci_local.sh --no-evidence ||" in checks and "--only" not in checks, "all stages, none left out"
    assert "scripts/compose_smoke.sh </dev/null" in stack
    assert not re.search(r"docker push|gcloud|--no-build", checks + stack)


def test_ci_local_rejects_unknown_option_and_stage():
    for args in (["--bogus"], ["--only", "nope"]):
        res = subprocess.run(["bash", str(LOCAL), *args], capture_output=True, text=True, timeout=30)
        assert res.returncode == 2
