"""Every setting the ESP32 sketch reads exists in both files a board can get its settings from:
hardware/secrets.h.example and the header scripts/provision_device.py writes. No compiler needed."""
import re
import subprocess
import sys

import pytest

from conftest import ROOT

sys.path.append(str(ROOT / "scripts"))
import provision_device as pd  # noqa: E402

SKETCH = ROOT / "hardware" / "AD8232_ESP32_MQTT.ino"
SWITCHES = {"PULSEAI_LEGACY_OUTPUTS", "PULSEAI_SELFTEST"}   # compiler flags, not settings
CERT = "-----BEGIN CERTIFICATE-----\n" + "QUJD" * 16 + "\nREVG\n-----END CERTIFICATE-----\n"


def settings_the_sketch_reads():
    code = re.sub(r"//[^\n]*", "", SKETCH.read_text())
    code = re.sub(r'"(?:[^"\\]|\\.)*"', '""', code)         # names inside messages do not count
    return set(re.findall(r"\bPULSEAI_[A-Z0-9_]+\b", code)) - SWITCHES


def defined(header):
    return set(re.findall(r"(?m)^#define (PULSEAI_[A-Z0-9_]+)\b", header))


def test_the_example_defines_exactly_what_the_sketch_reads():
    assert defined((ROOT / "hardware" / "secrets.h.example").read_text()) == settings_the_sketch_reads()


def test_the_provisioned_header_defines_exactly_what_the_sketch_reads():
    header = pd.firmware_header("device-01", bytes(range(32)), "pw", "broker.example.org", 8883)
    assert defined(header) == settings_the_sketch_reads()


def value(header, name):
    """What the C compiler makes of a (possibly multi-line) string setting."""
    body = re.search(rf"(?m)^#define {name}\b((?:[^\n]*\\\n)*[^\n]*)", header).group(1)
    return "".join(re.findall(r'"((?:[^"\\]|\\.)*)"', body.split("//")[0])).replace("\\n", "\n")


def test_the_ca_certificate_goes_into_the_header_unchanged(tmp_path):
    (tmp_path / "ca.crt").write_text("subject=CN = my CA\n" + CERT)      # openssl may write text above the PEM
    rc = pd.main(["--keys-file", str(tmp_path / "keys.json"), "--device-id", "device-01", "--secrets-h",
                  str(tmp_path / "secrets.h"), "--mqtt-host", "broker.example.org", "--ca-file", str(tmp_path / "ca.crt")])
    assert rc == 0
    assert value((tmp_path / "secrets.h").read_text(), "PULSEAI_MQTT_CA_CERT") == CERT


@pytest.mark.parametrize("content", [CERT + "-----BEGIN PRIVATE KEY-----\nQUJD\n-----END PRIVATE KEY-----\n", "not a certificate"])
def test_a_private_key_or_a_wrong_file_is_refused_and_nothing_is_written(tmp_path, content, capsys):
    (tmp_path / "ca.key").write_text(content)
    rc = pd.main(["--keys-file", str(tmp_path / "keys.json"), "--device-id", "device-01", "--secrets-h",
                  str(tmp_path / "secrets.h"), "--ca-file", str(tmp_path / "ca.key")])
    assert rc == 1 and "QUJD" not in capsys.readouterr().err
    assert not (tmp_path / "secrets.h").exists() and not (tmp_path / "keys.json").exists()


def test_what_is_still_missing_is_named(tmp_path):
    def run(*extra):
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / "provision_device.py"), "--keys-file", str(tmp_path / "keys.json"),
                            "--device-id", "device-01", "--secrets-h", str(tmp_path / "secrets.h"), "--force", *extra],
                           capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stderr
        return next(ln for ln in r.stderr.splitlines() if ln.startswith("still to fill in"))
    (tmp_path / "ca.crt").write_text(CERT)
    line = run()
    assert "Wi-Fi" in line and "--ca-file" in line and "--mqtt-host" in line
    line = run("--rotate", "--ca-file", str(tmp_path / "ca.crt"), "--mqtt-host", "broker.example.org")
    assert "Wi-Fi" in line and "--ca-file" not in line and "--mqtt-host" not in line
