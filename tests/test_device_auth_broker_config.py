"""Static checks of deploy/mosquitto (always run) plus a live-broker run when mosquitto/openssl/paho exist."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MQ = ROOT / "deploy" / "mosquitto"


def directives(name):
    out = []
    for line in (MQ / name).read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            key, _, value = line.partition(" ")
            out.append((key, value.strip()))
    return out


def values(name, key):
    return [v for k, v in directives(name) if k == key]


def test_no_anonymous_access_and_authentication_files_are_configured():
    assert values("mosquitto.conf", "allow_anonymous") == ["false"]
    assert values("mosquitto.conf", "allow_zero_length_clientid") == ["false"]
    assert values("mosquitto.conf", "password_file") and values("mosquitto.conf", "acl_file")


def test_single_tls_listener_no_plaintext_no_websockets():
    assert values("mosquitto.conf", "listener") == ["8883"]
    assert values("mosquitto.conf", "protocol") == ["mqtt"]
    for key in ("cafile", "certfile", "keyfile"):
        assert len(values("mosquitto.conf", key)) == 1, key
    assert "1883" not in " ".join(values("mosquitto.conf", "listener"))
    assert "websockets" not in " ".join(values("mosquitto.conf", "protocol"))


def test_ecg_is_not_kept_at_rest_or_retained():
    assert values("mosquitto.conf", "persistence") == ["false"]
    assert values("mosquitto.conf", "retain_available") == ["false"]


def test_max_packet_size_leaves_margin_over_the_worst_case_frame_v2_batch():
    worst = {"v": 2, "dev": "d" * 32, "boot": 2**32 - 1, "seq": 2**32 - 1, "t0_us": 2**63 - 1, "fs": 1000, "n": 200,
             "lo": 1, "adc": [4095] * 200, "mac": "f" * 32}
    payload = len(json.dumps(worst))  # with spaces: longer than any real firmware encoding
    topic = len("pulseai/" + "d" * 32 + "/ecg")
    packet = 1 + 4 + 2 + topic + 2 + payload  # fixed header, remaining length, topic, packet id (QoS 1), payload
    limit = int(values("mosquitto.conf", "max_packet_size")[0])
    assert packet <= limit, (packet, limit)
    assert limit <= 4096, "limit should stay small: it bounds what a stolen device credential can push"
    assert int(values("mosquitto.conf", "max_connections")[0]) <= 256
    assert int(values("mosquitto.conf", "max_queued_messages")[0]) <= 1000


def test_acl_devices_write_only_their_own_topic_and_the_backend_only_reads():
    acl = directives("acl.conf")
    assert ("pattern", "write pulseai/%u/ecg") in acl
    assert not [1 for k, v in acl if k == "pattern" and not v.startswith("write ")], "devices must have no read pattern"
    # Everything before the first `user` line applies to every authenticated user: it must be that one pattern only.
    global_part = []
    for k, v in acl:
        if k == "user":
            break
        global_part.append((k, v))
    assert global_part == [("pattern", "write pulseai/%u/ecg")]
    # The backend stanza is read-only and not wildcard-everything.
    idx = [i for i, (k, v) in enumerate(acl) if k == "user"]
    assert [acl[i][1] for i in idx] == ["pulseai-backend"]
    assert acl[idx[0] + 1:] == [("topic", "read pulseai/+/ecg")]


def test_gen_certs_script_parses_and_secrets_are_gitignored():
    bash = shutil.which("bash")
    assert bash and subprocess.run([bash, "-n", str(MQ / "gen_certs.sh")]).returncode == 0
    ignored = (MQ / ".gitignore").read_text().split()
    for pattern in ("certs/", "passwd", "*.key"):
        assert pattern in ignored


needs_openssl = pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl command not available")


def _gen_certs(out, **env):
    return subprocess.run(["bash", str(MQ / "gen_certs.sh"), "-o", str(out), "-n", "broker.test", "-n", "broker"],
                          env={**os.environ, "CA_KEY_BITS": "2048", **env}, capture_output=True, text=True, timeout=60)


@needs_openssl
def test_certificates_do_not_take_extensions_from_the_hosts_openssl_configuration(tmp_path):
    """OpenSSL 1.1.1 (Ubuntu 20.04, Debian 11) added the host's CA extensions to ours. The CA then had
    basicConstraints twice, the script reported success, and every TLS client refused the broker."""
    conf = tmp_path / "host.cnf"
    conf.write_text("[req]\ndistinguished_name=dn\nx509_extensions=v3_ca\n[dn]\n"
                    "[v3_ca]\nbasicConstraints=critical,CA:true\nnsComment=from-the-host\n")
    r = _gen_certs(tmp_path / "certs", OPENSSL_CONF=str(conf))
    assert r.returncode == 0, r.stderr
    text = subprocess.run(["openssl", "x509", "-in", str(tmp_path / "certs/ca.crt"), "-noout", "-text"],
                          capture_output=True, text=True, check=True).stdout
    assert "from-the-host" not in text
    assert text.count("X509v3 Basic Constraints: critical") == 1 and "CA:TRUE, pathlen:0" in text
    assert "Certificate Sign, CRL Sign" in text and "Subject Key Identifier" in text


@needs_openssl
def test_gen_certs_fails_when_clients_would_refuse_the_result(tmp_path):
    out = tmp_path / "certs"
    out.mkdir()
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(out / "ca.key"),
                    "-out", str(out / "ca.crt"), "-subj", "/CN=not a CA", "-addext", "keyUsage=critical,digitalSignature"],
                   check=True, capture_output=True, timeout=60)
    r = _gen_certs(out)
    assert r.returncode != 0
    assert "clients will refuse server.crt" in r.stderr


def _have_live_prereqs():
    try:
        import paho.mqtt.client  # noqa: F401
    except ImportError:
        return False
    return bool(shutil.which("mosquitto") and shutil.which("openssl"))


@pytest.mark.skipif(not _have_live_prereqs(), reason="needs mosquitto, openssl and paho-mqtt (UNVERIFIED where absent)")
def test_live_mosquitto_enforces_auth_acl_size_and_tls_floor():
    r = subprocess.run([sys.executable, str(MQ / "verify_broker.py")], capture_output=True, text=True, timeout=90)
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr[-500:]
    assert "FAIL" not in r.stdout
    assert "anonymous connection is rejected" in r.stdout
