"""Synthetic offline ECG DSP checks, independent of TensorFlow."""
import sys
import unittest
from pathlib import Path

import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from signal_processing import process_ecg, compute_signal_quality_index, classify_signal_quality


class SignalTests(unittest.TestCase):
    def setUp(self):
        self.fs = 500
        self.t = np.arange(5000) / self.fs
        self.ecg = np.sin(2 * np.pi * 1.2 * self.t)

    def rms_projection(self, signal, hz):
        return abs(np.dot(signal, np.exp(-2j * np.pi * hz * self.t))) / len(signal)

    def test_baseline_wander_suppression(self):
        dirty = self.ecg + 1.5 * np.sin(2 * np.pi * .2 * self.t)
        filtered = np.asarray(process_ecg(dirty.tolist(), fs=self.fs))
        self.assertLess(self.rms_projection(filtered, .2),
                        self.rms_projection(dirty, .2) * .5)

    def test_both_mains_frequencies(self):
        for hz in (50, 60):
            with self.subTest(hz=hz):
                dirty = self.ecg + .7 * np.sin(2 * np.pi * hz * self.t)
                clean = np.asarray(process_ecg(
                    dirty.tolist(), fs=self.fs, filter_config={"mains_hz": hz}))
                self.assertLess(self.rms_projection(clean, hz),
                                self.rms_projection(dirty, hz) * .3)

    def test_sqi_gates_short_and_flat(self):
        self.assertEqual(compute_signal_quality_index([], []), 0.0)
        self.assertEqual(classify_signal_quality(
            compute_signal_quality_index([], [])), "poor")
        self.assertEqual(classify_signal_quality(
            compute_signal_quality_index([0.] * 1000, [0.] * 1000)), "poor")


if __name__ == "__main__":
    unittest.main()
