"""Frame v2: strict parser, canonical MAC string, topic binding (contract C2)."""
import json

import pytest

import frames

KAT_KEY = bytes.fromhex("00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff")


def good(**over):
    d = {"v": 2, "dev": "device-01", "boot": 305419896, "seq": 7, "t0_us": 1234567, "fs": 250, "n": 5, "lo": 0,
         "adc": [2048, 2051, 2060, 2075, 2049], "mac": "7ee913e7cc38bfa9124787d48dfa60ab"}
    d.update(over)
    return d


def enc(d) -> bytes:
    return json.dumps(d, separators=(",", ":")).encode()


def test_known_answer_vector_canonical_string_and_mac():
    f = frames.parse_frame(enc(good()), topic_dev="device-01")
    assert frames.canonical_message(f) == b"v2|device-01|305419896|7|1234567|250|5|2048,2051,2060,2075,2049"
    assert frames.compute_mac(KAT_KEY, f) == "7ee913e7cc38bfa9124787d48dfa60ab"
    assert f.mac == frames.compute_mac(KAT_KEY, f)


def test_leads_off_bit_is_not_in_the_mac():
    a = frames.parse_frame(enc(good(lo=0)))
    b = frames.parse_frame(enc(good(lo=1)))
    assert frames.canonical_message(a) == frames.canonical_message(b)


def test_encode_parse_roundtrip():
    f = frames.parse_frame(enc(good()))
    assert frames.parse_frame(frames.encode_frame(f)) == f


def test_extreme_valid_frame_fits_the_payload_cap():
    adc = [4095] * 200
    d = good(dev="D" * 32, boot=2 ** 32 - 1, seq=2 ** 32 - 1, t0_us=2 ** 63 - 1, fs=1000, n=200, adc=adc)
    raw = enc(d)
    assert len(raw) < frames.MAX_PAYLOAD_BYTES
    assert frames.parse_frame(raw, topic_dev="D" * 32).n == 200


@pytest.mark.parametrize("payload,code", [
    (b"not json", "bad_json"),
    (b"[1,2,3]", "not_an_object"),
    (b"\xff\xfe{", "not_utf8"),
    (b"{" + b" " * 3000 + b"}", "payload_too_large"),
    (b"[" * 1500, "bad_json"),                                     # deep nesting must not crash the parser
    (b'{"v":2,"v":2}', "duplicate_key"),
    (enc(good())[:-1] + b',"seq":8}', "duplicate_key"),            # second seq could change what the MAC covers
    (enc(good()).replace(b'"fs":250', b'"fs":NaN'), "non_finite_number"),
    (enc({k: v for k, v in good().items() if k != "mac"}), "bad_keys"),
    (enc(good(extra=1)), "bad_keys"),
    (enc(good(v=3)), "unsupported_version"),
    (enc(good(v=True)), "unsupported_version"),
    (enc(good(v="2")), "unsupported_version"),
    (enc(good(dev="dev 01")), "bad_dev"),
    (enc(good(dev="a/b")), "bad_dev"),
    (enc(good(dev="")), "bad_dev"),
    (enc(good(dev="x" * 33)), "bad_dev"),
    (enc(good(dev=5)), "bad_dev"),
    (enc(good(boot=-1)), "bad_boot"),
    (enc(good(boot=2 ** 32)), "bad_boot"),
    (enc(good(boot=1.0)), "bad_boot"),
    (enc(good(seq=2 ** 32)), "bad_seq"),
    (enc(good(seq=True)), "bad_seq"),
    (enc(good(t0_us=-5)), "bad_t0_us"),
    (enc(good(t0_us=2 ** 63)), "bad_t0_us"),
    (enc(good(fs=124)), "bad_fs"),
    (enc(good(fs=1001)), "bad_fs"),
    (enc(good(fs=250.0)), "bad_fs"),
    (enc(good(n=0, adc=[])), "bad_n"),
    (enc(good(n=201, adc=[0] * 201)), "bad_n"),
    (enc(good(n=4)), "n_adc_mismatch"),
    (enc(good(lo=2)), "bad_lo"),
    (enc(good(lo=True)), "bad_lo"),
    (enc(good(adc=[2048, 2051, 2060, 2075, 4096])), "bad_adc"),
    (enc(good(adc=[2048, 2051, 2060, 2075, -1])), "bad_adc"),
    (enc(good(adc=[2048, 2051, 2060, 2075, 2049.0])), "bad_adc"),
    (enc(good(adc=[2048, 2051, 2060, 2075, "2049"])), "bad_adc"),
    (enc(good(adc="2048,2051")), "n_adc_mismatch"),
    (enc(good(mac="7EE913E7CC38BFA9124787D48DFA60AB")), "bad_mac_format"),
    (enc(good(mac="7ee913e7")), "bad_mac_format"),
    (enc(good(mac="g" * 32)), "bad_mac_format"),
    (enc(good(mac=None)), "bad_mac_format"),
])
def test_malformed_frames_are_rejected_with_a_reason(payload, code):
    with pytest.raises(frames.FrameError) as err:
        frames.parse_frame(payload)
    assert err.value.code == code


def test_dev_must_equal_the_topic_device():
    with pytest.raises(frames.FrameError) as err:
        frames.parse_frame(enc(good(dev="device-02")), topic_dev="device-01")
    assert err.value.code == "dev_topic_mismatch"


@pytest.mark.parametrize("topic,dev", [("pulseai/device-01/ecg", "device-01"), ("pulseai/A_b-9/ecg", "A_b-9")])
def test_topic_device_accepts_the_contract_topic(topic, dev):
    assert frames.topic_device(topic) == dev


@pytest.mark.parametrize("topic", [
    "pulseai/device-01", "pulseai/device-01/ecg/extra", "other/device-01/ecg", "pulseai/+/ecg", "pulseai/#",
    "pulseai//ecg", "pulseai/device-01/status", "pulseai/dev ice/ecg"])
def test_topic_device_rejects_other_shapes(topic):
    with pytest.raises(frames.FrameError):
        frames.topic_device(topic)


def test_str_payload_is_accepted_like_bytes():
    assert frames.parse_frame(enc(good()).decode()).seq == 7


def test_timing_config_env_can_only_tighten(monkeypatch):
    monkeypatch.setenv("PULSEAI_FRAME_MAX_GAP_MS", "500")           # looser than the contract: ignored
    monkeypatch.setenv("PULSEAI_FRAME_MAX_MISSING_PCT", "2")        # looser than the contract: ignored
    monkeypatch.setenv("PULSEAI_FRAME_JITTER_US", "1000")
    cfg = frames.TimingConfig.from_env()
    assert cfg.max_gap_ms == 100.0 and cfg.max_missing_fraction == 0.005 and cfg.jitter_us == 1000
    monkeypatch.setenv("PULSEAI_FRAME_MAX_GAP_MS", "40")
    monkeypatch.setenv("PULSEAI_FRAME_MAX_MISSING_PCT", "0.1")
    monkeypatch.setenv("PULSEAI_FRAME_JITTER_US", "abc")
    cfg = frames.TimingConfig.from_env()
    assert cfg.max_gap_ms == 40.0 and abs(cfg.max_missing_fraction - 0.001) < 1e-12 and cfg.jitter_us == 2000
