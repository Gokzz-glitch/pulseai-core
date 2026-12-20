"""Research-only two-second MLII screen. Scores are uncalibrated."""
import numpy as np
from scipy.special import expit


def features(windows):
    x = np.asarray(windows, dtype=float)
    if x.ndim != 2 or x.shape[1] != 1000 or not np.isfinite(x).all():
        raise ValueError("Expected finite 2 s windows at 500 Hz")
    x = x - np.median(x, axis=1, keepdims=True)
    x /= np.maximum(np.std(x, axis=1, keepdims=True), 1e-8)
    power = abs(np.fft.rfft(x, axis=1)) ** 2
    bands = [np.log1p(power[:, i:i+6].sum(axis=1)) for i in range(1, 81, 6)]
    stats = []
    for a in (x, np.diff(x, axis=1)):
        stats.extend(np.percentile(a, [0, 2, 10, 90, 98, 100], axis=1))
        stats.append(np.mean(abs(a), axis=1))
    # Local morphology around largest absolute deflection, without label timing.
    center = abs(x).argmax(axis=1)
    aligned = np.pad(x, ((0, 0), (150, 150)))[
        np.arange(len(x))[:, None], center[:, None] + np.arange(300)]
    return np.column_stack([*bands, *stats, aligned.reshape(-1, 30, 10).mean(axis=2)])


def scores(model, windows):
    z = (features(windows) - model["mean"]) / model["scale"]
    return expit(z @ model["weights"] + model["bias"])


def explain(model, window):
    batch = np.tile(window, (11, 1))
    for i in range(10):
        batch[i+1, i*100:(i+1)*100] = np.median(window)
    p = scores(model, batch)
    delta = p[0] - p[1:]
    k = int(delta.argmax())
    return {"method": "median_occlusion", "target": "V_present",
            "score": float(p[0]), "delta_per_200ms": delta.tolist(),
            "start_ms": 200*k if delta[k] > 0 else None,
            "end_ms": 200*(k+1) if delta[k] > 0 else None}
