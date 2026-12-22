"""Optional paced-rhythm advisory: unvalidated, off by default, never changes the category.

The "paced" strips here are SYNTHETIC (a plain ECG plus equal 1-2 sample spikes at a fixed
rate). They show the detector does what its rule says; they say nothing about real
pacemaker recordings, which we do not have.
"""
import numpy as np
import pytest
from fastapi.testclient import TestClient

import eligibility as el
import main
from ecg_synth import FS, add_artefacts, strip, vf_like

client = TestClient(main.app)


def paced(x, rate_per_min=70, amp=1.0, width=1, fs=FS):
    out = np.array(x, dtype=float)
    step = int(round(fs * 60.0 / rate_per_min))
    for i in range(int(0.2 * fs), len(out) - width, step):
        out[i:i + width] += amp
    return out


@pytest.fixture(autouse=True)
def _fresh_advisory_audit():
    el._advisory_audit.reset()
    yield
    el._advisory_audit.reset()


class FakeAudit:
    def __init__(self):
        self.rows = []

    def append(self, event_type, payload):
        self.rows.append((event_type, payload))


# --- the detector ---------------------------------------------------------------------------

@pytest.mark.parametrize("name,x", [
    ("normal 60", strip(hr=60)),
    ("normal 72", strip(hr=72)),
    ("tachycardia 100", strip(hr=100)),
    ("af-like", strip(hr=95, irregular=0.35, p_waves=False, fib=0.05)),
    ("wide qrs", strip(hr=70, wide=True)),
    ("noisy", add_artefacts(strip(hr=72), snr_db=15)),
    ("vf-like", vf_like()),
])
def test_no_flag_on_unpaced_synthetic_strips(name, x):
    assert el.paced_advisory(x, FS)["flag"] is None


@pytest.mark.parametrize("amp,width", [(1.0, 1), (0.5, 1), (2.0, 2)])
def test_flag_on_regular_equal_narrow_spikes(amp, width):
    adv = el.paced_advisory(paced(strip(hr=70, wide=True), amp=amp, width=width), FS)
    assert adv["flag"] == "possible_paced_rhythm"
    assert adv["spike_count"] >= el.MIN_SPIKES
    assert adv["validated"] is False
    assert "unvalidated" in adv["note"].lower() and "no implanted device" in adv["note"].lower()


def test_flag_survives_added_noise_and_250_hz_sampling():
    assert el.paced_advisory(add_artefacts(paced(strip(hr=70, wide=True)), snr_db=20), FS)["flag"]
    half = np.array(strip(hr=70, wide=True))[::2]
    assert el.paced_advisory(paced(half, fs=250), 250)["flag"] == "possible_paced_rhythm"


def test_a_few_electrode_pops_are_not_a_paced_pattern():
    x = np.array(strip(hr=72))
    for i in (2000, 5000, 9000, 12000):
        x[i] += 2.0
    adv = el.paced_advisory(x, FS)
    assert adv["flag"] is None and adv["spike_count"] == 4


def test_many_random_pops_are_not_regular():
    rng = np.random.default_rng(3)
    x = np.array(strip(hr=72))
    for i in rng.integers(100, len(x) - 100, 30):
        x[i] += rng.uniform(0.5, 3.0)
    assert el.paced_advisory(x, FS)["flag"] is None


def test_irregular_spike_train_is_not_flagged():
    rng = np.random.default_rng(5)
    x = np.array(strip(hr=72))
    pos = np.cumsum(rng.uniform(0.3, 1.4, 30)) * FS
    for p in pos[pos < len(x) - 2]:
        x[int(p)] += 1.0
    assert el.paced_advisory(x, FS)["flag"] is None


@pytest.mark.parametrize("bad", [[], [1.0] * 10, "abc", None, [float("nan")] * 5000, [[1.0, 2.0]] * 3000])
def test_odd_input_never_raises_and_never_flags(bad):
    assert el.paced_advisory(bad, FS)["flag"] is None


@pytest.mark.parametrize("fs", [0, -5, float("nan"), float("inf"), "x", None])
def test_bad_sampling_rate_never_raises(fs):
    assert el.paced_advisory(strip(hr=70), fs)["flag"] is None


def test_public_replay_recordings_are_not_flagged():
    import replay
    if replay.load_pack() is None:
        pytest.skip("replay pack not present")
    for rec in replay.catalogue():
        _, samples = replay.strip(rec["name"])
        assert el.paced_advisory(samples, FS)["flag"] is None, rec["name"]


# --- switch ------------------------------------------------------------------------------------

def test_off_by_default(monkeypatch):
    monkeypatch.delenv("PULSEAI_PACED_ADVISORY", raising=False)
    assert el.paced_advisory_enabled() is False
    res = {"category": "REGULAR_NO_AF"}
    log = FakeAudit()
    el.apply_paced_advisory(res, paced(strip(hr=70)), FS, log)
    assert res == {"category": "REGULAR_NO_AF"} and log.rows == []


@pytest.mark.parametrize("value,expected", [("1", True), ("true", True), ("YES", True),
                                            ("0", False), ("", False), ("off", False)])
def test_switch_values(monkeypatch, value, expected):
    monkeypatch.setenv("PULSEAI_PACED_ADVISORY", value)
    assert el.paced_advisory_enabled() is expected


# --- through the API: category must not change ----------------------------------------------------

def _post(x, **extra):
    return client.post("/api/predict", json={"ecg_window": [float(v) for v in x], **extra})


def test_advisory_adds_metadata_but_never_changes_the_result(monkeypatch):
    log = FakeAudit()
    monkeypatch.setattr(main.state, "audit_logger", log)
    x = paced(strip(hr=70, wide=True))
    monkeypatch.delenv("PULSEAI_PACED_ADVISORY", raising=False)
    off = _post(x).json()
    monkeypatch.setenv("PULSEAI_PACED_ADVISORY", "1")
    on = _post(x).json()
    assert "paced_advisory" not in off
    assert on["paced_advisory"]["flag"] == "possible_paced_rhythm"
    on_without_advisory = {k: v for k, v in on.items() if k != "paced_advisory"}
    assert on_without_advisory == off                       # category, score, rate: identical
    assert on["category"] in {"POSSIBLE_AF", "REGULAR_NO_AF", "INCONCLUSIVE_HR_LOW",
                              "INCONCLUSIVE_HR_HIGH", "INCONCLUSIVE", "POOR_RECORDING"}
    flagged = [p for t, p in log.rows if t == "paced_advisory_flagged"]
    assert len(flagged) == 1 and set(flagged[0]) == {"flag", "spike_count"}


def test_advisory_on_for_an_unpaced_strip_is_present_but_unflagged(monkeypatch):
    log = FakeAudit()
    monkeypatch.setattr(main.state, "audit_logger", log)
    monkeypatch.setenv("PULSEAI_PACED_ADVISORY", "1")
    body = _post(strip(hr=72)).json()
    assert body["paced_advisory"]["flag"] is None
    assert [t for t, _ in log.rows if t == "paced_advisory_flagged"] == []


def test_advisory_does_not_override_the_eligibility_refusal(monkeypatch):
    monkeypatch.setenv("PULSEAI_PACED_ADVISORY", "1")
    r = _post(strip(hr=70), subject={"age_years": 10, "implanted_device": "none"})
    assert r.status_code == 422 and "paced_advisory" not in r.json()


def test_flag_audit_rows_are_rate_limited_but_every_result_carries_the_flag(monkeypatch):
    monkeypatch.setenv("PULSEAI_PACED_ADVISORY", "1")
    now = [1000.0]
    monkeypatch.setattr(el, "_advisory_audit", el._AdvisoryAudit(60.0, clock=lambda: now[0]))
    log, x = FakeAudit(), paced(strip(hr=70, wide=True))
    results = []
    for dt in (0, 5, 10, 61):
        now[0] = 1000.0 + dt
        results.append(el.apply_paced_advisory({"category": "REGULAR_NO_AF"}, x, FS, log))
    assert all(r["paced_advisory"]["flag"] == "possible_paced_rhythm" for r in results)
    assert len([1 for t, _ in log.rows if t == "paced_advisory_flagged"]) == 2   # t=0 and t=61
