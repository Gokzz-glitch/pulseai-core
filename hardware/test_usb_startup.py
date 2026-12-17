import unittest
from check_usb import observe, synchronize
from test_usb import Stream


class Startup(unittest.TestCase):
    def test_no_boundary(self):
        for raw in (b'', b'1800', b'x' * 24):
            with self.assertRaises(ValueError):
                synchronize(Stream(.002, [raw, b'1800\n', b'1801\n']))

    def test_bad_pair(self):
        for raw in (b'', b'1801', b'1801\r\r\n', b'LEADS_OFF\n', b'1800\n', b'1802\n', b'1799\n'):
            with self.assertRaises(ValueError):
                synchronize(Stream(.002, [b'0\n', b'1800\n', raw]))

    def test_boundary(self):
        for a, b, accepted in [(2048, 2049, True), (2049, 2050, True),
                               (1801, 1800, True), (2047, 2048, False), (2049, 2048, False),
                               (2048, 2047, False), (2050, 2049, False)]:
            # Include both turning points and a reversal before the peak.
            offset = 1 if b == 1800 else 251 if b == 2050 else 250
            def frame(i):
                level = min(i % 500, 500 - i % 500)
                return f'{1800 + level}\n'.encode()
            pre = Stream(.002, [b'2\n', f'{a}\r\n'.encode(), f'{b}\n'.encode()])
            stream = Stream(.001999, [frame(offset+i) for i in range(500)])
            report = observe(stream, 1, 500, lambda: stream.t, initial=synchronize(pre))
            self.assertEqual(report['passed'], accepted, (a, b))
