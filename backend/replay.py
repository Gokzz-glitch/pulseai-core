"""Offline replay of public ECG strips through the live pipeline (demo, ADR-0002).

The pack (replay_data/cinc2017-replay-pack.json, built by
scripts/build_replay_pack.py) holds eight 30 s PhysioNet/CinC 2017 strips with
their dataset labels. A replay feeds one strip, sample by sample, into the same
callback as a live device, so the dashboard shows the waveform and the strip
analysis exactly as it would for a recording from the sensor. It plays once and
stops; nothing is looped or joined to another recording.
"""
from __future__ import annotations

import base64
import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Optional

import numpy as np
from scipy import signal as sps

FS_OUT = 500  # the backend's sampling rate (signal_processing.FS)
PACK_PATH = Path(os.getenv("PULSEAI_REPLAY_PACK",
                           str(Path(__file__).resolve().parent / "replay_data" / "cinc2017-replay-pack.json")))
MAX_SPEED = 4.0


def decode(rec: dict) -> np.ndarray:
    """Original integer samples as float (1000 units per mV, as distributed)."""
    raw = base64.b64decode(rec["samples_b64_int16le"])
    return np.frombuffer(raw, dtype="<i2").astype(np.float64)


def to_backend_rate(x: np.ndarray, fs_in: int = 300) -> list:
    """Resample to 500 Hz the same way scripts/rhythm_fit_eval.py does (polyphase 5/3)."""
    g = np.gcd(FS_OUT, fs_in)
    return sps.resample_poly(x, FS_OUT // g, fs_in // g).tolist()


@lru_cache(maxsize=1)
def load_pack(path: str = str(PACK_PATH)) -> Optional[dict]:
    p = Path(path)
    if not p.is_file():
        return None
    return json.loads(p.read_text())


def catalogue() -> list:
    pack = load_pack()
    if not pack:
        return []
    return [{"name": r["name"], "label": r["label"], "label_text": r["label_text"],
             "seconds": r["seconds"], "expected": r["expected"]} for r in pack["records"]]


def strip(name: str) -> Optional[tuple]:
    """(record metadata, samples at 500 Hz) or None when the name is not in the pack."""
    pack = load_pack()
    for rec in (pack or {}).get("records", []):
        if rec["name"] == name:
            return rec, to_backend_rate(decode(rec), int(rec["fs"]))
    return None


def pack_info() -> dict:
    pack = load_pack() or {}
    return {k: pack.get(k) for k in ("source", "source_url", "licence", "attribution", "caveat", "selection")}
