"""CPU-only deterministic regression tests; run python -m unittest discover -s tests."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from capture_reliability import CaptureAdmission, GapRepair


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.admission = CaptureAdmission()
        self.admission.adc_reconnected(100)

    def decide(self, **changes):
        args = dict(capture_id="c1", now_ms=400, duration_ms=100,
                    clock_uncertainty_ms=2, radio_quiet_measured_ms=120,
                    leads_on=True, adc_connected=True, transport_ready=True)
        args.update(changes)
        return self.admission.decide(**args)

    def test_admit(self):
        self.assertTrue(self.decide().admitted)

    def test_settling(self):
        self.assertEqual(self.decide(now_ms=349).reason, "adc_settling")
        self.assertTrue(self.decide(now_ms=350).admitted)

    def test_clock(self):
        self.assertEqual(self.decide(clock_uncertainty_ms=5.1).reason, "clock_uncertain")

    def test_measured_radio_quiet(self):
        self.assertEqual(self.decide(radio_quiet_measured_ms=109).reason, "radio_quiet_insufficient")

    def test_omission_receipt(self):
        receipt = self.decide(leads_on=False).as_dict()
        self.assertEqual(receipt["reason"], "leads_off")
        self.assertTrue(receipt["omission"])
        self.assertFalse(receipt["admitted"])

    def test_disconnect_resets_settling(self):
        self.decide(adc_connected=False)
        self.assertEqual(self.decide().reason, "adc_disconnected")
        self.admission.adc_reconnected(400)
        self.assertEqual(self.decide().reason, "adc_settling")

    def test_invalid_measurement(self):
        with self.assertRaises(ValueError):
            self.decide(clock_uncertainty_ms=float("nan"))


class GapTests(unittest.TestCase):
    def test_gap_repair_before_expiry(self):
        gap = GapRepair(ttl_ms=100)
        gap.observe(0, 0)
        lease = gap.observe(2, 10)[0]
        self.assertEqual(lease.sequence, 1)
        self.assertTrue(gap.accept_repair(1, lease.generation, 109))
        self.assertFalse(gap.accept_repair(1, lease.generation, 109))

    def test_expired_repairs_rejected(self):
        gap = GapRepair(ttl_ms=100)
        gap.observe(0, 0)
        lease = gap.observe(2, 10)[0]
        self.assertEqual(gap.expire(110), [1])
        self.assertFalse(gap.accept_repair(1, lease.generation, 111))

    def test_oversized_gap_is_bounded(self):
        gap = GapRepair(max_gap=2)
        gap.observe(0, 0)
        self.assertEqual(gap.observe(1000, 1), [])
        self.assertEqual(gap.pending, {})

    def test_duplicates_do_not_reopen(self):
        gap = GapRepair()
        gap.observe(0, 0)
        self.assertEqual(gap.observe(0, 1), [])


if __name__ == "__main__":
    unittest.main()
