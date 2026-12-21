#!/usr/bin/env python3
"""Release manifest: generate, check, sign, verify (GAP-10). Integrity and provenance only.

    python scripts/release_manifest.py --check                 # CI: manifest still matches the tree
    python scripts/release_manifest.py --generate              # rewrite release/manifest.json
    python scripts/release_manifest.py --check --verify        # also verify the Ed25519 signature

Actions run in this order: keygen, generate, check, sign, verify. Signing is skipped when an
earlier step failed. Owner-only, on a machine that holds the private key (never inside this repository):

    python scripts/release_manifest.py --keygen --private-key ~/keys/pulseai-release.pem \\
        --public-key release/release_public_key.pem
    python scripts/release_manifest.py --generate --sign --private-key ~/keys/pulseai-release.pem

Signing and key generation call the `openssl` command (3.0 or newer: `pkeyutl -rawin`).
Verification needs no openssl (pure Python); `--openssl` cross-checks with the command.
Output is deterministic: the same tree and commit give byte-identical results, and no
wall-clock time is ever written. See release/README.md and docs/regulatory/change-control.md.

Exit status: 0 all requested actions passed, 1 a check failed, 2 usage or environment error.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
import release as rel  # noqa: E402


class UsageError(Exception):
    pass


def _load(manifest_path: Path) -> dict:
    try:
        return json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise UsageError(f"cannot read manifest {manifest_path}: {exc}") from exc


def _openssl() -> str:
    exe = shutil.which("openssl")
    if not exe:
        raise UsageError("the openssl command is required for this action and was not found")
    return exe


def _run(cmd: list, **kw) -> subprocess.CompletedProcess:
    res = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if res.returncode != 0:
        raise UsageError(f"{' '.join(cmd[:3])} failed: {res.stderr.strip() or res.stdout.strip()}")
    return res


# --------------------------------------------------------------------------- actions

def do_generate(root: Path, manifest_path: Path) -> int:
    try:
        manifest = rel.build_manifest(root)
    except rel.ManifestError as exc:
        print(f"generate: {exc}", file=sys.stderr)
        return 1
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(rel.dump_manifest(manifest), encoding="utf-8", newline="\n")
    sig = Path(str(manifest_path) + ".sig")
    note = ""
    if sig.exists():
        note = f" The old signature {sig.name} no longer matches: sign again (--sign) or delete it."
    print(f"generate: wrote {manifest_path} (manifest id {manifest['content_sha256'][:16]}, "
          f"{len(manifest['content']['files'])} files).{note}")
    return 0


def do_check(root: Path, manifest_path: Path) -> int:
    manifest = _load(manifest_path)
    problems = []
    if manifest.get("schema") != rel.SCHEMA:
        problems.append(f"schema is {manifest.get('schema')!r}, expected {rel.SCHEMA!r}")
    content = manifest.get("content")
    if not isinstance(content, dict):
        problems.append("manifest has no content object")
        content = {}
    elif manifest.get("content_sha256") != rel.manifest_id(content):
        problems.append("content_sha256 does not match the content (manifest edited by hand?)")
    try:
        fresh = rel.build_content(root)
        problems.extend(rel.diff_content(content, fresh))
    except rel.ManifestError as exc:
        problems.append(str(exc))
    if problems:
        print(f"check: FAIL ({manifest_path})", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        print("  If the change is intended, follow docs/regulatory/change-control.md, then run "
              "`python scripts/release_manifest.py --generate`.", file=sys.stderr)
        return 1
    print(f"check: OK manifest id {rel.manifest_id(content)[:16]}, "
          f"{len(content['files'])} files match, algorithm {content['algorithm']['version']}")
    return 0


def do_keygen(private_key: Path, public_key: Path, root: Path) -> int:
    openssl = _openssl()
    priv, pub = private_key.expanduser().resolve(), public_key.expanduser().resolve()
    for guard in {ROOT.resolve(), root.resolve()}:
        if guard == priv or guard in priv.parents:
            raise UsageError(f"refusing to write a private key inside the repository ({guard}); "
                             "keep it offline, e.g. on an encrypted USB stick")
    for p in (priv, pub):
        if p.exists():
            raise UsageError(f"refusing to overwrite {p}")
    priv.parent.mkdir(parents=True, exist_ok=True)
    pub.parent.mkdir(parents=True, exist_ok=True)
    old = os.umask(0o077)
    try:
        _run([openssl, "genpkey", "-algorithm", "ed25519", "-out", str(priv)])
    finally:
        os.umask(old)
    os.chmod(priv, 0o600)
    _run([openssl, "pkey", "-in", str(priv), "-pubout", "-out", str(pub)])
    raw = rel.public_key_from_pem(pub.read_text(encoding="ascii"))
    print(f"keygen: private key {priv} (mode 600, keep OFFLINE and backed up); "
          f"public key {pub} (commit this); key id {rel.key_id(raw)}")
    return 0


def _canonical_to_tmp(manifest: dict, tmp: Path) -> Path:
    f = tmp / "manifest.canonical.json"
    f.write_bytes(rel.canonical_manifest_bytes(manifest))
    return f


def do_sign(manifest_path: Path, private_key: Path) -> int:
    openssl = _openssl()
    manifest = _load(manifest_path)
    priv = private_key.expanduser()
    if not priv.is_file():
        raise UsageError(f"private key not found: {priv}")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        data = _canonical_to_tmp(manifest, tmp)
        sigf = tmp / "sig.bin"
        _run([openssl, "pkeyutl", "-sign", "-rawin", "-inkey", str(priv), "-in", str(data), "-out", str(sigf)])
        sig = sigf.read_bytes()
        pem = _run([openssl, "pkey", "-in", str(priv), "-pubout"]).stdout
    raw = rel.public_key_from_pem(pem)
    if not rel.verify_manifest_signature(manifest, sig, raw):  # self-check before writing
        raise UsageError("internal check failed: the new signature does not verify")
    out = Path(str(manifest_path) + ".sig")
    out.write_text(base64.b64encode(sig).decode("ascii") + "\n", encoding="ascii", newline="\n")
    print(f"sign: wrote {out} (key id {rel.key_id(raw)}). Commit it with the manifest and the public key.")
    return 0


def do_verify(manifest_path: Path, public_key: Path, use_openssl: bool) -> int:
    manifest = _load(manifest_path)
    sig_path = Path(str(manifest_path) + ".sig")
    if not public_key.is_file():
        print(f"verify: FAIL public key not found: {public_key}", file=sys.stderr)
        return 1
    if not sig_path.is_file():
        print(f"verify: FAIL signature file not found: {sig_path}", file=sys.stderr)
        return 1
    try:
        raw = rel.public_key_from_pem(public_key.read_text(encoding="ascii"))
        sig = rel.read_signature(sig_path)
    except (rel.ManifestError, OSError, UnicodeDecodeError) as exc:
        print(f"verify: FAIL {exc}", file=sys.stderr)
        return 1
    if use_openssl:
        openssl = _openssl()
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            data = _canonical_to_tmp(manifest, tmp)
            sigf = tmp / "sig.bin"
            sigf.write_bytes(sig)
            res = subprocess.run([openssl, "pkeyutl", "-verify", "-rawin", "-pubin", "-inkey", str(public_key),
                                  "-in", str(data), "-sigfile", str(sigf)], capture_output=True, text=True)
        ok = res.returncode == 0
        how = "openssl"
    else:
        ok = rel.verify_manifest_signature(manifest, sig, raw)
        how = "pure-python"
    if not ok:
        print(f"verify: FAIL signature does not match the manifest and key {rel.key_id(raw)} ({how})", file=sys.stderr)
        return 1
    print(f"verify: OK signature valid for key id {rel.key_id(raw)} ({how}). "
          "This shows the manifest was signed by the holder of that key; it is not a regulator's certificate.")
    return 0


# --------------------------------------------------------------------------- main

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="fail if the manifest does not match the tree")
    ap.add_argument("--generate", action="store_true", help="(re)write the manifest from the tree")
    ap.add_argument("--keygen", action="store_true", help="make an Ed25519 key pair with openssl")
    ap.add_argument("--sign", action="store_true", help="sign the manifest with --private-key (openssl)")
    ap.add_argument("--verify", action="store_true", help="verify the signature with --public-key")
    ap.add_argument("--openssl", action="store_true", help="with --verify: use the openssl command instead of the built-in verifier")
    ap.add_argument("--root", type=Path, default=ROOT, help="tree to hash (default: this repository)")
    ap.add_argument("--manifest", type=Path, help="manifest file (default: <root>/release/manifest.json)")
    ap.add_argument("--private-key", type=Path, help="Ed25519 private key PEM (offline, outside the repository)")
    ap.add_argument("--public-key", type=Path, help="Ed25519 public key PEM (default: release_public_key.pem beside the manifest)")
    args = ap.parse_args(argv)
    if not (args.check or args.generate or args.keygen or args.sign or args.verify):
        ap.print_usage(sys.stderr)
        print("choose at least one of --check --generate --keygen --sign --verify", file=sys.stderr)
        return 2

    root = args.root.resolve()
    manifest_path = (args.manifest or root / "release" / "manifest.json").resolve()
    public_key = args.public_key or manifest_path.parent / rel.PUBKEY_NAME
    status = 0
    try:
        if args.keygen:
            if not (args.private_key and args.public_key):
                raise UsageError("--keygen needs --private-key and --public-key")
            status |= do_keygen(args.private_key, args.public_key, root)
        if args.generate:
            status |= do_generate(root, manifest_path)
        if args.check:
            status |= do_check(root, manifest_path)
        if args.sign:
            if not args.private_key:
                raise UsageError("--sign needs --private-key")
            if status:
                print("sign: skipped because an earlier step failed (never sign a manifest that does not match the tree)",
                      file=sys.stderr)
            else:
                status |= do_sign(manifest_path, args.private_key)
        if args.verify:
            status |= do_verify(manifest_path, public_key, args.openssl)
    except UsageError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 1 if status else 0


if __name__ == "__main__":
    sys.exit(main())
