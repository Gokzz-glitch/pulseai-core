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
