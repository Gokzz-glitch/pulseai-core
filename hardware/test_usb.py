import unittest
from check_usb import observe


class Stream:
    def __init__(self, step, lines):
        self.t = 0
        self.step = step
        self.rows = iter(lines)

    def read_until(self, *_):
        self.t += self.step
        return next(self.rows, b'')


class TestObservation(unittest.TestCase):
    def test_complete(self):
        stream = Stream(.22, [b'1801\r\n',b'1800\n',b'1801\n',b'1802\n'])
        result = observe(stream, 1, 4, lambda: stream.t)
        self.assertTrue(result['exact_count_and_framing'])
        self.assertNotIn('1801', str(result))

    def test_drop_and_incomplete(self):
        s = Stream(.17, [b'1801\n',b'1804\n',b'LEADS_OFF\n',b'1805',b'9999\n'])
        result = observe(s, 1, 5, lambda: s.t)
        self.assertEqual(result['malformed'], 3)
        self.assertEqual(result['adjacent_step_errors'], 1)
        self.assertFalse(result['exact_count_and_framing'])

    def test_timeout(self):
        stream = Stream(.25, [])
        result = observe(stream, 1, 500, lambda: stream.t)
        self.assertEqual(result['largest_host_gap_ms'], 1000)
        self.assertEqual(result['valid_samples'], 0)
        self.assertFalse(result['exact_count_and_framing'])


    def test_early_reversal_cannot_pass_with_exact_count(self):
        stream = Stream(.22, [b'1820\n', b'1821\n', b'1820\n', b'1819\n'])
        r = observe(stream, 1, 4, lambda: stream.t)
        self.assertFalse(r['exact_count_and_framing'])
        self.assertEqual(r['unexpected_reversals'], 1)
        self.assertEqual(r['adjacent_step_errors'], 0)

    def test_flapping_is_not_a_triangle(self):
        stream = Stream(.001999, [b'1810\n', b'1811\n'] * 250)
        r = observe(stream, 1, 500, lambda: stream.t)
        self.assertFalse(r['exact_count_and_framing'])
        self.assertEqual(r['valid_samples'], 500)
        self.assertEqual(r['unexpected_reversals'], 498)

    def test_every_start_phase_with_both_line_endings(self):
        def line(i):
            phase = i % 500
            return str(1800 + min(phase, 500-phase)).encode() + (b'\r\n' if i%2 else b'\n')
        for start in range(500):
            stream = Stream(.001999, (line(i) for i in range(start, start+500)))
            r = observe(stream, 1, 500, lambda: stream.t)
            self.assertTrue(r['exact_count_and_framing'], start)

    def test_extra_carriage_return_is_malformed(self):
        s = Stream(.6, [b'1800\r\r\n'])
        self.assertFalse(observe(s, 1, 1, lambda: s.t)['exact_count_and_framing'])

    def timed(self, times, timeout_ms=250):
        class Schedule:
            t = 0
            def read_until(self, *_):
                i, self.t = next(rows, (0, 1))
                return f"{1800+i}\n".encode()
        stream = Schedule()
        rows = iter(enumerate(times))
        return observe(stream, 1, len(times), lambda: stream.t, timeout_ms=timeout_ms)

    def test_initial_middle_and_trailing_gaps(self):
        for times in ([.4,.5,.6,.7,.8], [.1,.2,.6,.7,.8], [.1,.2,.3,.4,.5]):
            r = self.timed(times)
            self.assertTrue(r['exact_count_and_framing'])
            self.assertFalse(r['within_timeout'])
            self.assertFalse(r['passed'])

    def test_timeout_comparison_includes_equality(self):
        self.assertFalse(self.timed([.25,.5,.75])['passed'])
        self.assertTrue(self.timed([.25,.5,.75], 251)['passed'])

    def test_decision_precedes_rounding(self):
        r = self.timed([.249999,.45,.65,.85])
        self.assertEqual(r['largest_host_gap_ms'], 250)
        self.assertTrue(r['passed'])

    def test_burst_at_full_rate(self):
        class Burst:
            t = 0
            def read_until(self, *_):
                self.t += .0001
                i = round(self.t*10000)-1
                if i >= 500:
                    self.t = 1
                    return b''
                return f"{1800+min(i,500-i)}\n".encode()
        b = Burst()
        r = observe(b, 1, 500, lambda: b.t, timeout_ms=200)
        self.assertEqual(r['largest_host_gap_ms'], 950)
        self.assertTrue(r['exact_count_and_framing'])
        self.assertFalse(r['passed'])

    def test_well_timed_malformed_stream_still_fails(self):
        s = Stream(.22, [b'1800\n', b'1801\n', b'1802\n', b'1805\n'])
        r = observe(s, 1, 4, lambda: s.t, timeout_ms=300)
        self.assertTrue(r['within_timeout'])
        self.assertFalse(r['passed'])


class TestHostCadence(unittest.TestCase):
    def capture(self, times, seconds=1, rate=500, **opts):
        class Scheduled:
            clock = 1000.0
            def read_until(self, *_):
                i, offset = next(schedule, (0, seconds))
                self.clock = 1000.0 + offset
                phase = i % 500
                return f"{1800+min(phase,500-phase)}\n".encode()
        schedule = iter(enumerate(times))
        stream = Scheduled()
        return observe(stream, seconds, rate, lambda: stream.clock, **opts)

    def test_default_timeout_cannot_mask_front_loaded_samples(self):
        r = self.capture((i+1)/10000 for i in range(500))
        self.assertTrue(r['within_timeout'] and r['exact_count_and_framing'])
        self.assertEqual(r['max_early_ms'], 948)
        self.assertFalse(r['passed'])

    def test_delayed_burst_fails_despite_nominal_average(self):
        r = self.capture(.94+(i+1)/10000 for i in range(500))
        self.assertEqual(r['observed_hz'], 500)
        self.assertGreater(r['max_late_ms'], 930)
        self.assertFalse(r['passed'])

    def test_local_stall_then_catch_up(self):
        r = self.capture(max(.6,t) if .4<t<.6 else t for t in
                         ((i+.5)/500 for i in range(500)))
        self.assertTrue(r['exact_count_and_framing'] and r['within_timeout'])
        self.assertGreater(r['outside_timing_window'], 90)
        self.assertFalse(r['passed'])

    def test_configured_tolerance_and_equality(self):
        times = [.375,.45,.65,.85]
        self.assertTrue(self.capture(times, rate=4, tolerance_ms=125)['passed'])
        self.assertFalse(self.capture(times, rate=4, tolerance_ms=124.99999)['passed'])
        self.assertTrue(self.capture([0,.25,.5,.75], rate=4, tolerance_ms=0)['passed'])

    def test_nominal_minute(self):
        r = self.capture(((i+.5)/500 for i in range(30000)), seconds=60)
        self.assertTrue(r['passed'])
        self.assertEqual(r['outside_timing_window'], 0)
        self.assertEqual(r['tolerance_ms'], 2)

    def test_period_derived_from_profile(self):
        self.assertEqual(self.capture([.1,.3,.6,.8], rate=4)['tolerance_ms'], 250)

    def test_invalid_tolerance_rejected(self):
        for x in (-1,1000,float('nan'),float('inf')):
            with self.assertRaises(ValueError):
                self.capture([],tolerance_ms=x)
