"""scripts/firmware_build.py: what counts as a passed self-test, and when the emulator may be started a second time.

The emulator is replaced by its output here. The real one runs in the firmware step of cloudbuild.yaml."""
import re
import sys

import pytest

from conftest import ROOT

sys.path.append(str(ROOT / "scripts"))
import firmware_build as fw  # noqa: E402

START = fw.FIRST_LINE + ", frame v2\n"
PASS = f"SELFTEST mac={fw.KAT_MAC} PASS\n"
CRASH = "Guru Meditation Error: Core  1 panic'ed (Cache error).\nRebooting\n"


@pytest.fixture
def run(monkeypatch, tmp_path):
    """Give the outputs of the first, second, ... start. Returns the verdict and how many starts it took."""
    (tmp_path / "qemu.log").write_text("")

    def _run(*outputs):
        left = list(outputs)
        monkeypatch.setattr(fw, "emulate", lambda *_: left.pop(0))
        return fw.self_test("qemu", "image", tmp_path), len(outputs) - len(left)
    return _run


def test_the_documented_mac_passes(run):
    assert run(START + PASS) == (True, 1)


def test_a_crash_before_the_sketch_gets_one_more_start_and_is_logged(run, capsys):
    assert run(CRASH, START + PASS) == (True, 2)
    assert "NOTE" in capsys.readouterr().out
    assert run(CRASH, CRASH, START + PASS) == (False, 2), "one more, not until it passes"


@pytest.mark.parametrize("output", [
    START + PASS.replace(fw.KAT_MAC, "0" * 32),                             # another MAC, whatever the sketch says of it
    START + PASS.replace("PASS", "FAIL (check dev id and fs=250)"),
    START + CRASH,                                                          # the sketch itself crashed
    CRASH.replace("Cache error", "LoadProhibited"),
    "",
])
def test_anything_else_fails_at_once_and_shows_the_output(run, capsys, output):
    assert run(output, START + PASS) == (False, 1)
    assert output in capsys.readouterr().out


def test_the_first_line_is_what_the_sketch_prints_first():
    setup = re.search(r"^void setup\(\) \{\n(.*?)^\}", fw.SKETCH.read_text(encoding="utf-8"), flags=re.M | re.S)[1]
    assert re.search(r'Serial\.print\w*\("([^"]*)', setup)[1].startswith(fw.FIRST_LINE)


def test_the_emulator_starts_without_its_watchdog(monkeypatch, tmp_path):
    started = []

    class Emulator:
        def __init__(self, cmd, **_):
            started.append(cmd)
            (tmp_path / "uart.log").write_text(START + PASS)

        def poll(self):
            return None

        kill = wait = poll

    monkeypatch.setattr(fw.subprocess, "Popen", Emulator)
    assert fw.emulate("qemu", "image", tmp_path) == START + PASS
    assert "driver=timer.esp32.timg,property=wdt_disable,value=true" in started[0]
