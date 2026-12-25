"""ADR-0002 demo: replay public ECG strips through the live dashboard, offline, N runs.

    bash scripts/run_local.sh                       # or docker compose, see scripts/demo/run_demo.sh
    python scripts/demo/replay_demo.py --credentials .local-run/credentials.txt --runs 5 --out out/demo/run.json

Each run opens the dashboard in Chromium and follows the same path a user does: sign in
(POST /api/auth/login; skipped when the backend says auth_required is false), accept the privacy
notice, enter the person details (age 40, no implanted device; --public-only uses the "public
recordings only" button instead), then replays four public PhysioNet/CinC 2017 strips (one per kind
of answer: possible AF, no sign of AF, not classified because the rate is over 120, poor recording)
at 4x speed. For each strip it waits until the live pipeline has analysed it and checks that the
dashboard shows the result recorded in the replay pack, plus a preliminary FHIR report for possible
AF. Every request that is not to the dashboard or the backend is blocked and counted, and a run fails when
the page breaks its own Content-Security-Policy or a script on it stops with an error. scripts/compose_smoke.sh runs this against the Docker stack,
also over HTTPS and with --browser firefox and webkit. Exit code 0 only when every run passes. The password is read from --credentials (a file with
username= and password= lines, as scripts/run_local.sh writes) or PULSEAI_DEMO_USER/PULSEAI_DEMO_PASSWORD;
it is never printed and never put on a command line.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Dict, Optional

CASES = ["A01376", "A08144", "A08353", "A07786"]


def read_credentials(path: Optional[str]) -> Dict[str, str]:
    out = {"username": os.environ.get("PULSEAI_DEMO_USER", ""), "password": os.environ.get("PULSEAI_DEMO_PASSWORD", "")}
    if path:
        for line in Path(path).read_text().splitlines():
            k, _, v = line.partition("=")
            if k.strip() in out and v:
                out[k.strip()] = v.strip()
    return out


def _json(req: urllib.request.Request) -> dict:
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)


def auth_required(backend: str) -> bool:
    return bool(_json(urllib.request.Request(backend + "/api/health")).get("auth_required"))


def login_token(backend: str, username: str, password: str) -> str:
    body = json.dumps({"username": username, "password": password}).encode()
    req = urllib.request.Request(backend + "/api/auth/login", data=body, headers={"Content-Type": "application/json"})
    return _json(req)["access_token"]


def catalogue(backend: str, token: str = "") -> dict:
    req = urllib.request.Request(backend + "/api/replay", headers={"Authorization": f"Bearer {token}"} if token else {})
    return {rec["name"]: rec for rec in _json(req)["records"]}


def allowed_urls(*bases: str) -> "re.Pattern[str]":
    """What the browser may load: the dashboard and the backend, over HTTP(S) and WebSocket, and nothing else."""
    hosts = set()
    for base in bases:
        u = urllib.parse.urlsplit(base)
        names = {u.hostname or ""} | ({"localhost", "127.0.0.1"} if u.hostname in ("localhost", "127.0.0.1") else set())
        default = 443 if u.scheme == "https" else 80
        secure = "s" if u.scheme == "https" else ""
        port = f":{u.port}" if u.port and u.port != default else f"(:{default})?"
        hosts |= {rf"(http|ws){secure}://{re.escape(n)}{port}/" for n in names}
    return re.compile("^(" + "|".join(sorted(hosts)) + ")")


def without_typed_text(snapshot: str) -> str:
    """Playwright's text picture of a page, with "(filled)" in place of what is in its text fields."""
    key = re.compile(r"""\s*- (?:textbox(?: "(?:[^"\\]|\\.)*")?(?: \[[^\]]*\])*|'(?:[^']|'')*')(?=:|$)""")
    out, field = [], None  # field: how far the text field is indented whose inner lines are being read
    for line in snapshot.splitlines():
        indent = len(line) - len(line.lstrip())
        if field is not None and indent > field:
            out.append(line if line.lstrip().startswith("- /") else " " * indent + "- (filled)")
            continue
        field = None
        if re.match(r"\s*- '?textbox\b", line):
            field, name = indent, key.match(line)
            if not name:  # not a form this knows: better to hide too much
                line = " " * indent + "- textbox (not shown)"
            elif line[name.end():].strip(": "):
                line = name.group() + ": (filled)"
        out.append(line)
    return "\n".join(out)


def messages_first(snapshot: str) -> str:
    """The same picture with the page's own messages on top: below the long privacy notice they would be cut off."""
    messages, rest, block = [], [], None
    for line in snapshot.splitlines():
        indent = len(line) - len(line.lstrip())
        if block is not None and indent <= block:
            block = None
        if block is None and re.match(r"\s*- '?(?:alert|status)\b", line):
            block = indent
        (rest if block is None else messages).append(line)
    return "\n".join(messages + rest)


def on_screen(page) -> str:
    """What the page showed when a step was not reached: its messages, and which fields are still empty."""
    try:
        return messages_first(without_typed_text(page.locator("main").aria_snapshot(timeout=5000)))[:1500]
    except Exception as exc:  # the page may be gone or stand still, and that says something too
        return f"no answer from the page ({type(exc).__name__})"


def one_run(pw, a, expected: dict, run: int, creds: Dict[str, str], need_login: bool) -> dict:
    from playwright.sync_api import expect

    allowed = allowed_urls(a.dashboard, a.backend)
    blocked: list = []
    policy: list = []
    crashes: list = []
    launch: dict = {}
    if a.browser == "chromium":
        launch["args"] = ["--no-sandbox"] * a.no_sandbox + ["--disable-3d-apis"] * a.no_webgl
    elif a.browser == "firefox":
        launch["firefox_user_prefs"] = {"webgl.disabled": a.no_webgl}
    if a.chromium and a.browser == "chromium":
        launch["executable_path"] = a.chromium
    browser = getattr(pw, a.browser).launch(**launch)
    ctx_args = {"viewport": {"width": 1440, "height": 900}, "device_scale_factor": 1,
                "ignore_https_errors": a.ignore_tls_errors}
    if a.video:
        ctx_args["record_video_dir"] = a.video
        ctx_args["record_video_size"] = {"width": 1440, "height": 900}
    ctx = browser.new_context(**ctx_args)

    def gate(route):
        if allowed.match(route.request.url):
            return route.continue_()
        blocked.append(route.request.url)
        return route.abort()

    ctx.route("**/*", gate)
    page = ctx.new_page()
    page.on("console", lambda m: policy.append(m.text[:300]) if "Content Security Policy" in m.text or "Content-Security-Policy" in m.text else None)
    page.on("pageerror", lambda e: crashes.append(str(e)[:300]))
    t0 = time.time()
    steps: list = []
    try:
        page.goto(a.dashboard)
        if need_login:
            page.locator("#signin-username").fill(creds["username"])
            page.locator("#signin-password").fill(creds["password"])
            page.get_by_role("button", name="Sign in").click()
        page.locator("#consent-agree").check(timeout=15000)
        page.get_by_role("button", name=re.compile("Accept and continue")).click()
        if a.public_only:
            page.get_by_role("button", name=re.compile("Use public recordings only")).click()
        else:
            page.locator("#patient-age").fill(str(a.age))
            page.locator("#device-none").check()
            page.get_by_role("button", name="Start spot-check").click()
        panel = page.get_by_test_id("replay-panel")
        expect(panel).to_be_visible(timeout=15000)
        expect(page.get_by_text("Live: receiving", exact=False)).to_be_visible(timeout=15000)
        panel.get_by_label("Speed").select_option("4")
        for name in a.cases:
            want = expected[name]["expected"]["category"]
            panel.locator(f"button[data-record='{name}']").click()
            # Until the server has answered, the page still shows the recording before this one, or the one that an
            # earlier browser played. "Replaying <name>" appears only once this recording has started.
            expect(page.get_by_test_id("replay-status")).to_contain_text(f"Replaying {name} ", timeout=15000)
            expect(page.get_by_test_id("replay-verdict")).to_be_visible(timeout=40000)
            expect(page.get_by_test_id("replay-status")).to_contain_text("Dataset label", timeout=5000)
            chip = page.get_by_test_id("result-chip").inner_text().strip()
            verdict = page.get_by_test_id("replay-verdict").inner_text().strip()
            assert chip.replace(" ", "_").upper() == want, f"{name}: chip {chip!r}, expected result {want}"
            if want == "POSSIBLE_AF":
                expect(page.locator(".fhir-log")).to_contain_text('"preliminary"', timeout=5000)
            steps.append({"record": name, "label": expected[name]["label"], "expected": want, "chip": chip, "verdict": verdict})
            if a.shots:
                Path(a.shots).mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(Path(a.shots) / f"run{run}-{name}.png"))
            page.wait_for_timeout(a.pause_ms)
        ok, err = True, None
    except Exception as exc:  # report and keep going: the run count is the result
        ok, err = False, f"{type(exc).__name__}: {exc}"[:500] + f"\non the screen:\n{on_screen(page)}"
    finally:
        ctx.close()
        browser.close()
    faults = [f"Content-Security-Policy: {p}" for p in policy] + [f"script error: {c}" for c in crashes]
    if faults:   # they usually explain why a step was not reached
        err = "; ".join([faults[0], *([err] if err else [])])
    if err and creds.get("password"):   # Playwright's messages quote what it was typing
        err = err.replace(creds["password"], "***")
    return {"run": run, "ok": ok and not blocked and not faults, "error": err, "seconds": round(time.time() - t0, 1),
            "blocked_requests": blocked, "page_faults": faults, "steps": steps}


def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dashboard", default="http://127.0.0.1:8080")
    ap.add_argument("--backend", default="http://127.0.0.1:8000")
    ap.add_argument("--credentials", help="file with username= and password= lines (scripts/run_local.sh writes one)")
    ap.add_argument("--age", type=int, default=40)
    ap.add_argument("--public-only", action="store_true", help='use "public recordings only" instead of entering person details')
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--cases", nargs="+", default=CASES)
    ap.add_argument("--browser", choices=("chromium", "firefox", "webkit"), default="chromium")
    ap.add_argument("--no-webgl", action="store_true", help="chromium, firefox: like a computer without working graphics drivers")
    ap.add_argument("--ignore-tls-errors", action="store_true",
                    help="the browser accepts any certificate. This script's own requests do not: it stops before the browser "
                         "starts unless the certificate is good (SSL_CERT_FILE names a private authority)")
    ap.add_argument("--chromium", default=os.environ.get("PULSEAI_CHROMIUM", ""), help="path to chrome/chromium (default: Playwright's own)")
    ap.add_argument("--no-sandbox", action="store_true", default=os.geteuid() == 0 if hasattr(os, "geteuid") else False,
                    help="pass --no-sandbox to Chromium (default when running as root)")
    ap.add_argument("--video", help="folder for one screen recording per run (webm)")
    ap.add_argument("--shots", help="folder for a screenshot of each result")
    ap.add_argument("--pause-ms", type=int, default=1500, help="hold on each result so a recording is watchable")
    ap.add_argument("--out", help="write the run log as JSON here")
    a = ap.parse_args(argv)
    creds = read_credentials(a.credentials)
    need_login = auth_required(a.backend)
    if need_login and not (creds["username"] and creds["password"]):
        print("the backend requires sign-in: pass --credentials FILE (or PULSEAI_DEMO_USER / PULSEAI_DEMO_PASSWORD)", file=sys.stderr)
        return 2
    token = login_token(a.backend, creds["username"], creds["password"]) if need_login else ""
    expected = catalogue(a.backend, token)
    missing = [c for c in a.cases if c not in expected]
    if missing:
        print(f"not in the replay pack: {missing}", file=sys.stderr)
        return 2
    from playwright.sync_api import sync_playwright

    runs = []
    with sync_playwright() as pw:
        for i in range(1, a.runs + 1):
            r = one_run(pw, a, expected, i, creds, need_login)
            runs.append(r)
            print(f"run {i}: {'PASS' if r['ok'] else 'FAIL'} in {r['seconds']} s, "
                  f"{len(r['blocked_requests'])} outside requests blocked" + (f" ({r['error']})" if r["error"] else ""), flush=True)
    passed = sum(r["ok"] for r in runs)
    summary = {"passed": passed, "runs": len(runs), "cases": a.cases, "signed_in": need_login,
               "blocked_requests_total": sum(len(r["blocked_requests"]) for r in runs), "detail": runs}
    print(f"{passed}/{len(runs)} runs passed; {summary['blocked_requests_total']} outside requests blocked")
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(json.dumps(summary, indent=1) + "\n")
    return 0 if passed == len(runs) else 1


if __name__ == "__main__":
    sys.exit(main())
