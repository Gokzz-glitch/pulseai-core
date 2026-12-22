"""Seeded synthetic ECG strips for safety tests (not for performance claims)."""
import numpy as np

FS = 500


def strip(hr=72.0, seconds=30.0, irregular=0.0, p_waves=True, fib=0.0, wide=False, seed=0):
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * FS)) / FS
    x = np.zeros_like(t)
    beat = 0.3
    while beat < seconds:
        if p_waves:
            x += 0.15 * np.exp(-((t - beat + 0.16) ** 2) / (2 * 0.02 ** 2))
        w = 0.03 if wide else 0.01
        x += 1.2 * np.exp(-((t - beat) ** 2) / (2 * w ** 2))
        x -= 0.2 * np.exp(-((t - beat - 0.03) ** 2) / (2 * 0.01 ** 2))
        x += 0.3 * np.exp(-((t - beat - 0.28) ** 2) / (2 * 0.05 ** 2))
        rr = 60.0 / hr
        beat += rr * (1.0 + irregular * rng.uniform(-1.0, 1.0))
    if fib:
        x += fib * np.sin(2 * np.pi * 6.0 * t + rng.normal(0, 0.6, t.size).cumsum() * 0.05)
    return x + 0.01 * rng.standard_normal(t.size)


def add_artefacts(x, snr_db=25.0, mains_hz=50.0, wander=0.3, seed=1):
    rng = np.random.default_rng(seed)
    t = np.arange(x.size) / FS
    p_sig = float(np.mean(x ** 2))
    noise = rng.standard_normal(x.size) * np.sqrt(p_sig / (10 ** (snr_db / 10)))
    return x + noise + 0.1 * np.sin(2 * np.pi * mains_hz * t) + wander * np.sin(2 * np.pi * 0.25 * t)


def vf_like(seconds=30.0, seed=2):
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * FS)) / FS
    phase = 2 * np.pi * 5.0 * t + np.cumsum(rng.normal(0, 0.3, t.size))
    amp = 1.0 + 0.5 * np.cumsum(rng.standard_normal(t.size)) / 200.0
    return np.sin(phase) * amp
