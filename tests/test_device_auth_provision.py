"""scripts/provision_device.py: key file, firmware header, mosquitto passwd line, revoke, list."""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import device_auth as da

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import provision_device as pd  # noqa: E402

posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")


def run(*argv):
    return pd.main([str(a) for a in argv])


@pytest.fixture
def paths(tmp_path):
    return {"keys": tmp_path / "keys.json", "passwd": tmp_path / "passwd", "h": tmp_path / "secrets.h"}


def provision(paths, dev="device-01", *extra):
    return run("--keys-file", paths["keys"], "--passwd-file", paths["passwd"], "--secrets-h", paths["h"],
               "--device-id", dev, *extra)


def test_provision_writes_a_key_file_the_backend_accepts(paths):
    assert provision(paths) == 0
    keys = da.parse_key_file_text(paths["keys"].read_text())
    k = keys["device-01"]
    assert k.enabled and len(k.key) == 32 and k.created.endswith("Z")
    store = da.DeviceKeyStore(str(paths["keys"]), production=True)  # permission check included
    assert store.available() and store.get("device-01").key == k.key


@posix_only
def test_files_are_0600_and_no_temp_files_are_left(paths):
    provision(paths)
    for name in ("keys", "passwd", "h"):
        assert paths[name].stat().st_mode & 0o777 == 0o600, name
    assert not [p for p in paths["keys"].parent.iterdir() if p.name.startswith(".prov-")]


@posix_only
def test_group_read_survives_an_update(paths):
    """The containers read both files through a group (0640); provisioning must not lock them out."""
    provision(paths)
    gid = 10001 if os.geteuid() == 0 else os.getegid()
    for name in ("keys", "passwd"):
        os.chown(paths[name], -1, gid)
        os.chmod(paths[name], 0o640)
    provision(paths, "device-02", "--force")
    for name in ("keys", "passwd"):
        st = paths[name].stat()
        assert (st.st_mode & 0o777, st.st_gid) == (0o640, gid), name


def test_key_is_random_per_device_and_unique(paths):
    provision(paths, "device-01")
    provision(paths, "device-02", "--force")
    keys = da.parse_key_file_text(paths["keys"].read_text())
    assert keys["device-01"].key != keys["device-02"].key


def test_firmware_header_carries_the_same_key_and_the_mqtt_identity(paths):
    provision(paths)
    key = da.parse_key_file_text(paths["keys"].read_text())["device-01"].key
    h = paths["h"].read_text()
    body = re.search(r"PULSEAI_DEVICE_KEY\[32\] = \{(.*?)\};", h, re.S).group(1)
    assert bytes(int(x, 16) for x in re.findall(r"0x([0-9a-f]{2})", body)) == key
    assert '#define PULSEAI_DEVICE_ID "device-01"' in h
    assert '#define PULSEAI_MQTT_USER "device-01"' in h
    assert '#define PULSEAI_MQTT_TOPIC "pulseai/device-01/ecg"' in h
    assert "Never commit" in h


def test_mqtt_password_matches_the_passwd_line_and_is_not_stored_in_clear(paths):
    provision(paths)
    pw = re.search(r'PULSEAI_MQTT_PASS "([^"]+)"', paths["h"].read_text()).group(1)
    assert len(pw) >= 24
    line = paths["passwd"].read_text().strip()
    user, hashed = line.split(":", 1)
    assert user == "device-01" and hashed.startswith("$7$101$")
    assert pd.mosquitto_check(pw, hashed) and not pd.mosquitto_check(pw + "x", hashed)
    assert pw not in paths["passwd"].read_text() and pw not in paths["keys"].read_text()


def test_mosquitto_hash_format_and_salting():
    a, b = pd.mosquitto_hash("pw"), pd.mosquitto_hash("pw")
    assert a != b  # random salt
    tag, iters, salt, digest = a.split("$")[1:]
    assert (tag, iters) == ("7", "101") and len(__import__("base64").b64decode(salt)) == 12
    assert len(__import__("base64").b64decode(digest)) == 64
    assert pd.mosquitto_check("pw", a) and not pd.mosquitto_check("pw2", a)
    assert not pd.mosquitto_check("pw", "garbage") and not pd.mosquitto_check("pw", "$6$1$a$b")


@pytest.mark.skipif(shutil.which("mosquitto_passwd") is None, reason="mosquitto_passwd not installed")
def test_hash_verifier_accepts_a_line_made_by_the_real_mosquitto_passwd(tmp_path):
    f = tmp_path / "ref"
    subprocess.run(["mosquitto_passwd", "-b", "-c", str(f), "u1", "pw-Test_1"], check=True, capture_output=True)
    hashed = f.read_text().strip().split(":", 1)[1]
    assert pd.mosquitto_check("pw-Test_1", hashed) and not pd.mosquitto_check("nope", hashed)


def test_existing_device_needs_rotate_and_rotate_replaces_the_key(paths):
    provision(paths)
    old = da.parse_key_file_text(paths["keys"].read_text())["device-01"].key
    old_line = paths["passwd"].read_text()
    assert run("--keys-file", paths["keys"], "--device-id", "device-01") == 1
    assert provision(paths, "device-01", "--rotate", "--force") == 0
    new = da.parse_key_file_text(paths["keys"].read_text())["device-01"].key
    assert new != old
    assert paths["passwd"].read_text() != old_line and paths["passwd"].read_text().count("device-01:") == 1
    assert "rotated" in json.loads(paths["keys"].read_text())["device-01"]
    assert run("--keys-file", paths["keys"], "--device-id", "never-provisioned", "--rotate") == 1


def test_secrets_header_is_not_overwritten_without_force(paths):
    provision(paths)
    first = paths["h"].read_text()
    before = (paths["keys"].read_text(), paths["passwd"].read_text())
    assert provision(paths, "device-02") == 1  # --secrets-h already exists
    assert paths["h"].read_text() == first
    # nothing else changed: a key must never be persisted without the operator getting to see it
    assert (paths["keys"].read_text(), paths["passwd"].read_text()) == before
    assert "device-02" not in paths["keys"].read_text()
    assert provision(paths, "device-02", "--force") == 0 and paths["h"].read_text() != first


@pytest.mark.parametrize("bad", ["", "a b", "dev/ice", "x" * 33, "dev|1", "pulseai-backend", "admin", "dëvice"])
def test_bad_or_reserved_device_ids_are_refused(paths, bad):
    assert run("--keys-file", paths["keys"], "--device-id", bad) == 1
    assert not paths["keys"].exists()


def test_revoke_disables_in_key_file_and_removes_the_broker_user(paths):
    provision(paths, "device-01")
    provision(paths, "device-02", "--force")
    assert run("--keys-file", paths["keys"], "--passwd-file", paths["passwd"], "--revoke", "device-01") == 0
    keys = da.parse_key_file_text(paths["keys"].read_text())
    assert keys["device-01"].enabled is False and keys["device-02"].enabled is True
    assert "revoked" in json.loads(paths["keys"].read_text())["device-01"]
    users = [ln.split(":")[0] for ln in paths["passwd"].read_text().splitlines()]
    assert users == ["device-02"]
    assert run("--keys-file", paths["keys"], "--revoke", "ghost") == 1


def test_revoked_device_is_refused_by_the_authenticator(paths):
    from device_auth_helpers import independent_mac, kat_frame
    provision(paths)
    key = da.parse_key_file_text(paths["keys"].read_text())["device-01"].key
    frame = kat_frame()
    frame["mac"] = independent_mac(key, frame)
    store = da.DeviceKeyStore(str(paths["keys"]), production=True)
    auth = da.DeviceAuthenticator(store, required=True, production=True)
    assert auth.check(frame, topic="pulseai/device-01/ecg").ok
    run("--keys-file", paths["keys"], "--revoke", "device-01")
    store.request_reload()
    assert auth.check(dict(frame, seq=8, mac=independent_mac(key, dict(frame, seq=8))),
                      topic="pulseai/device-01/ecg").reason == da.DISABLED_DEVICE


def test_list_never_prints_keys(paths, capsys):
    provision(paths, "device-01", "--note", "bench unit")
    key_hex = json.loads(paths["keys"].read_text())["device-01"]["key_hex"]
    capsys.readouterr()
    assert run("--keys-file", paths["keys"], "--list") == 0
    out = capsys.readouterr().out
    assert "device-01" in out and "bench unit" in out and "true" in out
    assert key_hex not in out and key_hex[:16] not in out


def test_stdout_mode_prints_header_and_passwd_line_but_stderr_has_the_banners(paths, capsys):
    assert run("--keys-file", paths["keys"], "--device-id", "device-01") == 0
    cap = capsys.readouterr()
    assert "PULSEAI_DEVICE_KEY" in cap.out and re.search(r"^device-01:\$7\$101\$", cap.out, re.M)
    assert "shown once" in cap.err and "topic write pulseai/device-01/ecg" in cap.err
    assert da.parse_key_file_text(paths["keys"].read_text())


def test_keys_file_is_required(monkeypatch, capsys):
    monkeypatch.delenv("PULSEAI_DEVICE_KEYS_FILE", raising=False)
    assert run("--list") == 2


def test_corrupt_existing_key_file_is_not_overwritten(paths):
    paths["keys"].write_text("{ not json")
    assert run("--keys-file", paths["keys"], "--device-id", "device-01") == 1
    assert paths["keys"].read_text() == "{ not json"


def test_cli_runs_as_a_script(paths):
    r = subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / "provision_device.py"), "--keys-file",
                        str(paths["keys"]), "--device-id", "device-01", "--secrets-h", str(paths["h"])],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert paths["h"].exists() and "PULSEAI_DEVICE_KEY" not in r.stdout + r.stderr
