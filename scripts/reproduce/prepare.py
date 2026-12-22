#!/usr/bin/env python3
"""Helpers for scripts/reproduce/run_all.sh. Standard library only; does not touch the repository.

    prepare.py data --dest DIR     download, hash-check and extract MIT-BIH and CinC 2017 (ODC-By 1.0)
    prepare.py env  --repo DIR [--git DIR] --out FILE
                                   write the run environment (git commit, params hash, library versions)

`data` verifies every download against expected_archives.json. PhysioNet may rebuild a zip without
changing its contents, so an archive-hash mismatch is only a warning when the extracted files still
match: MIT-BIH is checked against PhysioNet's own SHA256SUMS.txt (704 files); CinC 2017 publishes no
checksum file, so its extracted files are checked against a content manifest hash measured on
2026-12-21 (sha256 over sorted "relative-path<TAB>file-sha256" lines).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXPECTED = HERE / "expected_archives.json"
MITDB_SUMS_URL = "https://physionet.org/files/mitdb/1.0.0/SHA256SUMS.txt"
UA = {"User-Agent": "pulseai-reproduce/1"}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch(url: str, dest: Path, attempts: int = 4) -> None:
    """Download with retries: PhysioNet answers an occasional 502 that a retry clears."""
    tmp = dest.with_suffix(dest.suffix + ".part")
    for i in range(1, attempts + 1):
        print(f"downloading {url} (attempt {i}/{attempts})")
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=600) as resp, open(tmp, "wb") as out:
                shutil.copyfileobj(resp, out, 1 << 20)
            tmp.replace(dest)
            return
        except OSError as exc:  # URLError and HTTPError are OSError subclasses
            print(f"  failed: {exc}")
            if i == attempts:
                raise SystemExit(f"could not download {url}")
            time.sleep(3 * i)


def safe_extract(zpath: Path, dest: Path) -> None:
    root = dest.resolve()
    with zipfile.ZipFile(zpath) as zf:
        for name in zf.namelist():  # refuse path traversal
            if not (dest / name).resolve().is_relative_to(root):
                raise SystemExit(f"unsafe path in archive {zpath.name}: {name}")
        zf.extractall(dest)


def content_manifest_sha256(folder: Path) -> tuple:
    lines = [f"{p.relative_to(folder).as_posix()}\t{sha256_file(p)}" for p in sorted(folder.rglob("*")) if p.is_file()]
    return hashlib.sha256("\n".join(lines).encode()).hexdigest(), len(lines)


def cmd_data(args) -> int:
    dest = Path(args.dest)
    dl, ex = dest / "dl", dest / "extracted"
    dl.mkdir(parents=True, exist_ok=True)
    ex.mkdir(exist_ok=True)
    expected = json.loads(EXPECTED.read_text())
    manifest = {"archives": {}, "note": "sizes and sha256 as downloaded on this machine"}
    failures = 0
    for key, spec in expected.items():
        zpath = dl / spec["file"]
        if not zpath.is_file():
            fetch(spec["url"], zpath)
        size, digest = zpath.stat().st_size, sha256_file(zpath)
        size_ok, hash_ok = size == spec["bytes"], digest == spec["sha256"]
        print(f"{spec['file']}: {size} bytes, sha256 {digest}  [size {'ok' if size_ok else 'DIFFERS'}, hash {'ok' if hash_ok else 'DIFFERS'}]")
        manifest["archives"][spec["file"]] = {"bytes": size, "sha256": digest, "url": spec["url"]}
        target = ex / key
        if not target.is_dir():
            tmp = ex / (key + ".tmp")
            shutil.rmtree(tmp, ignore_errors=True)
            safe_extract(zpath, tmp)
            tmp.rename(target)
        folder = target / spec["root"]
        if key == "mitdb":
            sums = dl / "SHA256SUMS-mitdb.txt"
            if not sums.is_file():
                fetch(MITDB_SUMS_URL, sums)
            bad = 0
            entries = [ln.split(None, 1) for ln in sums.read_text().splitlines() if ln.strip()]
            for want, rel in entries:
                p = folder / rel.strip().lstrip("*")
                if not p.is_file() or sha256_file(p) != want:
                    bad += 1
            print(f"  MIT-BIH member files vs PhysioNet SHA256SUMS.txt: {len(entries) - bad}/{len(entries)} match")
            manifest["archives"][spec["file"]]["members_checked"] = len(entries)
            manifest["archives"][spec["file"]]["members_matching"] = len(entries) - bad
            failures += bad > 0
        else:
            digest_c, n = content_manifest_sha256(folder)
            ok = digest_c == spec["content_manifest_sha256"]
            print(f"  CinC 2017 content manifest ({n} files): {digest_c}  [{'ok' if ok else 'DIFFERS'}]")
            manifest["archives"][spec["file"]].update(content_manifest_sha256=digest_c, files=n)
            failures += not ok
        if not hash_ok:
            print("  WARNING: archive hash differs from the one this evidence was measured with"
                  + ("; extracted contents still match" if not failures else "; extracted contents ALSO differ"))
    (dest / "data_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"MITDB_DIR={ex / 'mitdb' / expected['mitdb']['root']}")
    print(f"CINC_DIR={ex / 'cinc2017' / expected['cinc2017']['root']}")
    if failures:
        print("DATA MISMATCH: the downloaded data is not the data the committed reports were checked against", file=sys.stderr)
    return 1 if failures else 0


def _git(repo: Path, *a) -> str:
    try:
        return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


def _cpu() -> str:
    try:
        for line in open("/proc/cpuinfo"):
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "unknown"


def _mem_gb() -> float | None:
    try:
        for line in open("/proc/meminfo"):
            if line.startswith("MemTotal"):
                return round(int(line.split()[1]) / 1048576, 1)
    except OSError:
        pass
    return None


def _version(mod: str) -> str:
    try:
        return __import__(mod).__version__
    except Exception as exc:  # noqa: BLE001 - report, never fail the run
        return f"not importable ({exc.__class__.__name__})"


def cmd_env(args) -> int:
    repo = Path(args.repo)  # files to hash (the snapshot the evaluations ran from)
    git = Path(args.git or args.repo)  # checkout the snapshot was taken from
    commit = _git(git, "rev-parse", "HEAD")
    info = {
        "git_commit": commit or None,
        "git_dirty_in_backend_or_scripts": bool(_git(git, "status", "--porcelain", "--", "backend", "scripts")) if commit else None,
        "params_sha256": sha256_file(repo / "backend" / "rhythm_params.json"),
        "rhythm_py_sha256": sha256_file(repo / "backend" / "rhythm.py"),
        "qrs_eval_sha256": sha256_file(repo / "scripts" / "qrs_eval_mitdb.py"),
        "rhythm_fit_eval_sha256": sha256_file(repo / "scripts" / "rhythm_fit_eval.py"),
        "python": sys.version.split()[0],
        "numpy": _version("numpy"),
        "scipy": _version("scipy"),
        "wfdb": _version("wfdb"),
        "platform": platform.platform(),
        "cpu": _cpu(),
        "cpu_count": os.cpu_count(),
        "mem_gb": _mem_gb(),
    }
    Path(args.out).write_text(json.dumps(info, indent=2) + "\n")
    print(json.dumps(info, indent=2))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("data")
    d.add_argument("--dest", required=True)
    e = sub.add_parser("env")
    e.add_argument("--repo", required=True)
    e.add_argument("--git", help="git checkout to read the commit from (default: --repo)")
    e.add_argument("--out", required=True)
    args = ap.parse_args()
    return cmd_data(args) if args.cmd == "data" else cmd_env(args)


if __name__ == "__main__":
    sys.exit(main())
