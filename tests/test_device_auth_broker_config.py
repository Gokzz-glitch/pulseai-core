"""Static checks of deploy/mosquitto (always run) plus a live-broker run when mosquitto/openssl/paho exist."""
import json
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
