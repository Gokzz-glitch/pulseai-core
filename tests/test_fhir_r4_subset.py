"""FHIR R4 structural checks, plus negative mutation tests (offline, stdlib only).

These check a strict subset of the R4 DiagnosticReport shape; they do NOT
substitute for official HL7 StructureDefinition/profile validation.
"""
import math
import re
import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from fhir_generator import generate_fhir_diagnostic_report


def validate_r4_subset(report):
    assert isinstance(report, dict)
    assert report["resourceType"] == "DiagnosticReport"
    assert report["status"] == "preliminary"
    assert re.fullmatch(r"[A-Za-z0-9\\-.]{1,64}", report["id"])
    assert report["subject"]["reference"].startswith("Patient/")
    assert isinstance(report["code"], dict)
    assert report["code"].get("coding")
    for k in ("effectiveDateTime", "issued"):
        datetime.fromisoformat(report[k].replace("Z", "+00:00"))
    assert isinstance(report["conclusion"], str)
    assert all("coding" not in item for item in report.get("conclusionCode", []))
    for ext in report["extension"]:
        assert ext["url"].startswith("http://pulseai.health/fhir/extension/")
        values = [k for k in ext if k.startswith("value")]
        assert len(values) == 1
        if values[0] == "valueDecimal":
            assert isinstance(ext[values[0]], (float, int))
            assert math.isfinite(ext[values[0]])
    return True


class FHIRTests(unittest.TestCase):
    def test_minimal_report(self):
        self.assertTrue(validate_r4_subset(
            generate_fhir_diagnostic_report("patient-1", "Review required", None)))

    def test_score_and_segment(self):
        report = generate_fhir_diagnostic_report(
            "patient-1", "Review required", 0.3,
            {"start_ms": 100, "end_ms": 500, "method": "rule_based"},
            confidence_source="rule")
        self.assertTrue(validate_r4_subset(report))
        self.assertEqual(report["status"], "preliminary")

    def test_bad_patient_ids(self):
        for patient_id in ("", "has spaces", "a/b", "x" * 65):
            with self.subTest(patient_id=patient_id), self.assertRaises(ValueError):
                generate_fhir_diagnostic_report(patient_id, "Review", None)

    def test_nonfinite_and_outside_range_scores(self):
        for value in (float("nan"), float("inf"), -0.1, 1.1, True):
            with self.subTest(value=value), self.assertRaises(ValueError):
                generate_fhir_diagnostic_report("p1", "Review", value)

    def test_unknown_provenance_rejected(self):
        with self.assertRaises(ValueError):
            generate_fhir_diagnostic_report("p1", "Review", None,
                                            confidence_source="untrusted")


if __name__ == "__main__":
    unittest.main()
