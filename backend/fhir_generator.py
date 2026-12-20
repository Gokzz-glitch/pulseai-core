import uuid
import math
import re
from datetime import datetime
import json
from typing import Optional

EXT_BASE = "http://pulseai.health/fhir/extension"

# Conclusions are sent as text only, with no SNOMED CT code. The old code sent
# 426177001 (sinus bradycardia) for every non-AFib flag, and 164889003 (atrial
# fibrillation) for "AFib" calls, but the CNN output that the engine labels AFib
# was trained to flag any non-normal beat (scripts/train_realtime_mitbih_model.py).
# Add a code here only for a label whose meaning has been validated.
_SNOMED: dict = {}


def _conclusion_code(classification: str) -> dict:
    hit = _SNOMED.get(classification.strip())
    if hit is None:
        return {"text": classification}
    code, display = hit
    return {
        "coding": [{"system": "http://snomed.info/sct", "code": code, "display": display}],
        "text": classification,
    }


def generate_fhir_diagnostic_report(
    patient_id: str,
    classification: str,
    confidence: Optional[float],
    explainability_map: Optional[dict] = None,
    confidence_source: str = "unknown",
) -> dict:
    """Build an HL7 FHIR R4-shaped DiagnosticReport for one flagged ECG window.

    What this is and is not:
    - Status is "preliminary": the output of an unvalidated research prototype
      that a clinician must confirm. It is never "final".
    - The score is not a calibrated probability. Two extensions say so:
      confidence-calibrated (always false today) and confidence-source
      ("model_output", "rule" or "remote_unverified").
    - The saliency extension is a rule-based time window from the signal
      heuristics, not Grad-CAM: no gradient attribution is computed.
    - It has not been validated against ABDM or any FHIR profile.
    """
    if not re.fullmatch(r"[A-Za-z0-9\\-.]{1,64}", patient_id):
        raise ValueError("Patient reference ID must be a valid FHIR id")
    if not isinstance(classification, str) or not classification.strip():
        raise ValueError("classification must be nonempty")
    if confidence is not None and (
        isinstance(confidence, bool) or not isinstance(confidence, (int, float))
        or not math.isfinite(confidence) or not 0 <= confidence <= 1
    ):
        raise ValueError("confidence must be a finite score in [0,1]")
    if confidence_source not in {"rule", "model_output", "remote_unverified", "unknown"}:
        raise ValueError("unknown confidence source")
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    report_id = str(uuid.uuid4())

    extensions = [
        {"url": f"{EXT_BASE}/confidence-calibrated", "valueBoolean": False},
        {"url": f"{EXT_BASE}/confidence-source", "valueString": confidence_source},
    ]
    if confidence is not None:
        extensions.insert(0, {"url": f"{EXT_BASE}/confidence", "valueDecimal": confidence})

    fhir_report = {
        "resourceType": "DiagnosticReport",
        "id": report_id,
        "status": "preliminary",
        "category": [
            {
                "coding": [
                    {
                        "system": "http://loinc.org",
                        "code": "LP29708-2",
                        "display": "Cardiology"
                    }
                ]
            }
        ],
        "code": {
            "coding": [
                {
                    "system": "http://snomed.info/sct",
                    "code": "85994008",
                    "display": "Electrocardiogram"
                }
            ],
            "text": "1-lead ECG window flagged by PulseAI (research prototype, not a medical device)"
        },
        "subject": {
            "reference": f"Patient/{patient_id}"
        },
        "effectiveDateTime": now,
        "issued": now,
        "performer": [
            {
                "reference": "Device/PulseAI-Engine",
                "display": "PulseAI rhythm engine (unvalidated)"
            }
        ],
        "conclusion": classification,
        "conclusionCode": [_conclusion_code(classification)],
        "extension": extensions,
    }

    if explainability_map:
        # Rule-based segment of interest from the signal heuristics, for review.
        fhir_report["extension"].append({
            "url": f"{EXT_BASE}/saliency-window",
            "valueString": json.dumps(explainability_map)
        })

    return fhir_report
