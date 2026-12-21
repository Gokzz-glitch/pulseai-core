"""Ed25519 verification (pure Python, used at startup) against RFC 8032 vectors, a committed
throw-away-key fixture and the openssl command (used to sign). No private key is in the repo."""
import base64
import json
import shutil
import stat

import pytest

import release as rel
from release_testlib import FIXTURES, ROOT, run_script

# RFC 8032 section 7.1, TEST 1 (empty message) and TEST 2 (one byte). TEST 2's signature was also
# reproduced with `openssl pkeyutl -sign -rawin` when this file was written.
RFC8032 = [
    ("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a", b"",
     "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"),
    ("3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c", b"\x72",
     "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"),
]
needs_openssl = pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl command not available")


@pytest.mark.parametrize("pk,msg,sig", RFC8032)
def test_rfc8032_vectors_verify(pk, msg, sig):
    assert rel.ed25519_verify(bytes.fromhex(pk), bytes.fromhex(sig), msg)


@pytest.mark.parametrize("pk,msg,sig", RFC8032)
def test_any_change_to_message_signature_or_key_is_rejected(pk, msg, sig):
    pk_b, sig_b = bytes.fromhex(pk), bytes.fromhex(sig)
    assert not rel.ed25519_verify(pk_b, sig_b, msg + b"\x00")
    for i in (0, 31, 32, 63):  # R half and S half
        bad = bytearray(sig_b)
        bad[i] ^= 0x01
        assert not rel.ed25519_verify(pk_b, bytes(bad), msg)
    bad_pk = bytearray(pk_b)
    bad_pk[5] ^= 0x01
    assert not rel.ed25519_verify(bytes(bad_pk), sig_b, msg)


def test_signature_malleability_and_bad_lengths_are_rejected():
    pk, msg, sig = (bytes.fromhex(RFC8032[1][0]), RFC8032[1][1], bytes.fromhex(RFC8032[1][2]))
    s = int.from_bytes(sig[32:], "little")
    malleated = sig[:32] + (s + rel._L).to_bytes(32, "little")  # same point equation, non-canonical S
    assert not rel.ed25519_verify(pk, malleated, msg)
    assert not rel.ed25519_verify(pk, sig[:63], msg)
    assert not rel.ed25519_verify(pk[:31], sig, msg)
    assert not rel.ed25519_verify(b"\x00" * 32, b"\x00" * 64, msg)


def test_public_key_pem_parsing():
    raw = rel.public_key_from_pem((FIXTURES / "release_public_key.pem").read_text())
    assert len(raw) == 32 and len(rel.key_id(raw)) == 16
    with pytest.raises(rel.ManifestError):
        rel.public_key_from_pem("-----BEGIN PUBLIC KEY-----\nAAAA\n-----END PUBLIC KEY-----\n")
    with pytest.raises(rel.ManifestError):
        rel.public_key_from_pem("not a pem !!!")
    rsa_like = base64.b64encode(b"\x30\x82" + b"\x00" * 42).decode()  # right length, wrong algorithm prefix
    with pytest.raises(rel.ManifestError):
        rel.public_key_from_pem(f"-----BEGIN PUBLIC KEY-----\n{rsa_like}\n-----END PUBLIC KEY-----\n")


def test_signature_file_must_be_64_bytes_of_base64(tmp_path):
    bad = tmp_path / "x.sig"
    bad.write_text(base64.b64encode(b"\x00" * 10).decode())
    with pytest.raises(rel.ManifestError):
        rel.read_signature(bad)
    bad.write_text("%%%not-base64%%%")
    with pytest.raises(rel.ManifestError):
        rel.read_signature(bad)


# ---- the committed fixture: manifest signed once with a throw-away key whose private half was destroyed

def _fixture():
    manifest = json.loads((FIXTURES / "manifest.json").read_text())
    sig = rel.read_signature(FIXTURES / "manifest.json.sig")
    key = rel.public_key_from_pem((FIXTURES / "release_public_key.pem").read_text())
    return manifest, sig, key


def test_fixture_signature_verifies_without_openssl():
    manifest, sig, key = _fixture()
    assert rel.verify_manifest_signature(manifest, sig, key)


def test_fixture_signature_covers_content_and_build_parts():
    manifest, sig, key = _fixture()
    for mutate in (lambda m: m["content"]["files"]["backend/rhythm_params.json"].update(sha256="0" * 64),
                   lambda m: m["build"].update(git_commit="0" * 40),
                   lambda m: m["content"]["algorithm"].update(version="pulseai-rhythm-9.9.9")):
        tampered = json.loads(json.dumps(manifest))
        mutate(tampered)
        assert not rel.verify_manifest_signature(tampered, sig, key)


def test_signature_does_not_depend_on_json_formatting():
    manifest, sig, key = _fixture()
    reparsed = json.loads(json.dumps(manifest, indent=7, sort_keys=False))
    assert rel.verify_manifest_signature(reparsed, sig, key)


def test_cli_verify_fixture_ok_and_tampered_fails(tmp_path):
    ok = run_script("--verify", "--manifest", FIXTURES / "manifest.json")
    assert ok.returncode == 0, ok.stderr
    assert "not a regulator's certificate" in ok.stdout
    for name in ("manifest.json", "manifest.json.sig", "release_public_key.pem"):
        shutil.copyfile(FIXTURES / name, tmp_path / name)
    m = json.loads((tmp_path / "manifest.json").read_text())
    m["content"]["files"]["backend/rhythm.py"]["sha256"] = "0" * 64
    (tmp_path / "manifest.json").write_text(json.dumps(m))
    bad = run_script("--verify", "--manifest", tmp_path / "manifest.json")
    assert bad.returncode == 1 and "does not match" in bad.stderr


def test_no_private_key_is_committed():
    for path in ROOT.joinpath("release").rglob("*"):
        if path.is_file():
            assert "PRIVATE KEY" not in path.read_text(errors="ignore"), path
    for path in FIXTURES.rglob("*"):
        if path.is_file():
            assert "PRIVATE KEY" not in path.read_text(errors="ignore"), path


# ---- key generation, signing and verification through the openssl command

@needs_openssl
def test_keygen_sign_verify_roundtrip_and_cross_check(tmp_path):
    priv, pub = tmp_path / "keys" / "owner.pem", tmp_path / "release_public_key.pem"
    shutil.copyfile(ROOT / "release" / "manifest.json", tmp_path / "manifest.json")
    res = run_script("--keygen", "--private-key", priv, "--public-key", pub)
    assert res.returncode == 0, res.stderr
    assert stat.S_IMODE(priv.stat().st_mode) == 0o600
    assert "BEGIN PRIVATE KEY" in priv.read_text() and "PRIVATE" not in pub.read_text()

    manifest = tmp_path / "manifest.json"
    assert run_script("--sign", "--manifest", manifest, "--private-key", priv).returncode == 0
    first = (tmp_path / "manifest.json.sig").read_text()
    assert run_script("--sign", "--manifest", manifest, "--private-key", priv).returncode == 0
    assert (tmp_path / "manifest.json.sig").read_text() == first  # Ed25519 signatures are deterministic

    assert run_script("--verify", "--manifest", manifest).returncode == 0
    assert run_script("--verify", "--openssl", "--manifest", manifest).returncode == 0

    data = json.loads(manifest.read_text())
    data["build"]["git_commit"] = "1" * 40
    manifest.write_text(json.dumps(data))
    for extra in ([], ["--openssl"]):
        res = run_script("--verify", *extra, "--manifest", manifest)
        assert res.returncode == 1, extra


@needs_openssl
def test_keygen_refuses_repo_paths_and_overwrite(tmp_path):
    inside = ROOT / "release" / "should-never-exist.pem"
    res = run_script("--keygen", "--private-key", inside, "--public-key", tmp_path / "p.pem")
    assert res.returncode == 2 and "inside the repository" in res.stderr
    assert not inside.exists()
    existing = tmp_path / "k.pem"
    existing.write_text("x")
    res = run_script("--keygen", "--private-key", existing, "--public-key", tmp_path / "p.pem")
    assert res.returncode == 2 and "refusing to overwrite" in res.stderr
    assert existing.read_text() == "x"


@needs_openssl
def test_verifier_agrees_with_openssl_on_fresh_keys(tmp_path):
    """Sign a few messages with openssl, check the pure-Python verifier accepts exactly those."""
    import subprocess
    priv, pub = tmp_path / "k.pem", tmp_path / "p.pem"
    assert run_script("--keygen", "--private-key", priv, "--public-key", pub).returncode == 0
    raw = rel.public_key_from_pem(pub.read_text())
    for i, msg in enumerate([b"a", b"x" * 1000, bytes(range(256))]):
        f = tmp_path / f"m{i}"
        f.write_bytes(msg)
        sig = subprocess.run(["openssl", "pkeyutl", "-sign", "-rawin", "-inkey", str(priv), "-in", str(f)],
                             capture_output=True, check=True).stdout
        assert rel.ed25519_verify(raw, sig, msg)
        assert not rel.ed25519_verify(raw, sig, msg + b"!")


@needs_openssl
def test_sign_is_skipped_when_the_manifest_does_not_match_the_tree(tmp_path):
    from release_testlib import copy_tree
    root = copy_tree(tmp_path / "repo")
    priv, pub = tmp_path / "k.pem", tmp_path / "p.pem"
    assert run_script("--keygen", "--private-key", priv, "--public-key", pub).returncode == 0
    with open(root / "backend" / "rhythm_params.json", "ab") as fh:
        fh.write(b" ")
    res = run_script("--check", "--sign", "--root", root, "--private-key", priv)
    assert res.returncode == 1 and "sign: skipped" in res.stderr
    assert not (root / "release" / "manifest.json.sig").exists()
