#!/usr/bin/env python3
"""Go / no-go checks before a demo. Standard library only, no network.

    python scripts/demo/preflight.py [--api-port 8000] [--ui-port 8080] [--root .]

Prints one line per check (GO, WARN or NO-GO) and exits 1 if any check is NO-GO. The checks are
plain functions that take their inputs as arguments so tests can run them without touching the
machine (tests/test_local_run_preflight.py).
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import shutil
import socket
import sys
from pathlib import Path
from typing import Callable, Iterable, List, Mapping, Optional, Sequence, Tuple

PYTHON_MIN = (3, 10)
NODE_MIN = (20, 19)  # frontend/package.json uses vite ^8
MIN_FREE_BYTES = 2 * 1024 ** 3
PACK_REL = "backend/replay_data/cinc2017-replay-pack.json"
GO, WARN, NO_GO = "GO", "WARN", "NO-GO"
Check = Tuple[str, str, str]  # (status, name, detail)


def check_python(version_info: Sequence[int] = tuple(sys.version_info[:3]), minimum=PYTHON_MIN) -> Check:
    have = tuple(version_info[:3])
    ok = have[:2] >= minimum
    return (GO if ok else NO_GO, "python", f"{'.'.join(map(str, have))} (need >= {'.'.join(map(str, minimum))})")


def port_is_free(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def pick_free_port(start: int, is_free: Callable[[int], bool] = port_is_free, skip: Iterable[int] = (), span: int = 100) -> Optional[int]:
    skip = set(skip)
    for p in range(start, start + span):
        if p not in skip and is_free(p):
            return p
    return None


def check_port(name: str, port: int, is_free: Callable[[int], bool] = port_is_free) -> Check:
    if is_free(port):
        return (GO, f"port {port} ({name})", "free")
    alt = pick_free_port(port + 1, is_free)
    return (WARN, f"port {port} ({name})", f"in use; scripts/run_local.sh picks another (next free: {alt}); docker compose needs it free")


def parse_node_version(text: str) -> Optional[Tuple[int, int, int]]:
    m = re.match(r"^v?(\d+)\.(\d+)\.(\d+)", (text or "").strip())
    return tuple(int(x) for x in m.groups()) if m else None  # type: ignore[return-value]


def check_node(version_text: Optional[str], dist_prebuilt: bool = False, minimum=NODE_MIN) -> Check:
    if version_text is None:
        return (WARN if dist_prebuilt else NO_GO, "node",
                "not found; fine with a prebuilt dist (run_local.sh --dist DIR), otherwise install Node >= %d.%d" % minimum)
    v = parse_node_version(version_text)
    if v is None:
        return (WARN, "node", f"cannot read version {version_text!r}")
    ok = v[:2] >= minimum
    return (GO if ok else NO_GO, "node", f"{'.'.join(map(str, v))} (need >= {minimum[0]}.{minimum[1]} to build the dashboard)")


def find_chromium(env: Mapping[str, str], which: Callable[[str], Optional[str]] = shutil.which,
                  globber: Callable[[str], List[str]] = glob.glob) -> Optional[str]:
    explicit = (env.get("PULSEAI_CHROMIUM") or "").strip()
    if explicit and os.path.isfile(explicit):
        return explicit
    roots = [env.get("PLAYWRIGHT_BROWSERS_PATH", ""), os.path.expanduser("~/.cache/ms-playwright"), "/opt/pw-browsers"]
    for r in filter(None, roots):
        for pat in ("chromium-*/chrome-linux*/chrome", "chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell"):
            hits = sorted(globber(os.path.join(r, pat)))
            if hits:
                return hits[-1]
    for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "chrome"):
        p = which(name)
        if p:
            return p
    return None


def check_chromium(path: Optional[str]) -> Check:
    if path:
        return (GO, "chromium/chrome", path)
    return (WARN, "chromium/chrome", "not found: fine for a by-hand demo in any browser, needed for scripts/demo/replay_demo.py "
                                     "(set PULSEAI_CHROMIUM=/path/to/chrome)")


def check_disk(free_bytes: int, minimum: int = MIN_FREE_BYTES) -> Check:
    gib = free_bytes / 1024 ** 3
    return (GO if free_bytes >= minimum else NO_GO, "disk", f"{gib:.1f} GiB free (need {minimum / 1024 ** 3:.0f} GiB for venv + node_modules + build)")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def find_manifest_sha(obj, rel: str) -> Optional[str]:
    """Look for `rel` as a key (value: hex string or {"sha256": hex}) anywhere in the release manifest."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == rel or (isinstance(k, str) and k.endswith("/" + rel)):
                if isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v):
                    return v
                if isinstance(v, dict) and re.fullmatch(r"[0-9a-f]{64}", str(v.get("sha256", ""))):
                    return v["sha256"]
            found = find_manifest_sha(v, rel)
            if found:
                return found
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, dict) and item.get("path") == rel and re.fullmatch(r"[0-9a-f]{64}", str(item.get("sha256", ""))):
                return item["sha256"]
            found = find_manifest_sha(item, rel)
            if found:
                return found
    return None


def check_replay_pack(root: Path) -> Check:
    pack = root / PACK_REL
    if not pack.is_file():
        return (NO_GO, "replay pack", f"{PACK_REL} missing")
    try:
        data = json.loads(pack.read_text())
        n = len(data["records"])
    except Exception as exc:  # noqa: BLE001 - report any parse problem as a no-go
        return (NO_GO, "replay pack", f"unreadable: {exc}")
    digest = sha256_file(pack)
    manifest = root / "release" / "manifest.json"
    if not manifest.is_file():
        return (WARN, "replay pack", f"{n} recordings, sha256 {digest[:12]}; no release/manifest.json to compare with")
    want = find_manifest_sha(json.loads(manifest.read_text()), PACK_REL)
    if want is None:
        return (WARN, "replay pack", f"{n} recordings, sha256 {digest[:12]}; the release manifest does not list the pack, hash not compared")
    if want != digest:
        return (NO_GO, "replay pack", f"sha256 {digest[:12]} differs from release manifest {want[:12]}")
    return (GO, "replay pack", f"{n} recordings, sha256 {digest[:12]} matches release/manifest.json")


def external_urls(text: str) -> List[str]:
    """http(s)/ws(s) URLs in `text` whose host is not this machine (the demo must not need the network)."""
    out = []
    for m in re.finditer(r"\b(?:https?|wss?)://([A-Za-z0-9.-]+)", text):
        host = m.group(1).lower()
        if host in ("localhost", "127.0.0.1", "0.0.0.0", "example.invalid") or host.startswith("127."):
            continue
        out.append(m.group(0))
    return out


def run_checks(root: Path, api_port: int, ui_port: int, env: Mapping[str, str] = os.environ) -> List[Check]:
    node = shutil.which("node")
    node_text = None
    if node:
        import subprocess
        try:
            node_text = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            node_text = ""
    dist = bool(env.get("PULSEAI_DIST")) or (root / "frontend" / "dist" / "index.html").is_file()
    return [
        check_python(),
        check_node(node_text, dist_prebuilt=dist),
        check_chromium(find_chromium(env)),
        check_disk(shutil.disk_usage(str(root)).free),
        check_port("api", api_port),
        check_port("dashboard", ui_port),
        check_replay_pack(root),
    ]


def render(checks: Sequence[Check]) -> Tuple[str, bool]:
    lines = [f"{s:<6} {n}: {d}" for s, n, d in checks]
    bad = [n for s, n, _ in checks if s == NO_GO]
    lines.append("")
    lines.append("RESULT: NO-GO (" + ", ".join(bad) + ")" if bad else "RESULT: GO" + (" (with warnings)" if any(s == WARN for s, _, _ in checks) else ""))
    return "\n".join(lines), not bad


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--api-port", type=int, default=int(os.environ.get("PULSEAI_API_PORT", "8000")))
    ap.add_argument("--ui-port", type=int, default=int(os.environ.get("PULSEAI_UI_PORT", "8080")))
    ap.add_argument("--root", default=str(Path(__file__).resolve().parents[2]))
    a = ap.parse_args(argv)
    text, ok = render(run_checks(Path(a.root), a.api_port, a.ui_port))
    print(text)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
