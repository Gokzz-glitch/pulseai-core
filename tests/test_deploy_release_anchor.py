"""Static checks: release files reach the image, audit receipts get their own volume, one worker.

No Docker daemon is used; these do not prove an image builds or a container starts.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml", reason="PyYAML is needed for the compose checks")

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "deploy" / "scripts" / "stage-release.sh"


@pytest.fixture(scope="module")
def backend():
    text = (ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8")
    return yaml.safe_load(text)["services"]["backend"], text


def test_audit_receipts_are_on_a_separate_anchor_volume_and_required(backend):
    svc, text = backend
    env, vols = svc["environment"], svc["volumes"]
    assert env["PULSEAI_AUDIT_RECEIPT_PATH"] == "/anchor/receipts.jsonl"
    assert str(env["PULSEAI_AUDIT_REQUIRE_RECEIPTS"]) == "1"
    assert "${PULSEAI_AUDIT_RECEIPT_KEY:?" in text, "the receipt HMAC key must fail fast when unset"
    named = {v.split(":")[0]: v.split(":")[1] for v in vols if isinstance(v, str)}
    assert named["pulseai-anchor"] == "/anchor"
    assert named["pulseai-audit"] != "/anchor" and "pulseai-audit" != "pulseai-anchor"
    assert not env["PULSEAI_AUDIT_RECEIPT_PATH"].startswith(env["PULSEAI_AUDIT_LOG_PATH"].rsplit("/", 1)[0])


def test_backend_runs_exactly_one_uvicorn_worker():
    df = (ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
    cmd = [l for l in df.splitlines() if l.startswith("CMD")][-1]
    assert re.search(r'"--workers",\s*"1"', cmd), cmd
    assert "/anchor" in df, "the image must create /anchor owned by the non-root user"
    compose = (ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8")
    assert not re.search(r"--workers[ =]([2-9]|\d\d)", compose)


def test_dockerignore_lets_public_release_files_in_and_keeps_keys_out():
    lines = [l.strip() for l in (ROOT / "backend" / ".dockerignore").read_text(encoding="utf-8").splitlines()]
    assert "release_data/*" in lines
    for keep in ("manifest.json", "manifest.json.sig", "release_public_key.pem"):
        assert f"!release_data/{keep}" in lines
    assert not any(l.startswith("!") and ("private" in l or l.endswith(".key")) for l in lines)
    assert "release_data/" not in lines, "excluding the whole directory would drop the manifest"


def _run(*args):
    return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True)


def _release(tmp: Path, sig=True, pub=True, pub_text="-----BEGIN PUBLIC KEY-----\nAAAA\n-----END PUBLIC KEY-----\n"):
    src = tmp / "release"
    src.mkdir()
    (src / "manifest.json").write_text('{"content":{}}', encoding="utf-8")
    if sig:
        (src / "manifest.json.sig").write_bytes(b"sig")
    if pub:
        (src / "release_public_key.pem").write_text(pub_text, encoding="utf-8")
    return src


def test_stage_release_copies_the_three_files_and_ignores_them_in_git(tmp_path):
    src, dest = _release(tmp_path), tmp_path / "backend" / "release_data"
    r = _run("-r", str(src), "-d", str(dest), "-s")
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in dest.iterdir()) == [".gitignore", "manifest.json", "manifest.json.sig", "release_public_key.pem"]
    assert (dest / ".gitignore").read_text().startswith("*")


def test_stage_release_refuses_private_keys_missing_manifest_and_half_signed(tmp_path):
    bad = _release(tmp_path / "a" if (tmp_path / "a").mkdir() is None else tmp_path,
                   pub_text="-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n")
    dest = tmp_path / "out1"
    assert _run("-r", str(bad), "-d", str(dest)).returncode == 1 and not dest.exists()
    empty = tmp_path / "empty"; empty.mkdir()
    assert _run("-r", str(empty), "-d", str(tmp_path / "out2")).returncode == 1
    (tmp_path / "b").mkdir()
    half = _release(tmp_path / "b", sig=True, pub=False)
    assert _run("-r", str(half), "-d", str(tmp_path / "out3")).returncode == 1


def test_stage_release_unsigned_warns_and_strict_fails(tmp_path):
    src = _release(tmp_path, sig=False, pub=False)
    ok = _run("-r", str(src), "-d", str(tmp_path / "o1"))
    assert ok.returncode == 0 and "unsigned" in ok.stderr
    assert _run("-r", str(src), "-d", str(tmp_path / "o2"), "-s").returncode == 1


def test_compose_requires_the_release_manifest_in_production(backend):
    env = backend[0]["environment"]
    assert str(env["PULSEAI_REQUIRE_RELEASE_MANIFEST"]) == "1"
    assert "stage-release.sh" in backend[1]
