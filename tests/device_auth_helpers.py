"""Shared builders for the device-auth tests (A14). Not a test module."""
import hashlib
import hmac
import json
import os

KAT_KEY = bytes.fromhex("00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff")
KAT_MAC = "7ee913e7cc38bfa9124787d48dfa60ab"
KAT_MSG = b"v2|device-01|305419896|7|1234567|250|5|2048,2051,2060,2075,2049"


def kat_frame(**over):
    f = {"v": 2, "dev": "device-01", "boot": 305419896, "seq": 7, "t0_us": 1234567, "fs": 250, "n": 5,
         "lo": 0, "adc": [2048, 2051, 2060, 2075, 2049], "mac": KAT_MAC}
    f.update(over)
    return f


def independent_mac(key, frame):
    """A second, deliberately naive implementation of the C2 MAC for cross-checking."""
    msg = "v2|{dev}|{boot}|{seq}|{t0_us}|{fs}|{n}|".format(**frame) + ",".join(str(x) for x in frame["adc"])
    return hmac.new(key, msg.encode(), hashlib.sha256).hexdigest()[:32]


def signed_frame(key, **over):
    f = kat_frame(**over)
    f["mac"] = independent_mac(key, f)
    return f


def keys_json(entries):
    """entries: {device_id: (key_bytes, enabled)} -> JSON text in the key-file format."""
    return json.dumps({d: {"key_hex": k.hex(), "enabled": en, "created": "2026-12-21T00:00:00Z", "note": "test"}
                       for d, (k, en) in entries.items()})


def write_keys(path, entries, mode=0o600):
    path = str(path)
    with open(path, "w") as fh:
        fh.write(keys_json(entries))
    os.chmod(path, mode)
    return path


def key_n(i):
    """Distinct, non-placeholder 32-byte keys for tests."""
    return hashlib.sha256(b"test-key-%d" % i).digest()
