"""Frame v2 MAC (CONTRACTS C2): known-answer vector, tamper detection, constant-time compare."""
import copy

import pytest

import device_auth as da
from device_auth_helpers import KAT_KEY, KAT_MAC, KAT_MSG, independent_mac, kat_frame, key_n


def test_known_answer_vector():
    f = kat_frame()
    assert da.canonical_message(f) == KAT_MSG
    assert da.compute_mac(KAT_KEY, f) == KAT_MAC
    assert da.verify_mac(KAT_KEY, f) is True


def test_matches_independent_implementation_on_random_shapes():
    import random
    rng = random.Random(14)
    for _ in range(25):
        n = rng.randint(1, 200)
        f = kat_frame(seq=rng.randint(0, 2**32 - 1), boot=rng.randint(0, 2**32 - 1), n=n,
                      t0_us=rng.randint(0, 2**40), fs=rng.choice([125, 250, 500, 1000]),
                      adc=[rng.randint(0, 4095) for _ in range(n)])
        key = key_n(rng.randint(0, 1000))
        assert da.compute_mac(key, f) == independent_mac(key, f)


def test_lo_and_v_and_extra_keys_are_not_covered():
    f = kat_frame(lo=1, v=2, extra="x")
    assert da.verify_mac(KAT_KEY, f)  # leads-off bit may only make a strip worse: fail-safe, not authenticated


@pytest.mark.parametrize("field,value", [
    ("dev", "device-02"),
    ("boot", 305419897),
    ("seq", 8),
    ("t0_us", 1234568),
    ("fs", 500),
])
def test_tampering_with_any_scalar_field_is_rejected(field, value):
    f = kat_frame(**{field: value})
    assert da.verify_mac(KAT_KEY, f) is False


def test_tampering_with_n_is_rejected():
    f = kat_frame(n=4, adc=[2048, 2051, 2060, 2075])  # consistent n/adc, but a different message
    assert da.verify_mac(KAT_KEY, f) is False


@pytest.mark.parametrize("index", range(5))
def test_tampering_with_any_single_adc_sample_is_rejected(index):
    f = kat_frame()
    f["adc"] = list(f["adc"])
    f["adc"][index] ^= 1
    assert da.verify_mac(KAT_KEY, f) is False


def test_reordered_or_appended_samples_are_rejected():
    assert not da.verify_mac(KAT_KEY, kat_frame(adc=[2051, 2048, 2060, 2075, 2049]))
    assert not da.verify_mac(KAT_KEY, kat_frame(adc=[2048, 2051, 2060, 2075, 2049, 0], n=6))


def test_wrong_key_is_rejected():
    assert da.verify_mac(key_n(1), kat_frame()) is False


def test_flipping_any_mac_nibble_is_rejected():
    for i in range(len(KAT_MAC)):
        bad = KAT_MAC[:i] + ("0" if KAT_MAC[i] != "0" else "1") + KAT_MAC[i + 1:]
        assert not da.verify_mac(KAT_KEY, kat_frame(mac=bad))


@pytest.mark.parametrize("mac", [None, "", KAT_MAC.upper(), KAT_MAC[:-2], KAT_MAC + "00", "zz" * 16, 12345, b"x" * 32])
def test_malformed_mac_is_rejected_without_raising(mac):
    assert da.verify_mac(KAT_KEY, kat_frame(mac=mac)) is False


@pytest.mark.parametrize("over", [
    {"seq": 7.0}, {"seq": True}, {"seq": -1}, {"seq": 2**32}, {"boot": "305419896"}, {"t0_us": 1.5},
    {"fs": 100}, {"fs": 1001}, {"dev": "dev|x"}, {"dev": "a" * 33}, {"dev": ""}, {"dev": "device-01\n"},
    {"n": 6}, {"adc": [2048, 2051, 4096, 2075, 2049]}, {"adc": [2048, 2051, -1, 2075, 2049]},
    {"adc": [2048, 2051, 2060.0, 2075, 2049]}, {"adc": [2048, 2051, True, 2075, 2049]}, {"adc": "2048"},
    {"n": 201, "adc": [1] * 201},
])
def test_fields_that_would_change_the_canonical_string_are_refused(over):
    f = kat_frame(**over)
    assert da.fields_problem(f) is not None
    assert da.verify_mac(KAT_KEY, f) is False
    with pytest.raises(ValueError):
        da.canonical_message(f)


def test_object_frames_work_like_dict_frames():
    class F:
        pass

    o = F()
    for k, v in kat_frame().items():
        setattr(o, k, v)
    assert da.verify_mac(KAT_KEY, o) is True
    assert da.canonical_message(o) == KAT_MSG


def test_verify_uses_hmac_compare_digest(monkeypatch):
    calls = []
    real = da.hmac.compare_digest

    def spy(a, b):
        calls.append((type(a), type(b), len(a), len(b)))
        return real(a, b)

    monkeypatch.setattr(da.hmac, "compare_digest", spy)
    assert da.verify_mac(KAT_KEY, kat_frame())
    assert da.verify_mac(KAT_KEY, kat_frame(seq=9)) is False
    assert calls == [(bytes, bytes, 16, 16)] * 2


def test_mac_comparison_never_uses_plain_equality_on_the_mac():
    """Source guard on the one function that compares MACs: no ==/!= on the mac or expected digest."""
    import inspect
    import re
    src = inspect.getsource(da.verify_mac)
    assert not re.search(r"\b(mac|expected)\s*(==|!=)", src)
    assert "compare_digest" in src


def test_verify_does_not_mutate_the_frame():
    f = kat_frame()
    before = copy.deepcopy(f)
    da.verify_mac(KAT_KEY, f)
    assert f == before


@pytest.mark.parametrize("topic,expected", [
    ("pulseai/device-01/ecg", "device-01"), ("pulseai/a/ecg", "a"),
    ("pulseai/device-01/ecg/", None), ("pulseai/device-01", None), ("pulseai/+/ecg", None),
    ("pulseai/#", None), ("other/device-01/ecg", None), ("pulseai//ecg", None), ("pulseai/x y/ecg", None),
    (None, None), (b"pulseai/device-01/ecg", None), ("pulseai/" + "a" * 33 + "/ecg", None),
])
def test_topic_device_parsing(topic, expected):
    assert da.topic_device(topic) == expected
