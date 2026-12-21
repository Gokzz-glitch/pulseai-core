"""Full frame check: reasons, production vs development, topic binding, rate cap, boot replay, counters."""
import os

import pytest

import device_auth as da
from device_auth_helpers import KAT_KEY, kat_frame, key_n, signed_frame, write_keys

TOPIC = "pulseai/device-01/ecg"


class Clock:
    def __init__(self):
        self.t = 5000.0

    def __call__(self):
        return self.t


@pytest.fixture
def keys(tmp_path):
    return write_keys(tmp_path / "keys.json", {
        "device-01": (KAT_KEY, True), "device-02": (key_n(2), True), "device-off": (key_n(3), False)})


def make(keys, *, production=True, required=None, rate=20.0, burst=None, clock=None):
    clock = clock or Clock()
    store = da.DeviceKeyStore(keys, production=production, clock=clock)
    return da.DeviceAuthenticator(store, required=production if required is None else required,
                                  production=production, max_batches_per_s=rate, burst=burst, clock=clock), clock


def test_valid_frame_is_accepted_and_marked_authenticated(keys):
    a, _ = make(keys)
    r = a.check(kat_frame(), topic=TOPIC)
    assert (r.ok, r.reason, r.authenticated, r.device_id) == (True, da.OK, True, "device-01")


@pytest.mark.parametrize("over,reason", [
    ({"seq": 8}, da.BAD_MAC),
    ({"adc": [2048, 2051, 2060, 2075, 2050]}, da.BAD_MAC),
    ({"mac": "0" * 32}, da.BAD_MAC),
    ({"mac": None}, da.MAC_MISSING),
    ({"mac": ""}, da.MAC_MISSING),
    ({"mac": "XYZ"}, da.MAC_MALFORMED),
    ({"mac": 7}, da.MAC_MALFORMED),
    ({"seq": 1.5}, da.MALFORMED),
    ({"n": 4}, da.MALFORMED),
    ({"dev": "device-01|x"}, da.MALFORMED),
])
def test_production_rejection_reasons(keys, over, reason):
    a, _ = make(keys)
    r = a.check(kat_frame(**over), topic=TOPIC)
    assert (r.ok, r.reason) == (False, reason)


def test_frame_without_mac_key_at_all_is_mac_missing_in_production(keys):
    a, _ = make(keys)
    f = kat_frame()
    del f["mac"]
    assert a.check(f, topic=TOPIC).reason == da.MAC_MISSING


def test_unknown_and_disabled_devices_have_distinct_reasons(keys):
    a, _ = make(keys)
    unknown = signed_frame(key_n(9), dev="device-99")
    assert a.check(unknown, topic="pulseai/device-99/ecg").reason == da.UNKNOWN_DEVICE
    off = signed_frame(key_n(3), dev="device-off")
    assert a.check(off, topic="pulseai/device-off/ecg").reason == da.DISABLED_DEVICE
    assert da.UNKNOWN_DEVICE != da.DISABLED_DEVICE != da.BAD_MAC


def test_valid_mac_for_a_revoked_device_is_still_refused_and_revocation_hot_reloads(tmp_path):
    p = write_keys(tmp_path / "k.json", {"device-01": (KAT_KEY, True)})
    a, clock = make(p)
    assert a.check(kat_frame(), topic=TOPIC).ok
    write_keys(p, {"device-01": (KAT_KEY, False)})
    os.utime(p, ns=(1, 9_000_000_000))
    clock.t += 5
    assert a.check(kat_frame(seq=8, mac=signed_frame(KAT_KEY, seq=8)["mac"]), topic=TOPIC).reason == da.DISABLED_DEVICE


def test_wrong_key_for_the_claimed_device_is_bad_mac(keys):
    a, _ = make(keys)
    forged = signed_frame(key_n(2))  # device-02's key used to claim device-01
    assert a.check(forged, topic=TOPIC).reason == da.BAD_MAC


@pytest.mark.parametrize("topic", [
    "pulseai/device-02/ecg", "pulseai/device-01/ecg/x", "pulseai/#", "pulseai/+/ecg", "x/device-01/ecg", "", "pulseai/device-01",
])
def test_topic_must_name_the_same_device_as_the_frame(keys, topic):
    a, _ = make(keys)
    assert a.check(kat_frame(), topic=topic).reason == da.TOPIC_MISMATCH


def test_topic_missing_is_refused_when_mac_is_required(keys):
    a, _ = make(keys)
    assert a.check(kat_frame()).reason == da.TOPIC_MISSING
    assert a.check(kat_frame(topic=TOPIC)).ok  # a topic carried on the frame is honoured


def test_key_store_unavailable_is_its_own_reason(tmp_path):
    p = tmp_path / "k.json"
    p.write_text("not json")
    os.chmod(p, 0o600)
    a, _ = make(str(p))
    assert a.check(kat_frame(), topic=TOPIC).reason == da.KEY_STORE_UNAVAILABLE
    assert any("unavailable" in x for x in a.startup_problems())
    a2, _ = make(None)
    assert a2.check(kat_frame(), topic=TOPIC).reason == da.KEY_STORE_UNAVAILABLE


def test_startup_problems_empty_when_a_key_is_loaded(keys):
    a, _ = make(keys)
    assert a.startup_problems() == []


# ---- development behaviour -------------------------------------------------------------------
def test_dev_without_mac_requirement_accepts_unauthenticated_frames(keys):
    a, _ = make(keys, production=False, required=False)
    f = kat_frame()
    del f["mac"]
    r = a.check(f, topic=TOPIC)
    assert (r.ok, r.reason, r.authenticated) == (True, da.DEV_UNAUTHENTICATED, False)
    unknown = kat_frame(dev="lab-bench")
    assert a.check(unknown, topic="pulseai/lab-bench/ecg").reason == da.DEV_UNAUTHENTICATED


def test_dev_still_rejects_a_wrong_mac_a_revoked_device_and_a_topic_mismatch(keys):
    a, _ = make(keys, production=False, required=False)
    assert a.check(kat_frame(seq=9), topic=TOPIC).reason == da.BAD_MAC
    assert a.check(signed_frame(key_n(3), dev="device-off"), topic="pulseai/device-off/ecg").reason == da.DISABLED_DEVICE
    assert a.check(kat_frame(), topic="pulseai/device-02/ecg").reason == da.TOPIC_MISMATCH
    assert a.check(kat_frame(mac="nothex"), topic=TOPIC).reason == da.MAC_MALFORMED
    assert a.check(kat_frame(), topic=TOPIC).reason == da.OK  # good MAC verifies even though not required


def test_dev_require_flag_makes_mac_mandatory(keys):
    a, _ = make(keys, production=False, required=True)
    f = kat_frame()
    del f["mac"]
    assert a.check(f, topic=TOPIC).reason == da.MAC_MISSING
    assert a.check(signed_frame(key_n(8), dev="lab-bench"), topic="pulseai/lab-bench/ecg").reason == da.UNKNOWN_DEVICE


def test_from_env_production_forces_mac_and_dev_default_is_optional(keys):
    prod = da.DeviceAuthenticator.from_env({"PULSEAI_DEPLOYMENT_ENV": "production", "PULSEAI_DEVICE_KEYS_FILE": keys,
                                            "PULSEAI_REQUIRE_DEVICE_MAC": "0"})
    assert prod.required is True and prod.production is True
    dev = da.DeviceAuthenticator.from_env({})
    assert dev.required is False
    assert da.DeviceAuthenticator.from_env({"PULSEAI_REQUIRE_DEVICE_MAC": "1"}).required is True
    tuned = da.DeviceAuthenticator.from_env({"PULSEAI_DEVICE_MAX_BATCHES_PER_S": "7.5", "PULSEAI_DEVICE_KEYS_RELOAD_S": "x"})
    assert tuned.rate == 7.5 and tuned.store.reload_interval_s == da.DEFAULT_RELOAD_INTERVAL_S
    assert da.DeviceAuthenticator.from_env({"PULSEAI_DEVICE_MAX_BATCHES_PER_S": "bogus"}).rate == da.DEFAULT_MAX_BATCHES_PER_S


# ---- rate cap ---------------------------------------------------------------------------------
def test_default_rate_cap_is_20_batches_per_second(keys):
    a, clock = make(keys)
    assert a.rate == 20.0 and da.DEFAULT_MAX_BATCHES_PER_S == 20.0


def test_rate_cap_applies_per_device_and_refills(keys):
    a, clock = make(keys, rate=20.0, burst=20.0)
    ok = [a.check(signed_frame(KAT_KEY, seq=i), topic=TOPIC).ok for i in range(30)]
    assert ok == [True] * 20 + [False] * 10
    assert a.check(signed_frame(KAT_KEY, seq=31), topic=TOPIC).reason == da.RATE_LIMITED
    # the other device has its own budget
    assert a.check(signed_frame(key_n(2), dev="device-02", seq=0), topic="pulseai/device-02/ecg").ok
    clock.t += 0.5  # 10 tokens back at 20/s
    ok = [a.check(signed_frame(KAT_KEY, seq=100 + i), topic=TOPIC).ok for i in range(12)]
    assert ok == [True] * 10 + [False] * 2


def test_steady_20_per_second_is_never_limited(keys):
    a, clock = make(keys, rate=20.0)
    for i in range(200):
        clock.t += 0.05
        assert a.check(signed_frame(KAT_KEY, seq=i), topic=TOPIC).ok


def test_unauthenticated_flood_cannot_consume_a_real_devices_budget(keys):
    a, clock = make(keys, rate=20.0, burst=20.0)
    for i in range(500):
        assert a.check(kat_frame(seq=i, mac="0" * 32), topic=TOPIC).reason == da.BAD_MAC
    assert a.check(signed_frame(KAT_KEY, seq=1), topic=TOPIC).ok  # budget untouched by forged frames


def test_dev_unauthenticated_bucket_table_is_bounded(keys, monkeypatch):
    monkeypatch.setattr(da, "MAX_UNAUTH_BUCKETS", 16)
    a, _ = make(keys, production=False, required=False)
    for i in range(100):
        a.check(kat_frame(dev=f"bench-{i}", mac=None), topic=f"pulseai/bench-{i}/ecg")
    assert len(a._buckets) <= 17


# ---- boot replay -----------------------------------------------------------------------------
def test_replay_of_an_earlier_boot_is_rejected_after_the_device_rebooted(keys):
    a, _ = make(keys, rate=1000.0)
    old = signed_frame(KAT_KEY, boot=111, seq=3)
    assert a.check(old, topic=TOPIC).ok
    assert a.check(signed_frame(KAT_KEY, boot=222, seq=0), topic=TOPIC).ok          # reboot
    assert a.check(old, topic=TOPIC).reason == da.REPLAYED_BOOT                     # captured frame from boot 111
    assert a.check(signed_frame(KAT_KEY, boot=222, seq=1), topic=TOPIC).ok          # current boot unaffected
    assert a.check(signed_frame(KAT_KEY, boot=333, seq=0), topic=TOPIC).ok
    assert a.check(signed_frame(KAT_KEY, boot=222, seq=2), topic=TOPIC).reason == da.REPLAYED_BOOT


def test_forged_frames_cannot_poison_the_boot_history(keys):
    a, _ = make(keys, rate=1000.0)
    assert a.check(signed_frame(KAT_KEY, boot=111), topic=TOPIC).ok
    assert a.check(kat_frame(boot=999, mac="0" * 32), topic=TOPIC).reason == da.BAD_MAC
    assert a.check(signed_frame(KAT_KEY, boot=111, seq=1), topic=TOPIC).ok  # still on boot 111, not "rebooted"


def test_boot_history_is_bounded(keys):
    a, _ = make(keys, rate=10_000.0, burst=10_000.0)
    for b in range(da.BOOT_HISTORY + 5):
        assert a.check(signed_frame(KAT_KEY, boot=b), topic=TOPIC).ok
    assert len(a._boots["device-01"][1]) == da.BOOT_HISTORY
    # a boot older than the window is forgotten: documented residual, not a silent claim
    assert a.check(signed_frame(KAT_KEY, boot=0), topic=TOPIC).ok


# ---- counters and logging --------------------------------------------------------------------
def test_counters_are_plain_dicts_by_reason(keys):
    a, _ = make(keys)
    a.check(kat_frame(), topic=TOPIC)
    a.check(kat_frame(seq=9), topic=TOPIC)
    a.check(kat_frame(), topic="pulseai/device-02/ecg")
    a.check(signed_frame(key_n(9), dev="nobody"), topic="pulseai/nobody/ecg")
    a.check({"dev": 5}, topic=TOPIC)
    c = a.counters
    assert type(c) is dict and all(type(v) is int for v in c.values())
    assert (c[da.OK], c[da.BAD_MAC], c[da.TOPIC_MISMATCH], c[da.UNKNOWN_DEVICE], c[da.MALFORMED]) == (1, 1, 1, 1, 1)
    assert set(da.REJECT_REASONS) <= set(c)
    assert a.per_device["device-01"] == {"accepted": 1, "rejected": 2}
    assert "nobody" not in a.per_device  # unknown ids are attacker-controlled: aggregated only
    assert a.status()["counters"][da.OK] == 1


def test_rejection_logs_are_throttled_and_never_contain_secrets(keys, caplog):
    a, clock = make(keys)
    with caplog.at_level("WARNING", logger=da.logger.name):
        for i in range(50):
            a.check(kat_frame(seq=i, mac="0" * 32), topic=TOPIC)
    msgs = [r.getMessage() for r in caplog.records if "rejected" in r.getMessage()]
    assert len(msgs) == 1
    blob = " ".join(msgs)
    assert "0" * 32 not in blob and KAT_KEY.hex() not in blob and "2048" not in blob
    clock.t += 61
    with caplog.at_level("WARNING", logger=da.logger.name):
        a.check(kat_frame(seq=99, mac="0" * 32), topic=TOPIC)
    assert len([r for r in caplog.records if "rejected" in r.getMessage()]) == 2


def test_never_raises_on_hostile_input(keys):
    a, _ = make(keys)
    for frame in (None, 5, "x", [], {}, {"dev": "device-01", "adc": object()}, {"dev": "device-01", "adc": [object()] * 5}):
        r = a.check(frame, topic=TOPIC)
        assert r.ok is False


# ---- ingestion hook and singleton -----------------------------------------------------------
def test_ingestion_device_auth_hook_returns_ok_reason(monkeypatch, keys):
    import ingestion
    monkeypatch.setenv("PULSEAI_DEPLOYMENT_ENV", "production")
    monkeypatch.setenv("PULSEAI_DEVICE_KEYS_FILE", keys)
    da.reset_authenticator()
    try:
        assert ingestion.device_auth_hook(kat_frame(), topic=TOPIC) == (True, da.OK)
        assert ingestion.device_auth_hook(kat_frame(seq=1), topic=TOPIC) == (False, da.BAD_MAC)
        assert ingestion.device_auth_hook(kat_frame(), topic="pulseai/other/ecg") == (False, da.TOPIC_MISMATCH)
        assert da.rejected_counts()[da.BAD_MAC] == 1
    finally:
        da.reset_authenticator()


def test_default_development_environment_does_not_block_frames(monkeypatch):
    import ingestion
    for name in ("PULSEAI_DEPLOYMENT_ENV", "PULSEAI_DEVICE_KEYS_FILE", "PULSEAI_REQUIRE_DEVICE_MAC"):
        monkeypatch.delenv(name, raising=False)
    da.reset_authenticator()
    try:
        f = kat_frame()
        del f["mac"]
        assert ingestion.device_auth_hook(f, topic=TOPIC) == (True, da.DEV_UNAUTHENTICATED)
    finally:
        da.reset_authenticator()
