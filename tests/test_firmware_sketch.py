"""The unchanged ESP32 sketch, compiled for this PC and run on a simulated clock (tests/firmware_host/README.md).
What it publishes goes through the backend's own parser, device check and stream tracker.

This shows the sketch's logic, not a board: no Wi-Fi, TLS, ADC, timer accuracy or second core."""
import json
import shutil
import subprocess
import sys
from collections import namedtuple

import pytest

import device_auth
import frames
from conftest import ROOT
from ecg_synth import strip
from frame_sim import downsample, to_adc

sys.path.append(str(ROOT / "scripts"))
import provision_device as pd  # noqa: E402

SKETCH = ROOT / "hardware" / "AD8232_ESP32_MQTT.ino"
HOST = ROOT / "tests" / "firmware_host"
KEY = bytes.fromhex("00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff")   # public test vector
FS = 250
CFG = frames.TimingConfig(strip_seconds=30.0, analyse_every_s=5.0)
CA = "-----BEGIN CERTIFICATE-----\nQUJD\n-----END CERTIFICATE-----\n"
SECONDS = 90
Message = namedtuple("Message", "at_us topic retained payload")
Run = namedtuple("Run", "messages serial connects world ca")

pytestmark = pytest.mark.skipif(shutil.which("g++") is None, reason="needs g++")


@pytest.fixture(scope="module")
def adc():
    """90 s of regular rhythm as the ADC would read it: 250 values per second, 12 bit."""
    return to_adc(downsample(strip(hr=72, seconds=SECONDS, seed=3), 2))


@pytest.fixture(scope="module")
def build(tmp_path_factory):
    """Compile the sketch with a settings file made by provision_device.py, once per settings."""
    done = {}

    def _build(dev="device-01", key=KEY, host="broker.example.org", wifi="ward-3", flags=()):
        what = (dev, key, host, wifi, flags)
        if what not in done:
            d = tmp_path_factory.mktemp("sketch")
            header = pd.firmware_header(dev, key, "pw", host, 8883, CA)
            assert '"YOUR_WIFI_SSID"' in header
            (d / "secrets.h").write_text(header.replace('"YOUR_WIFI_SSID"', f'"{wifi}"'))
            r = subprocess.run(["g++", "-std=gnu++17", "-O1", "-g", "-Wall", "-Wextra", "-Werror", "-fno-sanitize-recover=all",
                                "-fsanitize=address,undefined", f"-I{HOST}", f"-I{d}", f'-DSKETCH="{SKETCH}"', *flags,
                                str(HOST / "main.cpp"), "-o", str(d / "sketch")], capture_output=True, text=True, timeout=120)
            assert r.returncode == 0, r.stderr
            done[what] = d / "sketch"
        return done[what]
    return _build


@pytest.fixture
def run(build, adc, tmp_path):
    def _run(seconds, events=(), power_on=1, **settings):
        """events: (milliseconds since power-on, what, value). power_on: a different number is a different restart."""
        exe = build(**settings)
        (tmp_path / "adc.txt").write_text("\n".join(map(str, adc)))
        r = subprocess.run([str(exe), str(seconds), str(power_on), str(tmp_path / "adc.txt")], capture_output=True, text=True,
                           input="".join(f"{ms} {what} {value}\n" for ms, what, value in events), timeout=60)
        assert r.returncode == 0, r.stderr[-2000:]
        messages = []
        for line in r.stdout.splitlines():
            at, topic, retained, payload = line.split("\t")
            messages.append(Message(int(at), topic, retained == "1", payload.encode()))
        err = [ln.split("\t") for ln in r.stderr.splitlines()]
        return Run(messages, r.stderr, [(int(e[1]), e[2], e[3]) for e in err if e[0] == "connect"],
                   dict(kv.split("=") for e in err if e[0] == "world" for kv in e[1:]),
                   next(e[1] for e in err if e[0] == "ca"))
    return _run


class Backend:
    """parse_frame, then the device check as in production, then the tracker, at the time each message arrived."""

    def __init__(self, tmp_path, dev="device-01"):
        keys = tmp_path / "keys.json"
        keys.write_text(json.dumps({dev: {"key_hex": KEY.hex()}}))
        keys.chmod(0o600)
        self.now = 0.0
        self.power_on_at = 0.0
        self.auth = device_auth.DeviceAuthenticator(device_auth.DeviceKeyStore(str(keys), production=True), required=True,
                                                    production=True, clock=lambda: self.now)
        self.tracker = frames.StreamTracker(dev, CFG)
        self.frames, self.strips, self.refused = [], [], []

    def take(self, messages):
        """Messages of one run of the board; the next run counts as 5 s later."""
        for m in messages:
            self.now = self.power_on_at + m.at_us / 1e6
            f = frames.parse_frame(m.payload, frames.topic_device(m.topic))
            r = self.auth.check(f, m.topic)
            out = self.tracker.accept(f) if r.ok else None
            if out is None or out.status != "accepted":
                self.refused.append((f.seq, r.reason if out is None else out.reason))
                continue
            assert r.authenticated
            self.frames.append(f)
            if out.strip is not None:
                self.strips.append(out.strip)
        self.power_on_at = self.now + 5
        return self


@pytest.fixture
def backend(tmp_path):
    return Backend(tmp_path)


def samples(flist):
    return [v for f in flist for v in f.adc]


def test_everything_the_board_reads_arrives_and_is_accepted(run, backend, adc):
    r = run(60)
    got = backend.take(r.messages)
    assert got.refused == [] and len(got.frames) > 500
    assert {(m.topic, m.retained) for m in r.messages} == {("pulseai/device-01/ecg", False)}
    assert [f.seq for f in got.frames] == list(range(len(got.frames)))            # the first batch is number 0
    assert got.frames[0].boot != 0 and {f.boot for f in got.frames} == {got.frames[0].boot}
    assert {f.t0_us - got.frames[0].t0_us - f.seq * 100_000 for f in got.frames} == {0}
    assert samples(got.frames) == adc[:len(got.frames) * 25]
    first = got.strips[0]
    assert first.analysable and first.gap_count == 0 and first.samples == [float(v) for v in adc[:30 * FS]]


def test_a_short_outage_loses_nothing(run, backend, adc):
    """Broker away for 3 s. The ring holds 6.4 s, so it must cover the outage, the reconnect and the catching up."""
    r = run(75, [(20_000, "broker", 0), (23_000, "broker", 1)])
    assert len(r.connects) >= 3
    got = backend.take(r.messages)
    assert got.refused == []
    assert samples(got.frames) == adc[:len(got.frames) * 25]
    assert got.strips and all(s.analysable and s.gap_count == 0 for s in got.strips)


@pytest.mark.parametrize("what,off,on", [("broker", 0, 1), ("wifi", 0, 1), ("stall", 1, 0)])
def test_a_long_outage_is_a_visible_gap_and_never_analysed(run, backend, what, off, on):
    events = [(40_000, what, off), (60_000, what, on)]
    if what == "stall":                       # the broker drops the connection, then answers nothing
        events += [(40_000, "broker", 0), (40_001, "broker", 1)]
    got = backend.take(run(88, sorted(events)).messages)
    assert got.refused == []
    jumps = [(a, b) for a, b in zip(got.frames, got.frames[1:]) if b.seq != a.seq + 1]
    assert len(jumps) == 1
    before, after = jumps[0]
    assert after.t0_us - before.t0_us == (after.seq - before.seq) * 100_000       # the clock and the numbers agree
    assert got.strips[0].analysable
    touched = [s for s in got.strips if s.last_seq is not None and s.last_seq >= after.seq]
    assert touched and not any(s.analysable for s in touched)


def test_a_stalled_broker_does_not_hold_the_board_for_minutes(run):
    """The libraries wait 30 s for a connection and 120 s for a handshake by default."""
    r = run(60, [(20_000, "stall", 1), (20_000, "broker", 0), (20_001, "broker", 1)])
    starts = [at for at, _, _ in r.connects if at >= 20_000_000]
    assert len(starts) >= 3 and max(b - a for a, b in zip(starts, starts[1:])) <= 16_000_000


def test_after_a_restart_the_board_is_accepted_again_and_the_old_run_is_refused(run, backend):
    """The chip's random numbers are only random with the radio on; the stand-in returns a constant before that."""
    one, two = run(40, power_on=1).messages, run(40, power_on=2).messages
    backend.take(one).take(two)
    assert backend.refused == [] and len({f.boot for f in backend.frames}) == 2
    backend.take(one[:5])
    assert [why for _, why in backend.refused] == ["replayed_boot"] * 5


def test_loose_electrodes_are_flagged_in_the_batches_they_touch(run, backend):
    got = backend.take(run(60, [(30_000, "leads", 1), (32_000, "leads", 0)]).messages)
    flagged = [f.t0_us for f in got.frames if f.lo]
    assert 20 <= len(flagged) <= 21
    assert 29_900_000 <= min(flagged) <= 30_100_000 and 31_900_000 <= max(flagged) <= 32_000_000


@pytest.mark.parametrize("settings,says", [
    ({"host": "YOUR_PRIVATE_BROKER_HOST"}, "YOUR_ placeholder"),
    ({"wifi": "YOUR_WIFI_SSID"}, "YOUR_ placeholder"),
    ({"key": bytes(32)}, "PULSEAI_DEVICE_KEY_HEX is not a valid"),
])
def test_an_unfinished_settings_file_never_connects_or_publishes(run, settings, says):
    r = run(30, **settings)
    assert r.messages == [] and r.connects == [] and says in r.serial
    assert KEY.hex() not in r.serial


def test_the_longest_device_id_still_gives_a_whole_client_id(run, tmp_path):
    """Two clients with the same id throw each other off the broker, so the end that differs must survive."""
    dev = "D" * 32
    r = run(20, dev=dev)
    got = Backend(tmp_path, dev).take(r.messages)
    assert got.refused == [] and got.frames
    assert {(cid, user) for _, cid, user in r.connects} == {(f"PulseAI-{dev}-{got.frames[0].boot:08x}", dev)}


def test_the_adc_is_set_up_before_sampling_and_the_ca_reaches_the_tls_client(run):
    r = run(12)
    assert r.world["attenuation"] == "3" and r.world["adc_first_read_in_timer"] == "0"
    assert r.ca == CA.replace("\n", "\\n")


def test_the_self_test_build_reports_the_documented_mac(run):
    r = run(2, flags=("-DPULSEAI_SELFTEST",))
    assert "SELFTEST mac=7ee913e7cc38bfa9124787d48dfa60ab PASS" in r.serial
