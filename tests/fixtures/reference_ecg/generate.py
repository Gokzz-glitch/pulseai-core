"""Regenerate the synthetic CSV pair; no recorded subject data."""
import csv
from pathlib import Path

import numpy as np

FS = 250
LAG = 37
BEATS = [200, 450, 700, 975, 1200, 1475, 1700, 1975, 2225, 2450, 2725]
t = np.arange(3000) / FS
reference = sum(1.2 * np.exp(-0.5 * ((t - b / FS) / 0.012) ** 2)
                - 0.2 * np.exp(-0.5 * ((t - b / FS - 0.032) / 0.01) ** 2)
                for b in BEATS)
device = 2048 + 600 * np.concatenate((np.zeros(LAG), reference[:-LAG]))
device += np.random.default_rng(32).normal(0, 0.3, len(t))
for name, samples in (("reference", reference), ("device", device)):
    with Path(__file__).with_name(name + ".csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["timestamp", "raw_adc", "sample_rate", "r_peak"])
        for i, value in enumerate(samples):
            writer.writerow([f"{t[i]:.6f}", f"{value:.6f}", FS, int(i in BEATS) if name == "reference" else 0])
