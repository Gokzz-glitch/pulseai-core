"""run_local.sh / run_demo.sh / preflight.sh: syntax, dry run, argument handling, and the static dashboard server."""
import http.client
import importlib.util
import os
import shutil
import socket
import subprocess
import threading
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(BASH is None, reason="bash not available")
SH = [REPO / "scripts" / "run_local.sh", REPO / "scripts" / "demo" / "run_demo.sh", REPO / "scripts" / "demo" / "preflight.sh"]


def _run(args, env_extra=None, timeout=60):
    env = {**os.environ, **(env_extra or {})}
    return subprocess.run([BASH, str(REPO / "scripts" / "run_local.sh"), *args], capture_output=True, text=True, env=env, timeout=timeout, cwd=REPO)


@pytest.mark.parametrize("path", SH, ids=lambda p: p.name)
def test_shell_syntax(path):
    r = subprocess.run([BASH, "-n", str(path)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


@pytest.mark.skipif(shutil.which("shellcheck") is None, reason="shellcheck not installed (pip install shellcheck-py)")
@pytest.mark.parametrize("path", SH, ids=lambda p: p.name)
def test_shellcheck_clean(path):
    r = subprocess.run(["shellcheck", "-S", "warning", str(path)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout


def test_check_is_a_dry_run_that_changes_nothing(tmp_path):
    state = tmp_path / "state"
    r = _run(["--check", "--state-dir", str(state)])
    assert r.returncode == 0, r.stderr
    assert "dry run" in r.stdout and r.stdout.strip().endswith("OK")
    assert "http://127.0.0.1:" in r.stdout and "mode            development" in r.stdout
    assert not state.exists(), "--check must not create the state directory"


@pytest.mark.parametrize("args", [["--mode", "bogus"], ["--nonsense"], ["--api-port", "abc"], ["--timeout", "x"]])
def test_bad_arguments_exit_2(args):
    assert _run(["--check", *args]).returncode == 2


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() != 0, reason="only meaningful as root")
def test_production_mode_refuses_root():
    r = _run(["--check", "--mode", "production"])
    assert r.returncode == 2 and "root" in r.stderr


def test_busy_port_is_replaced_by_the_next_free_one(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        busy = s.getsockname()[1]
        r = _run(["--check", "--state-dir", str(tmp_path / "s"), "--api-port", str(busy)])
    assert r.returncode == 0, r.stderr
    line = next(ln for ln in r.stdout.splitlines() if ln.strip().startswith("backend"))
    assert f"http://127.0.0.1:{busy} " not in line and f"wanted port {busy}" in line


def test_help_prints_the_header_comment():
    r = _run(["--help"])
    assert r.returncode == 0 and "--smoke" in r.stdout and "WITHOUT Docker" in r.stdout


def test_run_demo_has_a_no_docker_path_and_keeps_the_docker_one():
    text = (REPO / "scripts" / "demo" / "run_demo.sh").read_text()
    assert 'NO_DOCKER:-0}" = 1' in text and "scripts/run_local.sh" in text and "docker compose -f docker-compose.prod.yml" in text


def _static_server():
    spec = importlib.util.spec_from_file_location("demo_static_server", REPO / "scripts" / "demo" / "static_server.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_static_server_serves_spa_with_security_headers(tmp_path):
    import functools
    import http.server

    mod = _static_server()
    (tmp_path / "index.html").write_text("<html>app</html>")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "a.js").write_text("1")
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(mod.Handler, directory=str(tmp_path)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        def get(path):
            c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
            c.request("GET", path)
            r = c.getresponse()
            return r.status, dict(r.getheaders()), r.read()
        st, h, body = get("/")
        assert st == 200 and b"app" in body and h["Cache-Control"] == "no-store" and h["X-Frame-Options"] == "DENY"
        assert h["X-Content-Type-Options"] == "nosniff" and h["Referrer-Policy"] == "no-referrer"
        st, _, body = get("/some/route?x=1")  # SPA fallback for extension-less paths
        assert st == 200 and b"app" in body
        st, h, _ = get("/assets/a.js")
        assert st == 200 and "immutable" in h["Cache-Control"]
        assert get("/missing.js")[0] == 404
    finally:
        srv.shutdown()
        srv.server_close()
