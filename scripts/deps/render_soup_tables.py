#!/usr/bin/env python3
"""Rebuild the generated blocks of docs/regulatory/soup-register.md (stdlib only, offline).

Inputs:  backend/requirements.lock, requirements-ci.lock (exact versions, 'via' annotations),
         scripts/deps/soup_facts.json (PyPI/npm snapshot from fetch_soup_facts.py),
         scripts/deps/soup_notes.json (hand-written purpose / safety / verification of the direct packages).
Output:  the text between <!-- BEGIN:name --> and <!-- END:name --> markers; everything else in the
         register is hand-written and is left untouched.

Usage: python scripts/deps/render_soup_tables.py [--check]   (--check exits 1 if the register is stale)
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REGISTER = ROOT / "docs/regulatory/soup-register.md"
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)")
NON_PERMISSIVE = ("GPL", "LGPL", "AGPL", "MPL", "EPL", "EUPL", "CC-BY-SA", "SSPL")


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def parse_lock(path: Path) -> dict[str, dict]:
    """name -> {version, via:[...]} from a uv-compiled lock (hash lines and 'via' comments)."""
    out: dict[str, dict] = {}
    cur = None
    in_via = False
    for line in path.read_text(encoding="utf-8").splitlines():
        m = PIN.match(line)
        if m:
            cur = norm(m.group(1))
            out[cur] = {"version": m.group(2), "via": []}
            in_via = False
            continue
        s = line.strip()
        if cur and s.startswith("# via"):
            rest = s[len("# via"):].strip()
            in_via = not rest
            if rest:
                out[cur]["via"].append(rest)
        elif cur and in_via and s.startswith("#"):
            out[cur]["via"].append(s.lstrip("# ").strip())
        elif s and not s.startswith("#"):
            in_via = False
    return out


def months_between(d1: str, d2: str) -> float:
    try:
        a, b = date.fromisoformat(d1), date.fromisoformat(d2)
    except ValueError:
        return float("nan")
    return (b - a).days / 30.44


def signal(latest_released: str, snap: str) -> str:
    m = months_between(latest_released, snap)
    if m != m:
        return "unknown"
    if m <= 12:
        return "active (<= 12 months)"
    if m <= 36:
        return "slow (12-36 months)"
    return "STALE (> 36 months)"


def licence_flag(lic: str) -> str:
    return " **(check: copyleft family)**" if any(t in lic.upper() for t in NON_PERMISSIVE) else ""


def detail(name: str, ver: str, f: dict, note: dict, snap: str) -> str:
    lic = f.get("licence", "UNKNOWN")
    lines = [f"### `{name}`", "", "| Field | Value |", "|---|---|"]
    lines.append(f"| Component | {name} |")
    lines.append(f"| Version (exact pin) | {ver} |")
    lines.append(f"| Safety class | {note.get('class', '?')} |")
    lines.append(f"| Purpose | {note.get('purpose', '')} |")
    if note.get("used_in"):
        lines.append(f"| Used in | {note['used_in']} |")
    if note.get("safety"):
        lines.append(f"| Safety relevance | {note['safety']} |")
    lines.append(f"| Licence (PyPI metadata, declared) | {lic}{licence_flag(lic)} |")
    lines.append(
        f"| Maintainer signal | pinned release {f.get('released', '?')}; latest {f.get('latest', '?')} "
        f"released {f.get('latest_released', '?')} (needs Python {f.get('latest_requires_python') or 'any'}): "
        f"{signal(f.get('latest_released', ''), snap)} |"
    )
    lines.append(f"| Known anomalies | {note.get('anomalies', '')} |")
    lines.append(f"| Verification of fit | {note.get('verification', '')} |")
    if note.get("bump_rule"):
        lines.append(f"| Change rule | {note['bump_rule']} |")
    return "\n".join(lines) + "\n"


def table_rows(items, facts, snap, via=None) -> str:
    head = "| Component | Version | Licence (declared) | Pinned release | Latest (release date) | Maintainer signal | Pulled in by |"
    lines = [head, "|---|---|---|---|---|---|---|"]
    for name, info in items:
        f = facts.get(name, {})
        lic = f.get("licence", "UNKNOWN")
        by = ", ".join(v for v in info["via"] if not v.startswith("-r ")) or "direct pin"
        lines.append(
            f"| {name} | {info['version']} | {lic}{licence_flag(lic)} | {f.get('released', '?')} | "
            f"{f.get('latest', '?')} ({f.get('latest_released', '?')}) | {signal(f.get('latest_released', ''), snap)} | {by} |"
        )
    return "\n".join(lines) + "\n"


def npm_table(rows, snap) -> str:
    lines = [
        "| Component | Version | Kind | Licence (lock file) | Pinned release | Latest (release date) | Maintainer signal | Deprecated |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lic = r["licence"]
        lines.append(
            f"| {r['name']} | {r['version']} | {'build/dev only' if r['dev'] else 'bundled in the browser'} | "
            f"{lic}{licence_flag(lic)} | {r.get('released', '?')} | {r.get('latest', '?')} ({r.get('latest_released', '?')}) | "
            f"{signal(r.get('latest_released', ''), snap)} | {'YES' if r.get('deprecated') else 'no'} |"
        )
    return "\n".join(lines) + "\n"


def build_blocks() -> dict[str, str]:
    facts_doc = json.loads((ROOT / "scripts/deps/soup_facts.json").read_text(encoding="utf-8"))
    notes = json.loads((ROOT / "scripts/deps/soup_notes.json").read_text(encoding="utf-8"))
    snap = facts_doc["snapshot_utc"][:10]
    facts = facts_doc["python"]
    rt = parse_lock(ROOT / "backend/requirements.lock")
    ci = parse_lock(ROOT / "requirements-ci.lock")

    blocks: dict[str, str] = {}
    blocks["counts"] = (
        f"Snapshot of registry facts: {facts_doc['snapshot_utc']}. "
        f"Runtime lock: {len(rt)} packages. CI lock: {len(ci)} packages "
        f"({len(set(ci) - set(rt))} not in the runtime lock).\n"
    )

    detailed = [n for n in notes["python"] if n in rt]
    blocks["python-direct"] = "\n".join(
        detail(n, rt[n]["version"], facts.get(n, {}), notes["python"][n], snap) for n in detailed
    )
    others = [(n, rt[n]) for n in sorted(rt) if n not in notes["python"]]
    blocks["python-other"] = table_rows(others, facts, snap)

    ci_notes = [n for n in notes["python_ci"] if n in ci]
    ci_detail = "\n".join(detail(n, ci[n]["version"], facts.get(n, {}), notes["python_ci"][n], snap) for n in ci_notes)
    ci_only = [(n, ci[n]) for n in sorted(ci) if n not in rt and n not in notes["python_ci"]]
    blocks["python-ci"] = ci_detail + "\n" + table_rows(ci_only, facts, snap)

    for key in ("frontend", "frontend_runtime"):
        rows = facts_doc["npm"][key]
        blocks[f"npm-{key.replace('_', '-')}"] = npm_table(rows, snap)
    return blocks


def apply(text: str, blocks: dict[str, str]) -> str:
    for name, body in blocks.items():
        pat = re.compile(rf"(<!-- BEGIN:{re.escape(name)} -->\n).*?(<!-- END:{re.escape(name)} -->)", re.S)
        if not pat.search(text):
            raise SystemExit(f"marker block '{name}' missing in {REGISTER}")
        text = pat.sub(lambda m: m.group(1) + body + m.group(2), text, count=1)
    return text


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="exit 1 if the register differs from the generated blocks")
    args = ap.parse_args()
    old = REGISTER.read_text(encoding="utf-8")
    new = apply(old, build_blocks())
    if args.check:
        if new != old:
            print("soup-register.md is stale: run python scripts/deps/render_soup_tables.py", file=sys.stderr)
            return 1
        print("soup-register.md generated blocks are current")
        return 0
    REGISTER.write_text(new, encoding="utf-8")
    print(f"updated {REGISTER.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
