"""Closed JSON Schema for the R4 fields PulseAI emits, not an ABDM profile."""
import sys
import unittest
from pathlib import Path
from jsonschema import Draft7Validator, FormatChecker
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"backend"))
from fhir_generator import EXT_BASE, generate_fhir_diagnostic_report


def obj(**fields):
    return dict(type="object", required=list(fields), properties=fields,
                additionalProperties=False)


def many(item):
    return dict(type="array", minItems=1, items=item)


text = dict(type="string", minLength=1, pattern=r"\S")
coding = many(obj(system=dict(type="string", format="uri"), code=text, display=text))
date = dict(type="string", format="date-time", pattern=r"T\d\d:\d\d:\d\d.*(Z|[+-]\d\d:\d\d)$")


def ext(name, key, rule):
    return obj(url={"const": EXT_BASE+"/"+name}, **{key: rule})


schema = obj(resourceType={"const": "DiagnosticReport"},
             id=dict(type="string", pattern=r"^[A-Za-z0-9.-]{1,64}$"),
             status={"const": "preliminary"}, category=many(obj(coding=coding)),
             code=obj(coding=coding, text=text),
             subject=obj(reference=dict(type="string", pattern=r"^Patient/[A-Za-z0-9.-]{1,64}$")),
             effectiveDateTime=date, issued=date, conclusion=text,
             conclusionCode=many(obj(text=text)),
             extension=many(dict(oneOf=[
                 ext("confidence", "valueDecimal", dict(type="number", minimum=0, maximum=1)),
                 ext("confidence-source", "valueString",
                     dict(enum=["rule", "model_output", "remote_unverified", "unknown"])),
                 ext("confidence-calibrated", "valueBoolean", {"const": False}),
                 ext("saliency-window", "valueString", text)])))
Draft7Validator.check_schema(schema)
validator = Draft7Validator(schema, format_checker=FormatChecker())


class ReportSchema(unittest.TestCase):
    def test_export(self):
        for score in (None, 0, .4, 1):
            validator.validate(generate_fhir_diagnostic_report("p.1", "Review", score,
                               {"method": "median_occlusion"}, "model_output"))

    def test_mutations(self):
        for mutate in [lambda r: r.pop("code"), lambda r: r.update(status="final"),
                       lambda r: r.update(issued="2026-01-01"),
                       lambda r: r.update(performer=[{"reference": "Device/test"}]),
                       lambda r: r["extension"][0].update(valueBoolean=True),
                       lambda r: r["code"]["coding"][0].update(unexpected=0),
                       lambda r: r["subject"].update(reference="Patient/../1")]:
            report = generate_fhir_diagnostic_report("p1", "Review", .5)
            mutate(report)
            self.assertFalse(validator.is_valid(report))
