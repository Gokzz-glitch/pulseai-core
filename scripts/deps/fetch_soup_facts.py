#!/usr/bin/env python3
"""Fetch package facts for the SOUP register (stdlib only; needs network to pypi.org / registry.npmjs.org).

Reads the pinned names/versions from backend/requirements.lock and requirements-ci.lock and the direct
npm dependencies from frontend/package-lock.json and frontend_runtime/package-lock.json, then writes
scripts/deps/soup_facts.json: declared licence, release date of the pinned version, latest version and
its date. The register generator (render_soup_register.py) reads that snapshot, so the register can be
rebuilt offline and the facts it quotes are the ones captured on the snapshot date.

Usage: python scripts/deps/fetch_soup_facts.py [--out scripts/deps/soup_facts.json]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LOCKS = ["backend/requirements.lock", "requirements-ci.lock"]
NPM_LOCKS = {"frontend": "frontend/package-lock.json", "frontend_runtime": "frontend_runtime/package-lock.json"}
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)", re.M)


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def pinned(lock: Path) -> dict[str, str]:
    return {norm(m.group(1)): m.group(2) for m in PIN.finditer(lock.read_text(encoding="utf-8"))}


def get_json(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "supply-chain-facts/1.0"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except (urllib.error.URLError, TimeoutError):
            if attempt == 2:
                return None
    return None


def licence_from_pypi(info: dict) -> str:
    expr = (info.get("license_expression") or "").strip()
    if expr:
        return expr
    cls = [c.split("::")[-1].strip() for c in info.get("classifiers", []) if c.startswith("License ::")]
    cls = [c for c in cls if c and c != "OSI Approved"]
    if cls:
        return " / ".join(cls)
    lic = (info.get("license") or "").strip().splitlines()
    return lic[0][:80] if lic else "UNKNOWN (no licence metadata)"


def pypi_facts(item: tuple[str, str]) -> tuple[str, dict]:
    name, version = item
    one = get_json(f"https://pypi.org/pypi/{name}/{version}/json")
    allv = get_json(f"https://pypi.org/pypi/{name}/json")
    out: dict = {"version": version}
    if one:
        info = one["info"]
        out["summary"] = (info.get("summary") or "").strip()
        out["licence"] = licence_from_pypi(info)
        out["requires_python"] = info.get("requires_python") or ""
        files = one.get("urls") or []
        out["released"] = min((f["upload_time"][:10] for f in files), default="")
        out["yanked"] = any(f.get("yanked") for f in files)
    if allv:
        latest = allv["info"]["version"]
        out["latest"] = latest
        lf = allv["releases"].get(latest) or []
        out["latest_released"] = min((f["upload_time"][:10] for f in lf), default="")
        out["latest_requires_python"] = allv["info"].get("requires_python") or ""
    out["fetched_ok"] = bool(one and allv)
    return name, out


def npm_direct(lock_path: Path) -> list[tuple[str, str, str, bool]]:
    data = json.loads(lock_path.read_text(encoding="utf-8"))
    root = data["packages"][""]
    rows = []
    for section, dev in (("dependencies", False), ("devDependencies", True)):
        for name in sorted(root.get(section, {})):
            node = data["packages"].get(f"node_modules/{name}", {})
            rows.append((name, node.get("version", "?"), node.get("license", "UNKNOWN"), dev))
    return rows


def npm_facts(item: tuple[str, str]) -> tuple[str, dict]:
    name, version = item
    doc = get_json(f"https://registry.npmjs.org/{name.replace('/', '%2F')}")
    out: dict = {"version": version, "fetched_ok": bool(doc)}
    if doc:
        times = doc.get("time", {})
        out["released"] = times.get(version, "")[:10]
        latest = doc.get("dist-tags", {}).get("latest", "")
        out["latest"] = latest
        out["latest_released"] = times.get(latest, "")[:10]
        out["deprecated"] = bool(doc.get("versions", {}).get(version, {}).get("deprecated"))
    return name, out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=str(ROOT / "scripts/deps/soup_facts.json"))
    args = ap.parse_args()

    py: dict[str, str] = {}
    for lock in LOCKS:
        py.update(pinned(ROOT / lock))
    with ThreadPoolExecutor(max_workers=4) as pool:
        py_facts = dict(pool.map(pypi_facts, sorted(py.items())))

    npm_rows = {}
    for key, rel in NPM_LOCKS.items():
        npm_rows[key] = npm_direct(ROOT / rel)
    uniq = sorted({(n, v) for rows in npm_rows.values() for n, v, _, _ in rows})
    with ThreadPoolExecutor(max_workers=4) as pool:
        npm_meta = dict(((n, v), f) for (n, v), f in zip(uniq, (r[1] for r in pool.map(npm_facts, uniq))))
    npm_out = {}
    for key, rows in npm_rows.items():
        npm_out[key] = [
            {"name": n, "version": v, "licence": lic, "dev": dev, **{k: x for k, x in npm_meta[(n, v)].items() if k != "version"}}
            for n, v, lic, dev in rows
        ]

    snapshot = {
        "snapshot_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
        "python": py_facts,
        "npm": npm_out,
    }
    Path(args.out).write_text(json.dumps(snapshot, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    bad = [n for n, f in py_facts.items() if not f.get("fetched_ok")]
    bad += [f"npm:{r['name']}" for rows in npm_out.values() for r in rows if not r.get("fetched_ok")]
    print(f"wrote {args.out}: {len(py_facts)} python packages, {len(uniq)} npm direct packages")
    if bad:
        print("WARNING: incomplete facts for: " + ", ".join(sorted(set(bad))), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
