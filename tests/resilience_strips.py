"""Fixed strip set used to prove that the resilience changes do not alter analysis results.

`golden_strips()` yields (name, samples, fs) for the 8-strip replay pack and a fixed set of
tests/ecg_synth strips. tests/fixtures/resilience_golden.json was produced from the base commit
(before any A20 change) with `python tests/resilience_strips.py --regen`; results are compared
after rounding every float to 6 decimals.
"""
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "backend"))
os.environ.setdefault("PULSEAI_AUDIT_LOG_PATH", "/tmp/pulseai-test-audit.log")

GOLDEN = HERE / "fixtures" / "resilience_golden.json"


def golden_strips():
    import replay
    from ecg_synth import FS, add_artefacts, strip, vf_like
    for rec in replay.catalogue():
        yield "replay:" + rec["name"], replay.strip(rec["name"])[1], 500.0
    yield "synth:regular72", strip(hr=72).tolist(), float(FS)
    yield "synth:af95", strip(hr=95, irregular=0.35, p_waves=False, fib=0.05).tolist(), float(FS)
    yield "synth:short3s", strip(seconds=3).tolist(), float(FS)
    yield "synth:noisy", add_artefacts(strip(hr=70, seed=3)).tolist(), float(FS)
    yield "synth:vflike", vf_like().tolist(), float(FS)
    yield "synth:brady40", strip(hr=40, seed=4).tolist(), float(FS)
    yield "synth:flat", [0.0] * 15000, float(FS)


def normalise(obj):
    """Round floats so that the comparison is stable across BLAS builds (6 decimals)."""
    if isinstance(obj, float):
        return round(obj, 6)
    if isinstance(obj, dict):
        return {k: normalise(v) for k, v in sorted(obj.items())}
    if isinstance(obj, (list, tuple)):
        return [normalise(v) for v in obj]
    return obj


def regenerate() -> None:
    import main
    out = {name: normalise(main._analyse(list(x), "golden", fs=fs)) for name, x, fs in golden_strips()}
    # the FHIR report carries a wall-clock timestamp and a random id
    for res in out.values():
        res.pop("fhir_report", None)
    GOLDEN.write_text(json.dumps(out, indent=1, sort_keys=True))
    print(f"wrote {GOLDEN} ({len(out)} strips)")


if __name__ == "__main__":
    if "--regen" in sys.argv:
        regenerate()
