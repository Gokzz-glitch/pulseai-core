"""Supply chain: the hash-pinned lock files are complete, consistent with the requirement files and python 3.10."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCKS = {"runtime": ROOT / "backend" / "requirements.lock", "ci": ROOT / "requirements-ci.lock"}
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)")
HASH = re.compile(r"^\s*--hash=sha256:([0-9a-f]{64})\b")


def _norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def _parse(path):
    """name -> {version, hashes}; also returns the header comment text."""
    pkgs, cur, header = {}, None, []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = PIN.match(line)
        if m:
            cur = _norm(m.group(1))
            assert cur not in pkgs, f"{path.name}: duplicate entry {cur}"
            pkgs[cur] = {"version": m.group(2), "hashes": []}
            continue
        h = HASH.match(line)
        if h and cur:
            pkgs[cur]["hashes"].append(h.group(1))
        elif not pkgs and line.startswith("#"):
            header.append(line)
    return pkgs, "\n".join(header)


def _direct(path):
    out = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        m = PIN.match(raw.split(" #")[0].strip())
        if m:
            out[_norm(m.group(1))] = m.group(2)
    return out


def test_every_locked_package_has_sha256_hashes():
    for label, path in LOCKS.items():
        pkgs, header = _parse(path)
        assert len(pkgs) >= 20, f"{label}: suspiciously small lock ({len(pkgs)} packages)"
        assert "--generate-hashes" in header, f"{label}: lock was not generated with hashes"
        assert "--python-version 3.10" in header, f"{label}: lock is not resolved for python 3.10"
        missing = [n for n, p in pkgs.items() if not p["hashes"]]
        assert not missing, f"{label}: packages without a sha256 hash: {missing}"


def test_runtime_lock_contains_every_direct_pin():
    pkgs, _ = _parse(LOCKS["runtime"])
    for name, version in _direct(ROOT / "backend" / "requirements.txt").items():
        assert name in pkgs, f"{name} is pinned in backend/requirements.txt but missing from the lock"
        assert pkgs[name]["version"] == version, f"{name}: txt pins {version}, lock has {pkgs[name]['version']}"


def test_ci_lock_contains_every_ci_pin():
    pkgs, _ = _parse(LOCKS["ci"])
    for name, version in _direct(ROOT / "requirements-ci.txt").items():
        assert name in pkgs, f"{name} is pinned in requirements-ci.txt but missing from requirements-ci.lock"
        assert pkgs[name]["version"] == version, f"{name}: txt pins {version}, lock has {pkgs[name]['version']}"


def test_test_tooling_is_not_in_the_runtime_lock():
    pkgs, _ = _parse(LOCKS["runtime"])
    assert "pytest" not in pkgs, "the test runner must not ship in the runtime image"


def test_frozen_numeric_stack_in_locks():
    """See docs/security/dependency-management.md section 2 before touching these."""
    for label, path in LOCKS.items():
        pkgs, _ = _parse(path)
        if label == "runtime":
            assert pkgs["numpy"]["version"] == "1.26.4"
            assert pkgs["scipy"]["version"] == "1.13.1"
        else:
            for n, v in (("numpy", "1.26.4"), ("scipy", "1.13.1")):
                assert pkgs.get(n, {"version": v})["version"] == v
