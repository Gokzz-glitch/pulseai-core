"""Preflight checks (pure functions), the offline guarantee of the demo scripts, and the demo/frontend selector contract."""
import hashlib
import importlib.util
import json
import re
import socket
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
DEMO = REPO / "scripts" / "demo"


def _load(name):
    spec = importlib.util.spec_from_file_location(f"demo_{name}", DEMO / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


pf = _load("preflight")
replay_demo = _load("replay_demo")  # imports no browser library at module level


def test_python_boundaries():
    assert pf.check_python((3, 10, 0))[0] == pf.GO
    assert pf.check_python((3, 9, 18))[0] == pf.NO_GO
    assert pf.check_python((3, 13, 1))[0] == pf.GO


def test_pick_free_port_skips_busy_and_skipped():
    busy = {8000, 8001}
    assert pf.pick_free_port(8000, is_free=lambda p: p not in busy) == 8002
    assert pf.pick_free_port(8000, is_free=lambda p: p not in busy, skip=[8002]) == 8003
    assert pf.pick_free_port(8000, is_free=lambda p: False, span=5) is None
    assert pf.check_port("api", 8000, is_free=lambda p: p not in busy)[0] == pf.WARN
    assert pf.check_port("api", 8005, is_free=lambda p: True)[0] == pf.GO


def test_port_is_free_sees_a_real_listener():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        assert pf.port_is_free(s.getsockname()[1]) is False


def test_node_version_parsing_and_minimum():
    assert pf.parse_node_version("v22.23.5\n") == (22, 23, 5)
    assert pf.parse_node_version("nonsense") is None
    assert pf.check_node("v22.12.0")[0] == pf.GO
    assert pf.check_node("v18.20.1")[0] == pf.NO_GO
    assert pf.check_node("v20.18.0")[0] == pf.NO_GO and pf.check_node("v20.19.0")[0] == pf.GO
    assert pf.check_node(None)[0] == pf.NO_GO
    assert pf.check_node(None, dist_prebuilt=True)[0] == pf.WARN


def test_find_chromium_order(tmp_path):
    exe = tmp_path / "mychrome"
    exe.write_text("x")
    assert pf.find_chromium({"PULSEAI_CHROMIUM": str(exe)}, which=lambda n: "/usr/bin/other") == str(exe)
    assert pf.find_chromium({}, which=lambda n: "/usr/bin/chromium" if n == "chromium" else None, globber=lambda p: []) == "/usr/bin/chromium"
    assert pf.find_chromium({}, which=lambda n: None, globber=lambda p: []) is None
    assert pf.check_chromium(None)[0] == pf.WARN and pf.check_chromium("/x")[0] == pf.GO


def test_disk_threshold():
    assert pf.check_disk(10 * 1024 ** 3)[0] == pf.GO
    assert pf.check_disk(1024 ** 3)[0] == pf.NO_GO


def _fake_root(tmp_path, listed=True, tamper=False):
    pack = tmp_path / pf.PACK_REL
    pack.parent.mkdir(parents=True)
    pack.write_text(json.dumps({"records": [{"name": "A"}]}))
    digest = hashlib.sha256(pack.read_bytes()).hexdigest()
    if tamper:
        pack.write_text(json.dumps({"records": [{"name": "A"}, {"name": "B"}]}))
    (tmp_path / "release").mkdir()
    content = {pf.PACK_REL: digest} if listed else {"other": digest}
    (tmp_path / "release" / "manifest.json").write_text(json.dumps({"content": content}))
    return tmp_path


def test_replay_pack_hash_match_mismatch_and_unlisted(tmp_path):
    assert pf.check_replay_pack(_fake_root(tmp_path / "a"))[0] == pf.GO
    assert pf.check_replay_pack(_fake_root(tmp_path / "b", tamper=True))[0] == pf.NO_GO
    assert pf.check_replay_pack(_fake_root(tmp_path / "c", listed=False))[0] == pf.WARN
    assert pf.check_replay_pack(tmp_path / "empty")[0] == pf.NO_GO


def test_real_replay_pack_matches_the_release_manifest():
    status, _, detail = pf.check_replay_pack(REPO)
    assert status == pf.GO, detail


def test_render_verdict():
    text, ok = pf.render([(pf.GO, "a", "x"), (pf.WARN, "b", "y")])
    assert ok and text.endswith("RESULT: GO (with warnings)")
    text, ok = pf.render([(pf.NO_GO, "disk", "y")])
    assert not ok and "NO-GO (disk)" in text


def test_external_urls_helper():
    assert pf.external_urls("see http://localhost:8080 and ws://127.0.0.1:9/ws") == []
    assert pf.external_urls("fetch https://cdn.example.com/x.js") == ["https://cdn.example.com"]


SCRIPTS = [DEMO / "replay_demo.py", DEMO / "run_demo.sh", DEMO / "preflight.py", DEMO / "preflight.sh",
           DEMO / "static_server.py", REPO / "scripts" / "run_local.sh", REPO / "scripts" / "run_local.ps1"]


@pytest.mark.parametrize("path", SCRIPTS, ids=lambda p: p.name)
def test_demo_and_local_scripts_name_no_outside_host(path):
    assert pf.external_urls(path.read_text()) == [], f"{path.name} refers to a host that is not this machine"


def test_demo_scripts_carry_no_shared_api_key():
    for p in SCRIPTS:
        text = p.read_text()
        assert "VITE_PULSEAI_API_KEY" not in text and "X-API-Key" not in text and "--api-key" not in text, p.name


def test_preflight_and_replay_pack_work_with_the_network_blocked(monkeypatch, tmp_path):
    """The demo path must not need the network: block every non-loopback connect and run what can run in-process."""
    real_connect = socket.socket.connect

    def guarded(self, address, *a, **k):
        host = address[0] if isinstance(address, tuple) else str(address)
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise AssertionError(f"network call to {address}")
        return real_connect(self, address, *a, **k)

    def no_dns(host, *a, **k):
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise AssertionError(f"DNS lookup for {host}")
        return real_getaddrinfo(host, *a, **k)

    real_getaddrinfo = socket.getaddrinfo
    monkeypatch.setattr(socket.socket, "connect", guarded)
    monkeypatch.setattr(socket, "getaddrinfo", no_dns)
    checks = pf.run_checks(REPO, 18999, 18998, env={})
    assert {c[1] for c in checks} >= {"python", "node", "disk", "replay pack"}
    import replay  # noqa: PLC0415  (backend/ is on sys.path in conftest)
    assert len(replay.catalogue()) >= 4 and replay.strip("A01376") is not None


def test_read_credentials_file_and_env(tmp_path, monkeypatch):
    f = tmp_path / "credentials.txt"
    f.write_text("username=demo\npassword=s3cr3t-value\n")
    monkeypatch.delenv("PULSEAI_DEMO_USER", raising=False)
    monkeypatch.delenv("PULSEAI_DEMO_PASSWORD", raising=False)
    assert replay_demo.read_credentials(str(f)) == {"username": "demo", "password": "s3cr3t-value"}
    monkeypatch.setenv("PULSEAI_DEMO_USER", "eve")
    monkeypatch.setenv("PULSEAI_DEMO_PASSWORD", "pw")
    assert replay_demo.read_credentials(None) == {"username": "eve", "password": "pw"}


def test_a_failed_demo_run_says_which_fields_are_empty_but_not_what_was_typed():
    """The five ways in which Playwright writes a text field, and one that it does not use."""
    shown = replay_demo.without_typed_text("\n".join([
        '- alert: Enter your username and password.',
        '- textbox "Username" [active]',
        '- textbox "Password" [invalid]: "typed: 1"',
        '''- 'textbox "Age: in \\"years\\""': typed 2''',
        '- textbox "Label":',
        '  - /placeholder: A code, not a name',
        '  - text: typed 3',
        '- textbox: typed 4',
        '- textbox unknown "typed 5',
        '- button "Sign in"',
    ]))
    assert "typed" not in shown
    assert shown.splitlines() == [
        '- alert: Enter your username and password.',
        '- textbox "Username" [active]',
        '- textbox "Password" [invalid]: (filled)',
        '''- 'textbox "Age: in \\"years\\""': (filled)''',
        '- textbox "Label":',
        '  - /placeholder: A code, not a name',
        '  - (filled)',
        '- textbox: (filled)',
        '- textbox (not shown)',
        '- button "Sign in"',
    ]


def test_a_failed_demo_run_puts_the_messages_of_the_page_first():
    shown = replay_demo.messages_first("\n".join([
        '- heading "Privacy notice" [level=2]', '- paragraph: a long notice',
        '- form:', '  - alert:', '    - paragraph: Please fix the following', '    - list:', '      - listitem: Choose one option.',
        '  - textbox "Age"', '- alert: Consent was not recorded (HTTP 503).', '- status: Connecting']))
    assert shown.splitlines() == [
        '  - alert:', '    - paragraph: Please fix the following', '    - list:', '      - listitem: Choose one option.',
        '- alert: Consent was not recorded (HTTP 503).', '- status: Connecting',
        '- heading "Privacy notice" [level=2]', '- paragraph: a long notice', '- form:', '  - textbox "Age"']


def test_replay_demo_selectors_exist_in_the_dashboard_source():
    """The demo drives the real dashboard by ids, test ids and button names: fail here when the UI renames one."""
    src = "\n".join(p.read_text() for p in (REPO / "frontend" / "src").rglob("*.tsx") if ".test." not in p.name)
    wording = (REPO / "frontend" / "src" / "lib" / "wording.ts").read_text()
    every = "\n".join(p.read_text() for p in (REPO / "frontend" / "src").rglob("*.ts*") if ".test." not in p.name)
    demo = (DEMO / "replay_demo.py").read_text()
    for sel in re.findall(r'locator\("#([a-z-]+)"\)', demo):
        assert f'id="{sel}"' in src or (sel.startswith("device-") and "id={`device-${d}`}" in src), f"#{sel}"
    assert re.search(r"none:\s*'None'", wording), "device value 'none' must exist"
    for tid in re.findall(r'get_by_test_id\("([a-z-]+)"\)', demo):
        assert f'data-testid="{tid}"' in src, tid
    for name in ("Sign in", "Accept and continue", "Start spot-check", "Use public recordings only", "Live: receiving", "Speed"):
        assert name in every, name
    # What a new recording shows until its own result arrives. Without this wait the script read the result before it.
    assert "`Replaying ${replay.record} (" in src and 'f"Replaying {name} "' in demo
    assert "data-record={r.name}" in src and 'className="fhir-log"' in src.replace("'", '"')
