"""Every prediction says where its score came from, and FHIR reports stay preliminary.

Runs on the rules-only path (no TensorFlow), like the rest of CI:
    python test_confidence_labels.py
"""
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "backend"))

from fhir_generator import generate_fhir_diagnostic_report  # noqa: E402
from ml_model import ArrhythmiaEngine  # noqa: E402
from signal_processing import FS, SEGMENT_LEN  # noqa: E402

ALLOWED_SOURCES = {"rule", "model_output"}


def windows():
    rng = np.random.default_rng(42)
    t = np.arange(SEGMENT_LEN) / FS
    yield "empty", []
    yield "flat", np.zeros(SEGMENT_LEN).tolist()
    yield "noise", rng.normal(0, 1, SEGMENT_LEN).tolist()
    beats = np.zeros(SEGMENT_LEN)
    beats[::int(FS * 0.8)] = 1.0  # 75 bpm spikes
    yield "regular", (np.convolve(beats, np.hanning(25), "same") + 0.02 * np.sin(2 * np.pi * 0.3 * t)).tolist()
    irregular = np.zeros(SEGMENT_LEN)
    irregular[np.sort(rng.choice(SEGMENT_LEN, 9, replace=False))] = 1.0
    yield "irregular", np.convolve(irregular, np.hanning(25), "same").tolist()


def main() -> int:
    engine = ArrhythmiaEngine()
    failures = []
    for name, w in windows():
        before = len(failures)
        res = engine.predict(w)
        src = res.get("confidence_source")
        if src not in ALLOWED_SOURCES:
            failures.append(f"{name}: confidence_source={src!r}")
        if res.get("confidence_calibrated") is not False:
            failures.append(f"{name}: confidence_calibrated={res.get('confidence_calibrated')!r}")
        if engine.model is None and src != "rule":
            failures.append(f"{name}: no model loaded but source is {src!r}")
        print(f"[{'PASS' if len(failures) == before else 'FAIL'}] {name:<10} -> {res.get('classification')} "
              f"(score {res.get('confidence')}, source {src})")

    rep = generate_fhir_diagnostic_report("p1", "Atrial Fibrillation (AFib)", 0.8,
                                          {"start_ms": 0, "end_ms": 2000}, confidence_source="rule")
    ext = {e["url"].rsplit("/", 1)[-1]: e for e in rep["extension"]}
    checks = {
        "status is preliminary": rep["status"] == "preliminary",
        "no SNOMED coding on conclusion": all("coding" not in c for c in rep["conclusionCode"]),
        "confidence-calibrated is false": ext.get("confidence-calibrated", {}).get("valueBoolean") is False,
        "confidence-source carried": ext.get("confidence-source", {}).get("valueString") == "rule",
        "saliency window, not gradcam": "saliency-window" in ext and not any("gradcam" in k for k in ext),
        "no fabricated archive URL": "presentedForm" not in rep,
    }
    no_conf = generate_fhir_diagnostic_report("p1", "Other Arrhythmia", None)
    checks["missing score is omitted, not defaulted"] = not any(
        e["url"].endswith("/confidence") for e in no_conf["extension"])
    for label, ok in checks.items():
        print(f"[{'PASS' if ok else 'FAIL'}] FHIR: {label}")
        if not ok:
            failures.append(f"FHIR: {label}")

    if failures:
        print("\nFAILED:\n  " + "\n  ".join(failures))
        return 1
    print("\nAll confidence-label checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
