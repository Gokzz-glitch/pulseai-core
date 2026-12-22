"""Startup and /health behaviour of the release check (backend/release.py)."""
import json
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main
import release as rel
from release_testlib import ROOT, copy_tree, run_script

needs_openssl = pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl command not available")
PARAMS = "backend/rhythm_params.json"
NO_LIVE = dict(overrides={}, live_algorithm_version=None)  # judge the given tree, not the running process


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for var in ("PULSEAI_REQUIRE_RELEASE_MANIFEST", "PULSEAI_RELEASE_MANIFEST_PATH",
                "PULSEAI_RELEASE_PUBKEY_PATH", "PULSEAI_REQUIRE_RELEASE_SIGNATURE"):
        monkeypatch.delenv(var, raising=False)
    rel.reset_cache()
    yield
    rel.reset_cache()


def installed_tree(tmp_path):
    """A repo-shaped tree with a manifest freshly generated from it (independent of later repo edits)."""
    root = copy_tree(tmp_path / "repo")
    assert run_script("--generate", "--root", root).returncode == 0
    return root


def check(root, **kw):
    return rel.check_release(repo_root=root, backend_dir=root / "backend", environ={}, **kw)


def tamper(path: Path):
    path.write_bytes(path.read_bytes() + b" ")


# ---- check_release

def test_clean_tree_verifies_integrity_only_without_a_key(tmp_path):
    st = check(installed_tree(tmp_path))
    assert st["verified"] is True and st["manifest_present"] is True
    assert st["signature"] == "not_configured"
    assert st["files_checked"] == 3 and st["files_not_checked"] == 5
    assert st["problems"] == []


def test_the_committed_manifest_verifies_the_files_the_backend_really_loads():
    rel.reset_cache()
    st = rel.status(refresh=True)
    assert st["verified"] is True, st["problems"]
    assert st["algorithm_version"] == "pulseai-rhythm-1.0.0"


def test_changed_parameter_file_is_a_mismatch(tmp_path):
    root = installed_tree(tmp_path)
    tamper(root / PARAMS)
    st = check(root)
    assert st["verified"] is False and st["mismatched"] == [PARAMS]


def test_changed_algorithm_source_is_a_mismatch(tmp_path):
    root = installed_tree(tmp_path)
    tamper(root / "backend" / "rhythm.py")
    st = check(root)
    assert st["verified"] is False and st["mismatched"] == ["backend/rhythm.py"]


def test_missing_runtime_file_is_reported_not_raised(tmp_path):
    root = installed_tree(tmp_path)
    (root / PARAMS).unlink()  # rhythm.py would silently fall back to built-in defaults here
    st = check(root)
    assert st["verified"] is False and st["missing"] == [PARAMS]


def test_the_params_file_actually_loaded_is_the_one_hashed(tmp_path):
    """PULSEAI_RHYTHM_PARAMS can point rhythm.py at another file: that file is what gets hashed."""
    root = installed_tree(tmp_path)
    other = tmp_path / "other_params.json"
    other.write_text(json.dumps(dict(json.loads((root / PARAMS).read_text()), thresholds={"af": 0.1, "regular": 0.1})))
    st = check(root, overrides={PARAMS: other})
    assert st["verified"] is False and st["mismatched"] == [PARAMS]
    assert check(root, overrides={PARAMS: root / PARAMS})["verified"] is True


def test_algorithm_version_in_memory_must_match_the_manifest(tmp_path):
    root = installed_tree(tmp_path)
    st = check(root, live_algorithm_version="pulseai-rhythm-9.9.9")
    assert st["verified"] is False and "differs from the manifest" in st["problems"][0]
    assert check(root, live_algorithm_version="pulseai-rhythm-1.0.0")["verified"] is True


def test_docker_layout_checks_runtime_files_and_skips_the_rest(tmp_path):
    """The backend image holds only backend/ (build context ./backend); the manifest sits in release_data/."""
    repo = installed_tree(tmp_path)
    app = tmp_path / "app"
    shutil.copytree(repo / "backend", app)
    (app / "release_data").mkdir()
    shutil.copyfile(repo / "release" / "manifest.json", app / "release_data" / "manifest.json")
    st = rel.check_release(repo_root=tmp_path / "nowhere", backend_dir=app, environ={})
    assert st["verified"] is True and st["files_checked"] == 3 and st["files_not_checked"] == 5
    tamper(app / "rhythm_params.json")
    assert rel.check_release(repo_root=tmp_path / "nowhere", backend_dir=app, environ={})["mismatched"] == [PARAMS]


def test_missing_manifest(tmp_path):
    st = rel.check_release(repo_root=tmp_path, backend_dir=tmp_path, environ={})
    assert st["manifest_present"] is False and st["verified"] is False
    st = rel.check_release(environ={"PULSEAI_RELEASE_MANIFEST_PATH": str(tmp_path / "gone.json")})
    assert st["manifest_present"] is False and st["verified"] is False


@pytest.mark.parametrize("payload", [
    "not json at all",
    "[]",
    '{"schema": "other/9", "content": {"algorithm": {"version": "x"}, "files": {}}}',
    '{"schema": "pulseai-release-manifest/1"}',
    '{"schema": "pulseai-release-manifest/1", "content": {"algorithm": {"version": "x"}, "files": []}}',
])
def test_malformed_manifest_never_raises(tmp_path, payload):
    bad = tmp_path / "manifest.json"
    bad.write_text(payload)
    st = rel.check_release(manifest_path=bad, repo_root=tmp_path, backend_dir=tmp_path, environ={})
    assert st["manifest_present"] is True and st["verified"] is False and st["problems"]


def test_manifest_with_traversal_path_is_refused(tmp_path):
    root = installed_tree(tmp_path)
    path = root / "release" / "manifest.json"
    m = json.loads(path.read_text())
    m["content"]["files"]["../../etc/passwd"] = {"role": "algorithm", "sha256": "0" * 64}
    m["content_sha256"] = rel.manifest_id(m["content"])
    path.write_text(json.dumps(m))
    st = check(root)
    assert st["verified"] is False and any("unsafe" in p for p in st["problems"])


def test_manifest_edited_without_content_hash_is_refused(tmp_path):
    root = installed_tree(tmp_path)
    path = root / "release" / "manifest.json"
    m = json.loads(path.read_text())
    m["content"]["files"][PARAMS]["sha256"] = rel.file_sha256(root / PARAMS)  # unchanged value ...
    m["content"]["algorithm"]["version"] = "pulseai-rhythm-1.0.0"
    m["content"]["files"]["backend/rhythm.py"]["role"] = "evidence"  # ... but a role was changed
    path.write_text(json.dumps(m))
    assert any("content_sha256" in p for p in check(root)["problems"])


# ---- signature states (signing needs openssl; the verifier itself does not)

def _signed_tree(tmp_path):
    root = installed_tree(tmp_path)
    priv = tmp_path / "keys" / "k.pem"
    pub = root / "release" / rel.PUBKEY_NAME
    assert run_script("--keygen", "--private-key", priv, "--public-key", pub).returncode == 0
    assert run_script("--sign", "--root", root, "--private-key", priv).returncode == 0
    return root


@needs_openssl
def test_signed_manifest_reports_valid(tmp_path):
    root = _signed_tree(tmp_path)
    st = check(root)
    assert st["verified"] is True and st["signature"] == "valid" and len(st["key_id"]) == 16


@needs_openssl
def test_signature_breaks_when_the_manifest_is_edited_even_if_hashes_still_match(tmp_path):
    root = _signed_tree(tmp_path)
    path = root / "release" / "manifest.json"
    m = json.loads(path.read_text())
    m["build"]["git_commit"] = "2" * 40  # unsigned-looking metadata, but it is inside the signed bytes
    path.write_text(json.dumps(m))
    st = check(root)
    assert st["signature"] == "invalid" and st["verified"] is False


@needs_openssl
def test_public_key_without_signature_is_a_failure_not_a_silent_downgrade(tmp_path):
    root = _signed_tree(tmp_path)
    (root / "release" / "manifest.json.sig").unlink()
    st = check(root)
    assert st["signature"] == "missing" and st["verified"] is False


@needs_openssl
def test_a_key_that_signed_something_else_is_rejected(tmp_path):
    root = _signed_tree(tmp_path)
    other_priv, other_pub = tmp_path / "k2.pem", tmp_path / "p2.pem"
    assert run_script("--keygen", "--private-key", other_priv, "--public-key", other_pub).returncode == 0
    st = check(root, pubkey_path=other_pub)
    assert st["signature"] == "invalid" and st["verified"] is False


def test_require_signature_without_a_key_fails_and_configured_missing_key_fails(tmp_path):
    root = installed_tree(tmp_path)
    st = check(root, require_signature=True)
    assert st["verified"] is False and "valid signature is required" in " ".join(st["problems"])
    st = rel.check_release(repo_root=root, backend_dir=root / "backend",
                          environ={"PULSEAI_RELEASE_PUBKEY_PATH": str(tmp_path / "nokey.pem")})
    assert st["verified"] is False and any("does not exist" in p for p in st["problems"])


# ---- startup gate

def test_production_refuses_a_tampered_release_by_default(tmp_path):
    root = installed_tree(tmp_path)
    tamper(root / PARAMS)
    with pytest.raises(rel.ReleaseIntegrityError, match="rhythm_params.json"):
        rel.startup_check("production", environ={}, repo_root=root, backend_dir=root / "backend", **NO_LIVE)


def test_production_refuses_a_missing_manifest_by_default(tmp_path):
    with pytest.raises(rel.ReleaseIntegrityError, match="manifest not found"):
        rel.startup_check("production", environ={}, repo_root=tmp_path, backend_dir=tmp_path, **NO_LIVE)


def test_production_with_a_good_release_starts(tmp_path):
    root = installed_tree(tmp_path)
    assert rel.startup_check("production", environ={}, repo_root=root, backend_dir=root / "backend", **NO_LIVE)["verified"]


def test_development_warns_but_starts(tmp_path, caplog):
    root = installed_tree(tmp_path)
    tamper(root / PARAMS)
    with caplog.at_level(logging.WARNING, logger="release"):
        st = rel.startup_check("development", environ={}, repo_root=root, backend_dir=root / "backend", **NO_LIVE)
    assert st["verified"] is False
    assert any("did not pass" in r.message for r in caplog.records)


def test_requirement_can_be_switched_both_ways(tmp_path, caplog):
    root = installed_tree(tmp_path)
    tamper(root / PARAMS)
    kw = dict(repo_root=root, backend_dir=root / "backend", **NO_LIVE)
    with pytest.raises(rel.ReleaseIntegrityError):
        rel.startup_check("development", environ={"PULSEAI_REQUIRE_RELEASE_MANIFEST": "1"}, **kw)
    with caplog.at_level(logging.ERROR, logger="release"):
        st = rel.startup_check("production", environ={"PULSEAI_REQUIRE_RELEASE_MANIFEST": "0"}, **kw)
    assert st["verified"] is False  # the override is loud, and /health keeps saying verified: false
    assert any("FAILED" in r.message for r in caplog.records)


def test_startup_event_in_production_stops_on_a_mismatched_release(tmp_path, monkeypatch):
    root = installed_tree(tmp_path)
    tamper(root / PARAMS)  # manifest was generated before this edit, so the params file in force no longer matches
    monkeypatch.setenv("PULSEAI_RELEASE_MANIFEST_PATH", str(root / "release" / "manifest.json"))
    monkeypatch.setattr(main, "DEPLOYMENT_ENV", "production")
    monkeypatch.setattr(main, "_startup_safety_checks", lambda: None)  # other checks are not under test
    monkeypatch.setattr(main.manager, "_loop", None)  # startup sets it; restored on teardown
    monkeypatch.setattr(main.rhythm, "_PARAMS_PATH", root / PARAMS)  # the file rhythm.py "loaded"
    with pytest.raises(rel.ReleaseIntegrityError, match="rhythm_params.json"):
        with TestClient(main.app):
            pass


# ---- /health

def test_health_exposes_the_release_block_and_no_paths():
    client = TestClient(main.app)
    for url in ("/health", "/api/health"):
        body = client.get(url).json()
        block = body["release"]
        assert set(block) == {"algorithm_version", "manifest_present", "verified", "signature", "manifest_id", "key_id"}
        assert block["algorithm_version"] == main.rhythm.ALGORITHM_VERSION == body["algorithm"]
        assert block["manifest_present"] is True and block["verified"] is True
        assert str(ROOT) not in json.dumps(block) and "manifest.json" not in json.dumps(block)


def test_health_reports_unverified_when_the_loaded_params_differ(tmp_path, monkeypatch):
    root = installed_tree(tmp_path)
    tamper(root / PARAMS)
    monkeypatch.setenv("PULSEAI_RELEASE_MANIFEST_PATH", str(root / "release" / "manifest.json"))
    monkeypatch.setattr(main.rhythm, "_PARAMS_PATH", root / PARAMS)
    rel.reset_cache()
    block = TestClient(main.app).get("/health").json()["release"]
    assert block["manifest_present"] is True and block["verified"] is False


def test_health_is_computed_once_not_per_request(monkeypatch):
    calls = []
    real = rel.check_release
    monkeypatch.setattr(rel, "check_release", lambda *a, **k: calls.append(1) or real(*a, **k))
    rel.reset_cache()
    client = TestClient(main.app)
    for _ in range(3):
        client.get("/health")
    assert len(calls) == 1


def test_importing_release_does_not_clash_with_a_release_directory():
    """backend/release.py and a Docker-layout release_data/ or a repo-root release/ folder must not shadow each other."""
    import importlib
    assert Path(importlib.import_module("release").__file__).name == "release.py"
    assert (ROOT / "release").is_dir()  # the repo-root folder is not on sys.path, so no namespace-package clash


def test_blank_path_settings_mean_not_set(tmp_path):
    """`PULSEAI_RHYTHM_PARAMS=` (a blank line of .env.example) must select the shipped file, not "."."""
    code = "import main; print(main.rhythm._PARAMS_PATH.name, main.replay.PACK_PATH.name)"
    env = {**os.environ, "PULSEAI_RHYTHM_PARAMS": "", "PULSEAI_REPLAY_PACK": " ", "PYTHONPATH": str(ROOT / "backend"),
           "PULSEAI_AUDIT_LOG_PATH": str(tmp_path / "audit.log"), "PULSEAI_CONSENT_LEDGER_PATH": str(tmp_path / "c.jsonl")}
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, cwd=tmp_path, timeout=120)
    assert r.returncode == 0, r.stderr[-800:]
    assert r.stdout.split()[-2:] == ["rhythm_params.json", "cinc2017-replay-pack.json"]
