"""The claims gate catches regulatory and accuracy claims and lets negations through."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("check_claims", ROOT / "scripts" / "check_claims.py")
cc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cc)


def findings(tmp_path, text):
    f = tmp_path / "README.md"
    f.write_text(text)
    saved = cc.ROOT
    cc.ROOT = tmp_path
    try:
        return cc.scan(f)
    finally:
        cc.ROOT = saved


def test_regulatory_claims_caught(tmp_path):
    for bad in ("PulseAI is CDSCO approved.", "A CDSCO Class B device.", "DPDP-compliant storage.",
                "IEC 62304 certified software.", "Clinically validated AF screen.", "Real-time VT detection.",
                "Over 90% accuracy."):
        assert findings(tmp_path, bad + "\n"), bad


def test_negated_or_provisional_statements_pass(tmp_path):
    for ok in ("Not CDSCO-licensed.", "Provisional CDSCO Class B analysis (docs/regulatory).",
               "It does not detect VT or VF.", "Not DPDP-compliant yet: no notice flow.",
               "Not clinically validated."):
        assert not findings(tmp_path, ok + "\n"), ok
