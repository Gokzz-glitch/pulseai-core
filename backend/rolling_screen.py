"""Experimental CPU replay. A decision uses the current and three past blocks only."""
from collections import deque
import numpy as np
from context_screen import context_features, predict_scores
from ventricular_screen import features


class RollingScreen:
    def __init__(self):
        self.blocks = deque(maxlen=4)

    def reset(self):
        self.blocks.clear()

    def push(self, block):
        x = np.asarray(block, dtype=float)
        if x.shape != (1000,) or not np.isfinite(x).all() or np.ptp(x) < 1e-6:
            self.reset()
            raise ValueError("Expected 2 s of finite, nonconstant 500 Hz samples")
        self.blocks.append(x.copy())
        # Recompute over bounded history to keep identical start-up behavior.
        return context_features(np.concatenate(self.blocks), fs=500)[-1]


def combined(context, cleaned):
    # Add spectral and shape statistics of the current block, no peak template.
    return np.column_stack([context, features(cleaned)[:, :28]])


def score(model, context, cleaned):
    x = combined(context, cleaned)
    return predict_scores(model, x[:, model["columns"]] if "columns" in model else x)
