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
CRASH = "Guru Meditation Error: Core  1 panic'ed (Cache error).\n"


@pytest.fixture
def run(monkeypatch, tmp_path):
    """Give the outputs of the first, second, ... start. Returns the verdict and how many starts it took."""
    (tmp_path / "qemu.log").write_text("")

    def _run(*outputs):
        left = list(outputs)
        monkeypatch.setattr(fw, "emulate", lambda *_: left.pop(0))
        return fw.self_test("qemu", "image", tmp_path), len(outputs) - len(left)
    return _run


@pytest.fixture
def emulator(monkeypatch, tmp_path):
    """An emulator that prints the given text at once. Returns what emulate() makes of it, and the command it ran."""
    def _emulator(text):
        started = []

        class Process:
            def __init__(self, cmd, **_):
                started.append(cmd)
                (tmp_path / "uart.log").write_text(text)

            def poll(self):
                return None

            kill = wait = poll

        monkeypatch.setattr(fw.subprocess, "Popen", Process)
        return fw.emulate("qemu", "image", tmp_path), started[0]
    return _emulator


def test_the_documented_mac_passes(run):
    assert run(START + PASS) == (True, 1)


def test_a_cache_error_before_the_sketchs_first_line_gets_one_more_start_and_is_logged(run, capsys):
    assert run(CRASH, START + PASS) == (True, 2)
    out = capsys.readouterr().out
    assert "NOTE" in out and CRASH in out
    assert run(CRASH, CRASH, START + PASS) == (False, 2), "one more, not until it passes"


@pytest.mark.parametrize("output", [
    START + PASS.replace(fw.KAT_MAC, "0" * 32),                             # another MAC, whatever the sketch says of it
    START + PASS.replace("PASS", "FAIL (check dev id and fs=250)"),
    START + CRASH,
    CRASH.replace("Cache error", "LoadProhibited"),
    "",
])
def test_anything_else_fails_at_once_and_shows_the_output(run, capsys, output):
    assert run(output, START + PASS) == (False, 1)
    assert output in capsys.readouterr().out


def test_the_first_line_is_what_the_sketch_prints_first():
    setup = re.search(r"^void setup\(\) \{\n(.*?)^\}", fw.SKETCH.read_text(encoding="utf-8"), flags=re.M | re.S)[1]
    assert re.search(r'Serial\.print\w*\("([^"]*)', setup)[1].startswith(fw.FIRST_LINE)


def test_the_emulator_starts_without_its_watchdog(emulator):
    text, cmd = emulator(START + PASS)
    assert text == START + PASS
    assert "driver=timer.esp32.timg,property=wdt_disable,value=true" in cmd


def test_what_the_chip_prints_after_a_crash_and_restart_does_not_count(emulator):
    text, _ = emulator(START + CRASH + "Rebooting\n" + START + PASS)
    assert text == START + CRASH


def test_importing_the_script_leaves_the_search_path_alone():
    """scripts/ and backend/ both have a reference_validation.py: with scripts/ first, other tests load the wrong one."""
    assert "sys.path" not in (ROOT / "scripts/firmware_build.py").read_text(encoding="utf-8")
