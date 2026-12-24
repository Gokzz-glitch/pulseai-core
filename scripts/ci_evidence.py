#!/usr/bin/env python3
"""Render local-CI evidence from the stage results written by scripts/ci_local.sh.

    python scripts/ci_evidence.py --results results.tsv [--logs-dir DIR] [--out-dir docs/regulatory/evidence]

Input: one line per stage, six tab-separated fields: name, status, exit code, wall seconds, short count/summary,
exact command. Status is PASS, FAIL, WARN (expected and explained) or SKIPPED (never counted as PASS).
Output: ci-local-<UTC date>.md and ci-local-<UTC date>.json in the output directory.
The renderer is pure (render_markdown) so it can be unit-tested; only collect_meta touches the machine.
Evidence of what ran here, nothing more: see NOT_RUN for what this does not cover.
"""
from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATUSES = ("PASS", "FAIL", "WARN", "SKIPPED")
TAIL_LINES = 15
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

NOT_RUN = (
    "Docker image builds (`.github/workflows/docker-ci.yml`, `docker-compose*.yml`): not part of this script. "
    "`scripts/compose_smoke.sh` builds the images and checks the running stack; run it separately.",
    "GitHub Actions: no workflow ran. `.github/workflows/ci.yml` is only parsed as YAML by a unit test; the `sbom` "
    "job (anchore/sbom-action) has no local equivalent and was not run.",
    "Real browsers: the frontend stage runs the repository's vitest suite in Node only. No Chromium, Firefox or "
    "Safari session, no screenshot, no accessibility tool, no visual check of the dashboard.",
    "Hardware: no ESP32 or AD8232 device, no real ECG acquisition. scripts/firmware_build.py compiles the sketch; it is not a stage here.",
    "Also not run: this script under Windows or WSL2, release manifest signature verification (`--verify`), "
    "SHA-pinned workflow actions, any clinician, regulator or notified-body review.",
)


@dataclasses.dataclass
class Stage:
    name: str
    status: str
    rc: str
    seconds: float
    summary: str
    command: str
    tail: str = ""


def parse_results(text: str, logs_dir: Path | None = None) -> list[Stage]:
    """Parse the TSV from ci_local.sh. Raises ValueError on a malformed line or unknown status."""
    stages: list[Stage] = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) != 6:
            raise ValueError(f"line {n}: expected 6 tab-separated fields, got {len(parts)}")
        name, status, rc, secs, summary, command = parts
        if status not in STATUSES:
            raise ValueError(f"line {n}: unknown status {status!r} (allowed: {', '.join(STATUSES)})")
        try:
            seconds = float(secs)
        except ValueError as exc:
            raise ValueError(f"line {n}: wall seconds {secs!r} is not a number") from exc
        tail = ""
        log = logs_dir / f"{name}.log" if logs_dir else None
        if log and status in ("FAIL", "WARN") and log.is_file():
            lines = ANSI.sub("", log.read_text(errors="replace")).rstrip().splitlines()
            tail = "\n".join(lines[-TAIL_LINES:])
        stages.append(Stage(name, status, rc, seconds, summary, command, tail))
    return stages


def overall(stages: list[Stage]) -> str:
    """FAIL > INCOMPLETE (any SKIPPED) > PASS WITH WARNINGS > PASS. A skipped stage can never yield PASS."""
    if not stages:
        return "NO RESULTS"
    statuses = {s.status for s in stages}
    if "FAIL" in statuses:
        return "FAIL"
    if "SKIPPED" in statuses:
        return "INCOMPLETE"
    return "PASS WITH WARNINGS" if "WARN" in statuses else "PASS"


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def render_markdown(stages: list[Stage], meta: dict) -> str:
    counts = {k: sum(1 for s in stages if s.status == k) for k in STATUSES}
    total = sum(s.seconds for s in stages)
    out = [
        f"# Local CI evidence, {meta['date']} (UTC)",
        "",
        "GitHub Actions does not run for this repository (billing), so this scripted local run is the only CI "
        "evidence. It shows what executed on one machine at one commit and nothing beyond that. "
        "Regenerate it with `scripts/ci_local.sh` (see `docs/ops/ci.md`).",
        "",
        f"**Overall: {overall(stages)}**  ({counts['PASS']} PASS, {counts['FAIL']} FAIL, {counts['WARN']} WARN, "
        f"{counts['SKIPPED']} SKIPPED; {total:.1f} s of stage wall time)",
        "",
        "| Item | Value |",
        "|---|---|",
        f"| Commit under test | `{meta['sha']}` on `{meta['branch']}` |",
        f"| Tracked files modified at render time | {meta['dirty']} |",
        f"| Rendered (UTC) | {meta['utc']} |",
        f"| Python | {_cell(meta['python'])} |",
        f"| Node / npm | {_cell(meta['node'])} / {_cell(meta['npm'])} |",
        f"| Machine | {_cell(meta['machine'])} |",
    ]
    if meta.get("note"):
        out.append(f"| Environment note | {_cell(meta['note'])} |")
    out += [
        "",
        "The evidence file is committed after the run, so the repository HEAD is later than the commit under test.",
        "",
        "## Results",
        "",
        "| Stage | Result | Exit | Wall (s) | Count / note |",
        "|---|---|---|---|---|",
    ]
    for s in stages:
        out.append(f"| {s.name} | {s.status} | {s.rc} | {s.seconds:.1f} | {_cell(s.summary)} |")
    out += [
        "",
        "SKIPPED means the stage did not run (reason in the last column). It is not a pass.",
        "",
        "## Exact commands",
        "",
        "Run from the repository root; each stage runs in its own `bash -c`.",
        "",
        "```",
        *(f"{s.name:<13} {s.command}" for s in stages),
        "```",
    ]
    flagged = [s for s in stages if s.status in ("FAIL", "WARN") and s.tail]
    if flagged:
        out += ["", "## Output of failed and warned stages (last lines)"]
        for s in flagged:
            out += ["", f"### {s.name} ({s.status})", "", "```", s.tail, "```"]
    warned = [s for s in stages if s.status == "WARN" and s.name == "manifest"]
    if warned:
        out += [
            "",
            "## Expected warning: regenerate the release manifest last",
            "",
            "`python scripts/release_manifest.py --check` reports that tracked files changed after "
            "`release/manifest.json` was written. The integrator regenerates the manifest as the last step "
            "(`python scripts/release_manifest.py --generate`, then `--check` again), so this is recorded as a "
            "warning here, not a pass. It must be a PASS in the run taken for a release.",
        ]
    out += ["", "## What was NOT run", ""]
    out += [f"- {item}" for item in NOT_RUN]
    out.append("")
    return "\n".join(out)


def _run(cmd: list[str]) -> str:
    try:
        res = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=20)
        return res.stdout.strip() if res.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def machine_description() -> str:
    parts = [f"{platform.system()} {platform.release()}", platform.machine(), f"{os.cpu_count()} vCPU"]
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                parts.append(f"{int(line.split()[1]) / 1048576:.1f} GiB RAM")
                break
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                parts.append(line.split(":", 1)[1].strip())
                break
    except (OSError, ValueError):
        pass
    if "microsoft" in platform.release().lower():
        parts.append("WSL2")
    parts.append("no GPU assumed, Docker not used")
    return ", ".join(parts)


def collect_meta(now: dt.datetime, note: str = "") -> dict:
    node = shutil.which("node")
    npm = shutil.which("npm")
    dirty = _run(["git", "status", "--porcelain", "--untracked-files=no", "--", ".", ":(exclude)docs/regulatory/evidence"])
    return {
        "date": now.strftime("%Y-%m-%d"),
        "utc": now.strftime("%Y-%m-%d %H:%M:%SZ"),
        "sha": _run(["git", "rev-parse", "HEAD"]) or "unknown (not a git checkout)",
        "branch": _run(["git", "rev-parse", "--abbrev-ref", "HEAD"]) or "unknown",
        "dirty": f"{len(dirty.splitlines())} (run is NOT a clean-commit run)" if dirty else "0",
        "python": f"{platform.python_version()} ({sys.executable})",
        "node": _run([node, "--version"]) if node else "not installed",
        "npm": _run([npm, "--version"]) if npm else "not installed",
        "machine": machine_description(),
        "note": note,
    }


def write_evidence(stages: list[Stage], meta: dict, out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    md = out_dir / f"ci-local-{meta['date']}.md"
    js = out_dir / f"ci-local-{meta['date']}.json"
    md.write_text(render_markdown(stages, meta), encoding="utf-8")
    payload = {
        "meta": meta,
        "overall": overall(stages),
        "stages": [dataclasses.asdict(s) for s in stages],
        "not_run": list(NOT_RUN),
    }
    js.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return md, js


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--results", required=True, type=Path, help="TSV written by scripts/ci_local.sh")
    ap.add_argument("--logs-dir", type=Path, help="directory with <stage>.log, used for the tail of FAIL/WARN stages")
    ap.add_argument("--out-dir", type=Path, default=ROOT / "docs/regulatory/evidence")
    ap.add_argument("--note", default="", help="free text for the environment row")
    args = ap.parse_args(argv)
    try:
        stages = parse_results(args.results.read_text(encoding="utf-8"), args.logs_dir)
    except (OSError, ValueError) as exc:
        print(f"ci_evidence: {exc}", file=sys.stderr)
        return 2
    md, js = write_evidence(stages, collect_meta(dt.datetime.now(dt.timezone.utc), args.note), args.out_dir)
    print(f"evidence: {md} (overall {overall(stages)})\nevidence: {js}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
