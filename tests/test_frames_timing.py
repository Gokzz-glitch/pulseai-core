"""Frame v2 timing rules: gaps, loss budget, replay, reboot, jitter, leads-off, one active device."""
import pytest

import frames
import rhythm
from ecg_synth import strip
from frame_sim import DeviceSim, downsample, feed, to_adc

FS = 250
SECONDS = 45
CFG = frames.TimingConfig(strip_seconds=30.0, analyse_every_s=5.0)
WIN = 30 * FS


@pytest.fixture(scope="module")
def adc250():
    """45 s of regular sinus rhythm at 250 Hz as 12-bit counts (decimated synthetic strip)."""
    return to_adc(downsample(strip(hr=72, seconds=SECONDS, seed=3), 2))


def run(adc, **kw):
    sim = DeviceSim(fs=FS)
    tr = frames.StreamTracker("device-01", CFG)
    return tr, feed(tr, sim.stream(adc, **kw))


def test_clean_stream_gives_contiguous_strips_equal_to_the_raw_samples(adc250):
    tr, got = run(adc250)
    strips = got["strips"]
    assert len(strips) >= 3
    assert strips[0].window_samples == WIN
    for s in strips:
        assert s.analysable and s.reason is None and s.gap_count == 0 and s.filled_samples == 0
        assert s.timing()["contiguous"] is True and s.timing()["verified"] is True
    # first strip is exactly the first 30 s of the stream: nothing added, removed or shifted
    assert strips[0].samples == [float(v) for v in adc250[:WIN]]
    assert tr.stats["missing_batches"] == 0 and tr.stats["gaps"] == 0


def test_clean_stream_analysis_equals_direct_analysis_of_the_same_samples(adc250):
    _, got = run(adc250)
    s = got["strips"][0]
    direct = rhythm.analyze_strip([float(v) for v in adc250[:WIN]], FS)
    via = rhythm.analyze_strip(s.samples, s.fs)
    for key in ("category", "reason", "af_score", "heart_rate_bpm", "strip_seconds"):
        assert via[key] == direct[key]
    assert via["category"] == "REGULAR_NO_AF" and abs(via["heart_rate_bpm"] - 72) < 3


def test_results_are_emitted_every_analyse_interval_once_the_window_is_full(adc250):
    _, got = run(adc250)
    # 45 s of data, first strip when 30 s are in, then every 5 s: 30, 35, 40, 45 s
    assert len(got["strips"]) == 4


def test_120_ms_gap_is_not_analysable(adc250):
    _, got = run(adc250, drops=[(10 * FS, 30)])        # 30 samples at 250 Hz = 120 ms, one batch lost
    gap_strips = [s for s in got["strips"] if s.gap_count]
    assert gap_strips, "the window containing the gap must be reported"
    for s in gap_strips:
        assert not s.analysable and s.reason == "timing_single_gap_too_long"
        assert s.samples == [] and s.max_gap_ms == pytest.approx(120.0)
        assert s.missing_batches == 1


def test_gap_scrolls_out_after_one_strip_length_and_analysis_resumes():
    adc = to_adc(downsample(strip(hr=72, seconds=75, seed=4), 2))
    _, got = run(adc, drops=[(5 * FS, 30)])
    verdicts = [(s.analysable, s.reason) for s in got["strips"]]
    assert verdicts[0] == (False, "timing_single_gap_too_long")
    assert verdicts[-1] == (True, None)                # 75 s in, the 30 s window is clean again


def test_exactly_100_ms_gap_is_tolerated_and_the_fill_is_reported(adc250):
    _, got = run(adc250, drops=[(10 * FS, 25)])        # one lost 25-sample batch = 100.0 ms
    s = next(x for x in got["strips"] if x.gap_count)
    assert s.analysable and s.gap_count == 1 and s.filled_samples == 25
    assert s.timing()["fill_method"] == "linear" and s.timing()["contiguous"] is False
    assert s.max_gap_ms == pytest.approx(100.0)
    a, b = adc250[10 * FS - 1], adc250[10 * FS + 25]    # filled values lie between the neighbours
    assert all(min(a, b) - 1e-9 <= v <= max(a, b) + 1e-9 for v in s.samples[10 * FS:10 * FS + 25])
    # the strip keeps the device time base: same length, samples after the gap stay at their own index
    assert len(s.samples) == WIN and s.samples[10 * FS + 25] == float(adc250[10 * FS + 25])


def test_104_ms_gap_is_not_tolerated(adc250):
    _, got = run(adc250, drops=[(10 * FS, 26)])
    s = next(x for x in got["strips"] if x.gap_count)
    assert not s.analysable and s.reason == "timing_single_gap_too_long"


def test_scattered_loss_under_half_a_percent_is_analysed(adc250):
    # 3 x 12 samples = 36 of 7500 = 0.48 %, each gap 48 ms
    _, got = run(adc250, drops=[(5 * FS, 12), (12 * FS, 12), (20 * FS, 12)])
    s = got["strips"][0]
    assert s.gap_count == 3 and s.filled_samples == 36
    assert s.analysable and s.missing_fraction == pytest.approx(0.0048)
    assert rhythm.analyze_strip(s.samples, s.fs)["category"] in {"REGULAR_NO_AF", "INCONCLUSIVE", "POOR_RECORDING"}


def test_scattered_loss_over_half_a_percent_is_not_analysed(adc250):
    # 4 x 10 samples = 40 of 7500 = 0.533 %, every gap only 40 ms
    _, got = run(adc250, drops=[(4 * FS, 10), (9 * FS, 10), (14 * FS, 10), (19 * FS, 10)])
    s = got["strips"][0]
    assert s.max_gap_ms == pytest.approx(40.0)
    assert not s.analysable and s.reason == "timing_missing_fraction_too_high"


def test_replayed_and_reordered_batches_are_dropped_and_do_not_change_the_strip(adc250):
    tr, got = run(adc250, duplicates=[3, 50], swaps=[20])
    assert tr.stats["dropped_duplicate"] == 2 and tr.stats["dropped_reordered"] == 1
    reasons = [o.reason for o in got["outcomes"] if o.status == "dropped"]
    assert set(reasons) == {"duplicate_seq", "old_seq"}
    s = got["strips"][0]
    # batch 20 arrived after 21 and was dropped as older: that costs one 25-sample gap, reported as such
    assert s.gap_count == 1 and s.filled_samples == 25 and s.missing_batches == 1
    assert s.analysable


def test_pure_duplicates_leave_the_strip_untouched(adc250):
    _, got = run(adc250, duplicates=[3, 50, 51, 52])
    s = got["strips"][0]
    assert s.gap_count == 0 and s.samples == [float(v) for v in adc250[:WIN]]


def test_boot_change_resets_the_strip_and_reports_the_restart():
    adc = to_adc(downsample(strip(hr=72, seconds=40, seed=5), 2))
    sim = DeviceSim(fs=FS, boot=111)
    tr = frames.StreamTracker("device-01", CFG)
    first = feed(tr, sim.stream(adc[:20 * FS]))
    assert first["strips"] == []                       # 20 s: window not full yet
    sim.reboot(222)
    second = feed(tr, sim.stream(adc[20 * FS:]))
    assert tr.stats["boots"] == 1
    restart = second["strips"][0]
    assert not restart.analysable and restart.reason == "device_restarted" and restart.samples == []
    # the 20 s before the reboot never join the 20 s after it: no 30 s window exists yet
    assert [s for s in second["strips"] if s.analysable] == []


def test_frames_from_a_retired_boot_are_refused():
    adc = to_adc(downsample(strip(hr=72, seconds=12, seed=6), 2))
    sim = DeviceSim(fs=FS, boot=111)
    tr = frames.StreamTracker("device-01", CFG)
    old = sim.stream(adc[:5 * FS])
    feed(tr, old)
    sim.reboot(222)
    feed(tr, sim.stream(adc[5 * FS:8 * FS]))
    out = tr.accept(old[0])                            # captured earlier, replayed after the reboot
    assert out.status == "dropped" and out.reason == "stale_boot"
    assert tr.boot == 222


def test_jitter_inside_the_tolerance_creates_no_gap(adc250):
    wobble = [900, -900, 700, -300, 0, 500, -800]      # consecutive starts differ by at most 1.8 ms
    _, got = run(adc250, jitter_us=lambda i: wobble[i % len(wobble)])
    for s in got["strips"]:
        assert s.analysable and s.gap_count == 0


def test_advance_just_over_the_tolerance_is_not_accepted_as_clean(adc250):
    wobble = [1100, -1100]                              # consecutive starts differ by 2.2 ms > 2 ms
    tr, got = run(adc250, jitter_us=lambda i: wobble[i % 2])
    assert tr.stats["restarts"] > 0 and tr.stats["gaps"] > 0
    assert all(not s.analysable for s in got["strips"])


def test_slow_clock_drift_inside_the_per_batch_tolerance_is_caught(adc250):
    # every batch starts 1.9 ms later than the one before expects: each step passes, the sum does not
    tr, got = run(adc250, jitter_us=lambda i: 1900 * i if i < 12 else 1900 * 12)
    assert tr.stats["restarts"] >= 1
    assert got["strips"] and got["strips"][0].reason == "timing_clock_drift"


def test_many_small_gaps_do_not_add_up_to_a_false_drift_restart(adc250):
    drops = [(int(2.5 * k * FS), 3) for k in range(1, 12)]     # 11 gaps of 3 samples (12 ms) in the first 30 s
    tr, got = run(adc250, drops=drops)
    assert tr.stats["restarts"] == 0 and tr.stats["gaps"] == 11
    assert got["strips"][0].analysable and got["strips"][0].filled_samples == 33


def test_t0_jump_beyond_tolerance_without_a_lost_batch_is_a_gap(adc250):
    # device clock +3 ms on one batch, seq intact: 0.75 sample -> one sample is declared missing and filled
    _, got = run(adc250, jitter_us=lambda i: 3000 if i >= 40 else 0)
    s = got["strips"][0]
    assert s.gap_count == 1 and s.filled_samples == 1 and s.analysable and s.missing_batches == 0


def test_t0_going_backwards_restarts_the_strip(adc250):
    _, got = run(adc250, jitter_us=lambda i: -50_000 if i == 30 else 0)
    first = got["strips"][0]
    assert not first.analysable and first.reason == "timing_t0_regressed"


def test_seq_gap_with_no_time_gap_is_not_trusted():
    adc = to_adc(downsample(strip(hr=72, seconds=3, seed=7), 2))
    sim = DeviceSim(fs=FS)
    flist = sim.stream(adc)
    flist[3] = frames.Frame(**{**flist[3].__dict__, "seq": flist[3].seq + 5})   # numbering jumps, clock does not
    tr = frames.StreamTracker("device-01", CFG)
    got = feed(tr, flist)
    assert tr.stats["restarts"] == 1
    assert got["strips"][0].reason == "timing_seq_gap_without_time_gap"


def test_gap_longer_than_the_strip_restarts_instead_of_being_filled():
    adc = to_adc(downsample(strip(hr=72, seconds=60, seed=8), 2))
    _, got = run(adc, drops=[(10 * FS, 35 * FS)])
    assert any(s.reason == "timing_gap_longer_than_strip" for s in got["strips"])


def test_leads_off_batch_restarts_the_strip(adc250):
    tr, got = run(adc250, lo_at=[100])                 # batch 100 = 10 s in
    lo_outcomes = [o for o in got["outcomes"] if o.lo]
    assert len(lo_outcomes) == 1 and tr.stats["leads_off_batches"] == 1
    # 45 s minus 10 s before and 0.1 s of leads-off: only ~35 s remain, so the first strip appears at ~40 s
    assert all(s.analysable for s in got["strips"]) and len(got["strips"]) == 1
    assert got["strips"][0].first_seq == 101


def test_fs_change_within_a_boot_is_dropped():
    adc = to_adc(downsample(strip(hr=72, seconds=3, seed=9), 2))
    flist = DeviceSim(fs=FS).stream(adc)
    flist[2] = frames.Frame(**{**flist[2].__dict__, "fs": 500})
    tr = frames.StreamTracker("device-01", CFG)
    out = [tr.accept(f) for f in flist]
    assert out[2].status == "dropped" and out[2].reason == "fs_mismatch"


def test_seq_wraps_at_uint32_without_a_false_gap():
    adc = to_adc(downsample(strip(hr=72, seconds=2, seed=10), 2))
    flist = DeviceSim(fs=FS, seq0=2 ** 32 - 3).stream(adc)
    flist = [frames.Frame(**{**f.__dict__, "seq": f.seq & 0xFFFFFFFF}) for f in flist]
    tr = frames.StreamTracker("device-01", CFG)
    feed(tr, flist)
    assert [f.seq for f in flist[:5]] == [2 ** 32 - 3, 2 ** 32 - 2, 2 ** 32 - 1, 0, 1]
    assert tr.stats["missing_batches"] == 0 and tr.stats["dropped_reordered"] == 0 and tr.stats["gaps"] == 0


def test_stricter_limits_from_config_apply(adc250):
    cfg = frames.TimingConfig(strip_seconds=30.0, analyse_every_s=5.0, max_gap_ms=40.0)
    tr = frames.StreamTracker("device-01", cfg)
    got = feed(tr, DeviceSim(fs=FS).stream(adc250, drops=[(10 * FS, 12)]))   # 48 ms > 40 ms
    assert got["strips"][0].reason == "timing_single_gap_too_long"


def test_500_hz_stream_is_supported_and_keeps_its_own_rate():
    x = strip(hr=72, seconds=40, seed=11)
    adc = to_adc(x)
    tr = frames.StreamTracker("device-01", CFG)
    got = feed(tr, DeviceSim(fs=500, n=25).stream(adc))
    s = got["strips"][0]
    assert s.fs == 500 and s.window_samples == 15000 and s.analysable
    direct = rhythm.analyze_strip([float(v) for v in adc[:15000]], 500)
    assert rhythm.analyze_strip(s.samples, s.fs)["af_score"] == direct["af_score"]


def test_receiver_allows_one_active_device_at_a_time(adc250):
    now = [100.0]
    rx = frames.FrameReceiver(CFG, clock=lambda: now[0])
    a = DeviceSim(dev="device-01", fs=FS, boot=1).stream(adc250[:100])
    b = DeviceSim(dev="device-02", fs=FS, boot=2).stream(adc250[:100])
    assert rx.receive(a[0]).status == "accepted"
    now[0] += 1.0
    out = rx.receive(b[0])
    assert out.status == "dropped" and out.reason == "other_device_active"
    assert rx.rejected["other_device_active"] == 1 and rx.active_dev == "device-01"
    now[0] += 20.0                                     # device-01 silent for longer than device_switch_s
    assert rx.receive(b[0]).status == "accepted" and rx.active_dev == "device-02"
    assert rx.health()["active_device"] == "device-02"


def test_rapid_restarts_do_not_flood_results():
    adc = to_adc(downsample(strip(hr=72, seconds=6, seed=12), 2))
    flist = DeviceSim(fs=FS).stream(adc)
    # every batch claims a time 50 ms earlier than the one before: restart on every frame
    bad = [frames.Frame(**{**f.__dict__, "t0_us": 10_000_000 - i * 50_000}) for i, f in enumerate(flist)]
    tr = frames.StreamTracker("device-01", CFG)
    got = feed(tr, bad)
    assert len(bad) >= 50 and 1 <= len(got["strips"]) <= 7      # about one per second of data, not one per frame
