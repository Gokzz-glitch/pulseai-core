"""Offline synthetic fixture rehearsal using only the Python standard library."""
from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
import io
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "reference_ecg"
BEATS = (200, 450, 700, 975, 1200, 1475, 1700, 1975, 2225, 2450, 2725)


@dataclass(frozen=True)
class Capture:
    samples: tuple[float, ...]
    fs: float
    beats: tuple[int, ...]
    timing_residual_samples: float


def load_csv(text: str, reference: bool = False) -> Capture:
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff"), newline=""))
    fields = reader.fieldnames or []
    required = {"timestamp", "raw_adc", "sample_rate"}
    if reference:
        required.add("r_peak")
    if not required.issubset(fields) or len(set(fields)) != len(fields):
        raise ValueError("missing or duplicate CSV columns")
    rows = list(reader)
    if len(rows) < 2:
        raise ValueError("at least two samples required")
    times, samples, rates, beats = [], [], [], []
    for i, row in enumerate(rows):
        if None in row or None in row.values():
            raise ValueError(f"sample {i}: row does not match header")
        try:
            timestamp, sample, rate = (float(row[k]) for k in
                                       ("timestamp", "raw_adc", "sample_rate"))
        except ValueError as exc:
            raise ValueError(f"sample {i}: numeric values required") from exc
        if not all(math.isfinite(v) for v in (timestamp, sample, rate)):
            raise ValueError(f"sample {i}: values must be finite")
        times.append(timestamp)
        samples.append(sample)
        rates.append(rate)
        if reference:
            if row["r_peak"] not in ("0", "1"):
                raise ValueError(f"sample {i}: r_peak must be 0 or 1")
            if row["r_peak"] == "1":
                beats.append(i)
    fs = rates[0]
    if fs < 100 or any(rate != fs for rate in rates):
        raise ValueError("sample_rate must be constant and at least 100 Hz")
    if any(abs((b - a) - 1 / fs) > 0.01 / fs + 1e-7
           for a, b in zip(times, times[1:])):
        raise ValueError("timestamps must increase uniformly at sample_rate (no gaps)")
    residual = max(abs((t - times[0]) * fs - i) for i, t in enumerate(times))
    if residual >= 0.5:
        raise ValueError("timestamp drift reaches half a sample")
    return Capture(tuple(samples), fs, tuple(beats), residual)


def align(device: Capture, reference: Capture, max_lag_s: float = 2) -> dict:
    """Native-rate correlation; positive lag means device is late. No resampling."""
    if device.fs != reference.fs:
        raise ValueError("rehearsal requires equal sample rates; use full script to resample")
    if not math.isfinite(max_lag_s) or max_lag_s < 0:
        raise ValueError("max lag must be finite and nonnegative")
    dm = sum(device.samples) / len(device.samples)
    rm = sum(reference.samples) / len(reference.samples)
    d = [v - dm for v in device.samples]
    r = [v - rm for v in reference.samples]
    norm = math.sqrt(sum(v * v for v in d) * sum(v * v for v in r))
    if norm < 1e-9:
        raise ValueError("cannot align a flat signal")
    bound = int(max_lag_s * device.fs)
    # Same full-signal normalization and absolute correlation search as the full script.
    def score(lag):
        ds, rs = max(lag, 0), max(-lag, 0)
        n = min(len(d) - ds, len(r) - rs)
        return abs(sum(d[ds + i] * r[rs + i] for i in range(max(n, 0)))) / norm

    lag = max(range(-bound, bound + 1), key=score)
    ds, rs = max(lag, 0), max(-lag, 0)
    n = min(len(d) - ds, len(r) - rs)
    if n < 2 * device.fs:
        raise ValueError("aligned overlap shorter than two seconds")
    a, b = d[ds:ds + n], r[rs:rs + n]
    am, bm = sum(a) / n, sum(b) / n
    a, b = [v - am for v in a], [v - bm for v in b]
    scale = math.sqrt(sum(v * v for v in a) * sum(v * v for v in b))
    if scale < 1e-12:
        raise ValueError("cannot assess aligned overlap")
    return {"lag_samples": lag, "lag_seconds": lag / device.fs,
            "overlap_samples": n, "overlap_seconds": n / device.fs,
            "excluded_device_samples": len(d) - n,
            "excluded_reference_samples": len(r) - n,
            "correlation": max(-1.0, min(1.0, sum(x * y for x, y in zip(a, b)) / scale)),
            "lag_at_search_boundary": abs(lag) == bound}


def rehearse(device: Capture, reference: Capture) -> dict:
    if (len(device.samples), len(reference.samples), device.fs, reference.fs) != (3000, 3000, 250, 250):
        raise ValueError("expected synthetic fixture pair: 3000 samples each at 250 Hz")
    if reference.beats != BEATS:
        raise ValueError("reference beat marks differ from the 11 fixture annotations")
    alignment = align(device, reference)
    if (alignment["lag_samples"] != 37 or alignment["correlation"] < 0.999
            or alignment["lag_at_search_boundary"]):
        raise ValueError("synthetic alignment expectation failed")
    return {"status": "PASS", "scope": "synthetic fixture integrity and alignment only",
            "device_samples": len(device.samples), "reference_samples": len(reference.samples),
            "sample_rate_hz": device.fs, "sample_interval_seconds": 1 / device.fs,
            "timestamp_span_seconds": (len(device.samples) - 1) / device.fs,
            "capture_duration_seconds": len(device.samples) / device.fs,
            "reference_beats": len(reference.beats), "reference_peak_indices": reference.beats,
            "first_raw_adc": {"device": device.samples[0], "reference": reference.samples[0]},
            "max_timing_residual_samples": {"device": device.timing_residual_samples,
                                            "reference": reference.timing_residual_samples},
            "alignment": alignment}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", type=Path, default=FIXTURES / "device.csv")
    parser.add_argument("--reference", type=Path, default=FIXTURES / "reference.csv")
    parser.add_argument("--invalid-sample", action="store_true",
                        help="inject NaN into device sample 0 in memory; expected exit 1")
    args = parser.parse_args()
    try:
        device_text = args.device.read_text(encoding="utf-8-sig")
        if args.invalid_sample:
            rows = list(csv.reader(io.StringIO(device_text)))
            rows[1][rows[0].index("raw_adc")] = "nan"
            stream = io.StringIO(newline="")
            csv.writer(stream).writerows(rows)
            device_text = stream.getvalue()
        result = rehearse(load_csv(device_text),
                          load_csv(args.reference.read_text(encoding="utf-8-sig"), True))
    except (ValueError, OSError, IndexError) as exc:
        print(json.dumps({"status": "FAIL", "error": str(exc)}, allow_nan=False), file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
