"""ADR-0002 demo: replay public ECG strips through the live dashboard, offline, N runs.

    RUNS=5 bash scripts/demo/run_demo.sh

Each run opens the dashboard in Chromium, gives consent, and replays four public
PhysioNet/CinC 2017 strips (one per kind of answer: possible AF, no sign of AF,
not classified because the rate is over 120, poor recording) at 4x speed. For
each strip it waits until the live pipeline has analysed it and checks that the
dashboard shows the result recorded in the replay pack, plus a preliminary FHIR
report for possible AF. Every request that is not to the dashboard or the backend
on this machine is blocked and counted. Exit code 0 only when every run passes.
"""
from __future__ import annotations

import argparse
import json
import os
from replay_gateway import session
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

CASES = ["A01376", "A08144", "A08353", "A07786"]
CHIP = {"POSSIBLE_AF": "REVIEW: POSSIBLE AF", "REGULAR_NO_AF": "NO SIGN OF AF"}


def catalogue(backend: str, key: str) -> dict:
    req = urllib.request.Request(backend + "/api/replay", headers={"X-API-Key": key} if key else {})
    class StayLocal(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args):
            return None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), StayLocal)
    with opener.open(req, timeout=10) as r:
        return {rec["name"]: rec for rec in json.load(r)["records"]}


def one_run(pw, a, expected: dict, run: int) -> dict:
    blocked: list[str] = []
    browser = pw.chromium.launch(executable_path=os.getenv('PW_CHROMIUM_PATH') or None)
    ctx_args = {"viewport": {"width": 1440, "height": 900}}
    if a.video:
        ctx_args["record_video_dir"] = a.video
        ctx_args["record_video_size"] = {"width": 1440, "height": 900}
    ctx = browser.new_context(**ctx_args, service_workers='block')
    ctx.add_cookies([dict(name='private-replay', value=a.ticket, url=a.dashboard, httpOnly=True, sameSite='Strict')])

    def gate(route):
        if route.request.url.startswith(a.dashboard + '/'):
            return route.continue_()
        blocked.append("outside origin")
        return route.abort()

    ctx.route("**/*", gate)
    page = ctx.new_page()
    t0 = time.time()
    steps = []
    try:
        page.goto(a.dashboard)
        page.locator("#consent-btn").click()
        expect(page.get_by_text("LIVE", exact=True)).to_be_visible(timeout=15000)
        panel = page.get_by_test_id("replay-panel")
        expect(panel).to_be_visible(timeout=15000)
        panel.get_by_label("Replay speed").select_option("4")
        for name in a.cases:
            want = expected[name]["expected"]["category"]
            panel.locator(f"button[data-record='{name}']").click()
            expect(page.get_by_test_id("replay-record")).to_have_text(f"Public recording {name}", timeout=5000)
            expect(page.get_by_test_id("replay-verdict")).to_be_visible(timeout=30000)
            chip = page.get_by_test_id("result-chip").inner_text().strip()
            verdict = page.get_by_test_id("replay-verdict").inner_text().strip()
            assert chip == CHIP.get(want, "NOT CLASSIFIED"), f"{name}: chip {chip!r}, expected result {want}"
            if want == "POSSIBLE_AF":
                expect(page.locator(".fhir-log")).to_contain_text('"preliminary"', timeout=5000)
            steps.append({"record": name, "label": expected[name]["label"], "expected": want,
                          "chip": chip, "verdict": verdict})
            page.wait_for_timeout(a.pause_ms)
        if a.shots:
            Path(a.shots).mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(Path(a.shots) / f"run{run}-final.png"), full_page=True)
        ok, err = True, None
    except Exception as exc:  # report and keep going: the run count is the result
        ok, err = False, f"{type(exc).__name__}: {exc}"[:500]
    finally:
        ctx.close()
        browser.close()
    return {"run": run, "ok": ok and not blocked, "error": err, "seconds": round(time.time() - t0, 1),
            "blocked_requests": blocked, "steps": steps}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dashboard", required=True)
    ap.add_argument("--ui", required=True)
    ap.add_argument("--backend", required=True)
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--cases", nargs="+", default=CASES)
    ap.add_argument("--video", help="folder for one screen recording per run (webm)")
    ap.add_argument("--shots", help="folder for a screenshot at the end of each run")
    ap.add_argument("--pause-ms", type=int, default=1500, help="hold on each result so a recording is watchable")
    ap.add_argument("--out", help="write the run log as JSON here")
    a = ap.parse_args()
    a.api_key = os.environ.get("PULSEAI_API_KEY", "")
    if not 1 <= a.runs <= 50 or not set(a.cases) <= set(CASES):
        ap.error("Choose 1 to 50 runs and only the supplied examples.")
    runs = []
    with session(a) as a.ticket, sync_playwright() as pw:
        expected = catalogue(a.backend, a.api_key)
        for i in range(1, a.runs + 1):
            r = one_run(pw, a, expected, i)
            runs.append(r)
            print(f"run {i}: {'PASS' if r['ok'] else 'FAIL'} in {r['seconds']} s, "
                  f"{len(r['blocked_requests'])} outside requests blocked"
                  + (f" ({r['error']})" if r["error"] else ""), flush=True)
    passed = sum(r["ok"] for r in runs)
    summary = {"passed": passed, "runs": len(runs), "cases": a.cases,
               "blocked_requests_total": sum(len(r["blocked_requests"]) for r in runs), "detail": runs}
    print(f"{passed}/{len(runs)} runs passed; {summary['blocked_requests_total']} outside requests blocked")
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(json.dumps(summary, indent=1) + "\n")
    return 0 if passed == len(runs) else 1


if __name__ == "__main__":
    sys.exit(main())
