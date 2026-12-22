"""Key file loading, permission refusal in production, hot reload (mtime and SIGHUP)."""
import json
import os
import signal

import pytest

import device_auth as da
from device_auth_helpers import key_n, keys_json, write_keys

posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_loads_keys_and_reports_status(tmp_path):
    p = write_keys(tmp_path / "keys.json", {"device-01": (key_n(1), True), "device-02": (key_n(2), False)})
    s = da.DeviceKeyStore(p, production=True)
    assert s.available() and s.error is None
    assert s.get("device-01").enabled and not s.get("device-02").enabled
    assert s.get("device-03") is None
    st = s.status()
    assert st["devices"] == 2 and st["enabled_devices"] == 1 and st["loaded"]
    assert "key=" not in repr(s.get("device-01"))  # repr never shows key bytes
    assert key_n(1).hex() not in repr(s) + repr(s.get("device-01")) + json.dumps(st)


def test_no_path_means_unavailable_with_reason():
    s = da.DeviceKeyStore(None, production=True)
    assert not s.available() and "PULSEAI_DEVICE_KEYS_FILE" in s.error


@posix_only
@pytest.mark.parametrize("mode", [0o644, 0o666, 0o604, 0o620, 0o602])
def test_production_refuses_world_readable_or_group_writable_file(tmp_path, mode):
    p = write_keys(tmp_path / "keys.json", {"device-01": (key_n(1), True)}, mode=mode)
    s = da.DeviceKeyStore(p, production=True)
    assert not s.available()
    assert "too open" in s.error
    assert s.get("device-01") is None  # fail closed: no key served from an exposed file


@posix_only
@pytest.mark.parametrize("mode", [0o600, 0o640, 0o400])
def test_production_accepts_owner_or_group_read_only(tmp_path, mode):
    p = write_keys(tmp_path / "keys.json", {"device-01": (key_n(1), True)}, mode=mode)
    assert da.DeviceKeyStore(p, production=True).available()


@posix_only
def test_development_warns_but_loads_open_file(tmp_path, caplog):
    p = write_keys(tmp_path / "keys.json", {"device-01": (key_n(1), True)}, mode=0o644)
    with caplog.at_level("WARNING"):
        s = da.DeviceKeyStore(p, production=False)
    assert s.available()
    assert any("too open" in r.getMessage() for r in caplog.records)


@posix_only
def test_permission_failure_on_reload_clears_the_key_set_and_recovers_after_chmod(tmp_path):
    clock = Clock()
    p = write_keys(tmp_path / "keys.json", {"device-01": (key_n(1), True)})
    s = da.DeviceKeyStore(p, production=True, reload_interval_s=1.0, clock=clock)
    assert s.get("device-01")
    os.chmod(p, 0o666)  # chmod does not change mtime: reload must still notice via forced retry
    s.request_reload()
    assert s.get("device-01") is None and not s.available()
    os.chmod(p, 0o600)
    clock.t += 2
    assert s.get("device-01") is not None and s.available()  # retries every interval after a failure


@pytest.mark.parametrize("text", [
    "not json", "[]", "{}x", '{"device-01": "oops"}', '{"bad id": {"key_hex": "%s"}}' % ("ab" * 32),
    '{"device-01": {"key_hex": "abcd"}}', '{"device-01": {"key_hex": "%s"}}' % ("00" * 32),
    '{"device-01": {"key_hex": "%s", "enabled": "yes"}}' % ("ab" * 32),
    '{"device-01": {"key_hex": "%s"}}' % ("zz" * 32),
])
def test_malformed_files_are_rejected_whole(tmp_path, text):
    p = tmp_path / "keys.json"
    p.write_text(text)
    os.chmod(p, 0o600)
    s = da.DeviceKeyStore(str(p), production=True)
    assert not s.available() and s.error


def test_two_devices_sharing_a_key_are_refused(tmp_path):
    p = write_keys(tmp_path / "keys.json", {"device-01": (key_n(1), True), "device-02": (key_n(1), True)})
    s = da.DeviceKeyStore(p, production=True)
    assert not s.available() and "share a key" in s.error


def test_hot_reload_on_mtime_change_and_revocation(tmp_path):
    clock = Clock()
    p = write_keys(tmp_path / "keys.json", {"device-01": (key_n(1), True)})
    s = da.DeviceKeyStore(p, production=True, reload_interval_s=2.0, clock=clock)
    assert s.get("device-02") is None
    write_keys(p, {"device-01": (key_n(1), False), "device-02": (key_n(2), True)})
    os.utime(p, ns=(1, 2_000_000_000))  # force a new signature regardless of fs timestamp granularity
    assert s.get("device-02") is None  # inside the interval: no stat yet
    clock.t += 2.5
    assert s.get("device-02") is not None
    assert s.get("device-01").enabled is False
    assert s.reloads == 2


def test_bad_edit_keeps_last_good_keys_and_reports_error(tmp_path):
    clock = Clock()
    p = write_keys(tmp_path / "keys.json", {"device-01": (key_n(1), True)})
    s = da.DeviceKeyStore(p, production=True, reload_interval_s=1.0, clock=clock)
    with open(p, "w") as fh:
        fh.write("{ typo")
    os.utime(p, ns=(1, 3_000_000_000))
    clock.t += 2
    assert s.get("device-01") is not None  # availability: a typo must not take every device offline
    assert s.error and "JSON" in s.error and s.reload_failures == 1
    write_keys(p, {"device-01": (key_n(1), True), "device-03": (key_n(3), True)})
    os.utime(p, ns=(1, 4_000_000_000))
    clock.t += 2
    assert s.get("device-03") is not None and s.error is None


def test_missing_file_after_load_keeps_keys_and_recovers(tmp_path):
    clock = Clock()
    p = write_keys(tmp_path / "keys.json", {"device-01": (key_n(1), True)})
    s = da.DeviceKeyStore(p, production=True, reload_interval_s=1.0, clock=clock)
    os.rename(p, str(p) + ".bak")
    clock.t += 2
    assert s.get("device-01") is not None and s.error
    os.rename(str(p) + ".bak", p)
    clock.t += 2
    assert s.get("device-01") is not None and s.error is None


@pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="no SIGHUP on this OS")
def test_sighup_forces_reload_without_waiting_for_the_interval(tmp_path):
    clock = Clock()
    p = write_keys(tmp_path / "keys.json", {"device-01": (key_n(1), True)})
    s = da.DeviceKeyStore(p, production=True, reload_interval_s=3600.0, clock=clock)
    previous = signal.getsignal(signal.SIGHUP)
    try:
        assert da.install_sighup_reload(s) is True
        assert signal.getsignal(signal.SIGHUP) not in (signal.SIG_DFL, signal.SIG_IGN)  # never kill pytest
        write_keys(p, {"device-01": (key_n(1), True), "device-04": (key_n(4), True)})
        os.utime(p, ns=(1, 5_000_000_000))
        assert s.get("device-04") is None
        os.kill(os.getpid(), signal.SIGHUP)
        assert s.get("device-04") is not None
    finally:
        signal.signal(signal.SIGHUP, previous)


def test_sighup_install_is_refused_off_the_main_thread(tmp_path):
    import threading
    s = da.DeviceKeyStore(None)
    out = []
    t = threading.Thread(target=lambda: out.append(da.install_sighup_reload(s)))
    t.start()
    t.join()
    assert out == [False]


def test_fingerprint_is_stable_short_and_not_the_key():
    k = da.DeviceKey("device-01", key_n(1))
    assert len(k.fingerprint) == 8 and k.fingerprint == da.DeviceKey("x", key_n(1)).fingerprint
    assert k.fingerprint != da.DeviceKey("x", key_n(2)).fingerprint
    assert k.fingerprint not in key_n(1).hex()


def test_oversized_key_file_is_refused(tmp_path):
    p = tmp_path / "keys.json"
    p.write_text(" " * (da.MAX_KEY_FILE_BYTES + 10) + keys_json({"device-01": (key_n(1), True)}))
    os.chmod(p, 0o600)
    s = da.DeviceKeyStore(str(p), production=True)
    assert not s.available() and "larger" in s.error
