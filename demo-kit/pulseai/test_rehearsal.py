"""Standard-library regressions for the offline judge rehearsal."""
import csv
from dataclasses import replace
import io
import json
from pathlib import Path
import subprocess
import sys
import unittest

from rehearsal import BEATS, FIXTURES, align, load_csv, rehearse

SCRIPT = Path(__file__).with_name("rehearsal.py")


class RehearsalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.device_text = (FIXTURES / "device.csv").read_text()
        cls.reference_text = (FIXTURES / "reference.csv").read_text()
        cls.device = load_csv(cls.device_text)
        cls.reference = load_csv(cls.reference_text, True)

    def mutate(self, column, value, row=2):
        rows = list(csv.reader(io.StringIO(self.device_text)))
        rows[row][rows[0].index(column)] = value
        stream = io.StringIO(newline="")
        csv.writer(stream).writerows(rows)
        return stream.getvalue()

    def test_actual_fixture_values_and_denominators(self):
        result = rehearse(self.device, self.reference)
        self.assertEqual(result["status"], "PASS")
        self.assertEqual((result["device_samples"], result["reference_samples"]), (3000, 3000))
        self.assertEqual(result["first_raw_adc"], {"device": 2048.272744, "reference": 0.0})
        self.assertEqual(result["reference_peak_indices"], BEATS)
        self.assertEqual(result["reference_beats"], 11)
        self.assertEqual(result["timestamp_span_seconds"], 11.996)
        self.assertEqual(result["capture_duration_seconds"], 12)

    def test_alignment_and_overlap(self):
        result = align(self.device, self.reference)
        self.assertEqual(result["lag_samples"], 37)
        self.assertEqual(result["lag_seconds"], 0.148)
        self.assertEqual(result["overlap_samples"], 2963)
        self.assertEqual(result["overlap_seconds"], 11.852)
        self.assertEqual(result["excluded_device_samples"], 37)
        self.assertEqual(result["excluded_reference_samples"], 37)
        self.assertGreater(result["correlation"], 0.999)
        self.assertFalse(result["lag_at_search_boundary"])

    def test_negative_lag_and_inverted_polarity(self):
        self.assertEqual(align(self.reference, self.device)["lag_samples"], -37)
        inverted = replace(self.device, samples=tuple(-v for v in self.device.samples))
        result = align(inverted, self.reference)
        self.assertEqual(result["lag_samples"], 37)
        self.assertLess(result["correlation"], -0.999)
        with self.assertRaisesRegex(ValueError, "alignment"):
            rehearse(inverted, self.reference)

    def test_nonfinite_and_nonnumeric_samples(self):
        for value in ("nan", "inf", "-inf", "invalid"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                load_csv(self.mutate("raw_adc", value))

    def test_gap_duplicate_and_backward_timestamps(self):
        for value in ("0.008", "0", "-0.004"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "timestamps"):
                load_csv(self.mutate("timestamp", value))

    def test_invalid_rates(self):
        for value in ("500", "0", "nan"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                load_csv(self.mutate("sample_rate", value))

    def test_accumulated_clock_drift(self):
        text = "timestamp,raw_adc,sample_rate\n" + "".join(
            f"{i * .00402:.9f},1,250\n" for i in range(1000))
        with self.assertRaisesRegex(ValueError, "drift"):
            load_csv(text)

    def test_malformed_schema_and_short_capture(self):
        for text in ("timestamp,raw_adc\n0,1\n.004,2\n",
                     "timestamp,raw_adc,sample_rate,raw_adc\n0,1,250,2\n.004,2,250,3\n",
                     "timestamp,raw_adc,sample_rate\n0,1,250\n.004,2\n",
                     "timestamp,raw_adc,sample_rate\n0,1,250\n.004,2,250,extra\n",
                     "timestamp,raw_adc,sample_rate\n0,1,250\n"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                load_csv(text)

    def test_reference_annotations_required_and_checked(self):
        with self.assertRaises(ValueError):
            load_csv("timestamp,raw_adc,sample_rate\n0,1,250\n.004,2,250\n", True)
        with self.assertRaisesRegex(ValueError, "r_peak"):
            load_csv(self.reference_text.replace(",250,0", ",250,2", 1), True)
        with self.assertRaisesRegex(ValueError, "annotations"):
            rehearse(self.device, replace(self.reference, beats=BEATS[:-1]))

    def test_flat_unequal_rate_short_overlap_and_invalid_lag(self):
        with self.assertRaisesRegex(ValueError, "flat"):
            align(replace(self.device, samples=(2048.0,) * 3000), self.reference)
        with self.assertRaisesRegex(ValueError, "equal sample rates"):
            align(replace(self.device, fs=500), self.reference)
        with self.assertRaisesRegex(ValueError, "shorter"):
            align(replace(self.device, samples=self.device.samples[:100]), self.reference)
        for lag in (-1, float("nan")):
            with self.subTest(lag=lag), self.assertRaises(ValueError):
                align(self.device, self.reference, lag)

    def test_fixture_contract_and_boundary(self):
        with self.assertRaisesRegex(ValueError, "3000 samples"):
            rehearse(replace(self.device, samples=self.device.samples[:-1]), self.reference)
        self.assertTrue(align(self.device, self.reference, max_lag_s=37 / 250)["lag_at_search_boundary"])

    def test_cli_from_other_directory_without_site_packages(self):
        result = subprocess.run([sys.executable, "-S", str(SCRIPT.resolve())],
                                cwd=SCRIPT.resolve().parents[2], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["alignment"]["lag_samples"], 37)

    def test_invalid_sample_cli_fails_without_modifying_fixture(self):
        before = (FIXTURES / "device.csv").read_bytes()
        result = subprocess.run([sys.executable, "-S", str(SCRIPT), "--invalid-sample"],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertEqual(json.loads(result.stderr),
                         {"status": "FAIL", "error": "sample 0: values must be finite"})
        self.assertEqual((FIXTURES / "device.csv").read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
