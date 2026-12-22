"""Supply chain: the SOUP register covers every locked package and its generated tables are not stale."""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REGISTER = ROOT / "docs" / "regulatory" / "soup-register.md"
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==")


def _norm_text(text):
    return re.sub(r"[-_.]+", "-", text).lower()


def _locked_names():
    names = set()
    for lock in (ROOT / "backend" / "requirements.lock", ROOT / "requirements-ci.lock"):
        for line in lock.read_text(encoding="utf-8").splitlines():
            m = PIN.match(line)
            if m:
                names.add(re.sub(r"[-_.]+", "-", m.group(1)).lower())
    return names


def test_every_locked_package_is_in_the_register():
    text = _norm_text(REGISTER.read_text(encoding="utf-8"))
    names = _locked_names()
    assert len(names) >= 50
    missing = [n for n in sorted(names)
               if not re.search(r"(?<![a-z0-9-])" + re.escape(n) + r"(?![a-z0-9-])", text)]
    assert not missing, f"locked packages with no SOUP register entry: {missing}"


def test_generated_register_blocks_are_current():
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "deps" / "render_soup_tables.py"), "--check"],
                       capture_output=True, text=True, cwd=ROOT, timeout=30)
    assert r.returncode == 0, "register is stale; run python scripts/deps/render_soup_tables.py\n" + r.stdout + r.stderr


def test_firmware_libraries_are_listed_and_marked_unverified():
    text = REGISTER.read_text(encoding="utf-8")
    start = text.index("## 6. Firmware")
    end = text.index("\n## ", start + 5)
    section = text[start:end]
    for lib in ("PubSubClient", "WiFi", "mbedTLS", "BluetoothSerial"):
        assert lib in section, f"firmware library {lib} missing from register section 6"
    assert section.count("UNVERIFIED") >= 4, "unpinned firmware versions must be marked UNVERIFIED"


def test_register_does_not_claim_conformity():
    text = REGISTER.read_text(encoding="utf-8").lower()
    for banned in ("certified", "compliant with", "production-ready"):
        assert banned not in text.replace("does not claim conformity", ""), banned
