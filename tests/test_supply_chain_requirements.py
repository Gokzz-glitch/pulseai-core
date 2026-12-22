"""Supply chain: direct requirement files are exact pins and the frozen numeric stack cannot drift silently."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "backend" / "requirements.txt"
CI = ROOT / "requirements-ci.txt"
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([0-9][A-Za-z0-9.+!_-]*)$")


def _lines(path):
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split(" #")[0].strip()
        if line and not line.startswith("#"):
            yield line


def _pins(path):
    return {re.sub(r"[-_.]+", "-", m.group(1)).lower(): m.group(2)
            for m in (PIN.match(line) for line in _lines(path)) if m}


def test_every_requirement_is_an_exact_pin():
    for path in (RUNTIME, CI):
        lines = list(_lines(path))
        assert lines, f"{path} has no requirements"
        bad = [line for line in lines if not PIN.match(line)]
        assert not bad, f"{path.name}: not an exact == pin (ranges, extras, URLs, -r includes are refused): {bad}"


def test_ci_pins_match_runtime_pins():
    runtime, ci = _pins(RUNTIME), _pins(CI)
    shared = sorted(set(runtime) & set(ci))
    assert shared, "expected the CI file to repeat at least the API stack pins"
    mismatched = {n: (runtime[n], ci[n]) for n in shared if runtime[n] != ci[n]}
    assert not mismatched, f"runtime vs CI version differs: {mismatched}"


def test_frozen_numeric_stack_pins():
    """numpy/scipy belong to the frozen rhythm algorithm: the published AF/QRS numbers were measured with these exact
    versions. Changing this test is allowed only together with a re-run of tests/test_rhythm_safety.py,
    tests/test_replay.py AND the reference reproduction (see docs/security/dependency-management.md section 2)."""
    runtime = _pins(RUNTIME)
    assert runtime.get("numpy") == "1.26.4"
    assert runtime.get("scipy") == "1.13.1"
