"""Supply chain: Dependabot config, audit script and policy document exist and say what they must."""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DEPENDABOT = ROOT / ".github" / "dependabot.yml"


def _blocks():
    text = DEPENDABOT.read_text(encoding="utf-8")
    parts = re.split(r"^\s*-\s*package-ecosystem:", text, flags=re.M)[1:]
    out = []
    for p in parts:
        eco = re.match(r'\s*"?([a-z-]+)"?', p).group(1)
        d = re.search(r'directory:\s*"?([^"\n]+)"?', p).group(1).strip()
        out.append((eco, d, p))
    return out


def test_dependabot_covers_every_ecosystem_weekly():
    blocks = _blocks()
    have = {(e, d) for e, d, _ in blocks}
    required = {("pip", "/backend"), ("npm", "/frontend"),
                ("github-actions", "/"), ("docker", "/backend"), ("docker", "/frontend"),
                ("docker", "/deploy/mosquitto"), ("docker", "/deploy/caddy"), ("gomod", "/deploy/caddy/program"),
                ("docker", "/deploy/monitoring"), ("gomod", "/deploy/monitoring/program/prometheus"),
                ("gomod", "/deploy/monitoring/program/alertmanager")}
    assert required <= have, f"missing dependabot entries: {sorted(required - have)}"
    for eco, d, body in blocks:
        assert re.search(r'interval:\s*"?weekly"?', body), f"{eco} {d} is not weekly"
    for eco, d, _ in blocks:
        if eco == "docker":
            assert (ROOT / d.lstrip("/") / "Dockerfile").is_file(), f"no Dockerfile in {d}"
        if eco in ("npm",):
            assert (ROOT / d.lstrip("/") / "package.json").is_file(), f"no package.json in {d}"


def test_dependabot_does_not_propose_frozen_numeric_bumps():
    body = next(b for e, d, b in _blocks() if e == "pip" and d == "/backend")
    for name in ("numpy", "scipy"):
        assert re.search(r'dependency-name:\s*"%s"' % name, body), f"{name} must be ignored by dependabot"


def test_audit_script_is_valid_bash_and_executable():
    script = ROOT / "scripts" / "deps" / "audit_all.sh"
    assert script.is_file()
    assert os.access(script, os.X_OK), "scripts/deps/audit_all.sh must be executable"
    text = script.read_text(encoding="utf-8")
    for needle in ("pip-audit", "--disable-pip", "-s osv", "npm audit --omit=dev", "npm ci --ignore-scripts",
                   "backend/requirements.lock", "requirements-ci.lock", "--npm-fix-preview"):
        assert needle in text, f"audit script no longer runs: {needle}"
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("bash not available")
    r = subprocess.run([bash, "-n", str(script)], capture_output=True, text=True, timeout=10)
    assert r.returncode == 0, r.stderr


def test_policy_document_has_required_sections():
    text = (ROOT / "docs" / "security" / "dependency-management.md").read_text(encoding="utf-8")
    for needle in ("Update procedure", "Patch deadlines", "PROPOSED", "Rollback", "release manifest",
                   "firebase-admin", "--require-hashes", "numpy and scipy are frozen"):
        assert needle in text, f"policy document is missing: {needle}"
