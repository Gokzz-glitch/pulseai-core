#!/usr/bin/env python3
"""Fail if user-facing text makes a claim the evidence in this repo does not support.

Checked: README.md, MASTER.md, the root demo pages, both frontends and the backend.
Not checked: docs/ (plans and FAIL reports that name the gates they test against),
test_results/, execution_log.md and TODO.md (history), scripts/.

Identifiers such as gradCamExt or .gradcam-box are not matched (no hyphen).
A match is ignored when "not", "no", "never" or "despite" appears in the 40
characters before it ("not Grad-CAM", "no federated learning"). To keep a line that
quotes a claim on purpose, add the marker "claims-ok" to that line.

    python scripts/check_claims.py      # exit 0 clean, 1 with findings
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

INCLUDE = re.compile(
    r"^(README\.md|MASTER\.md|[^/]+\.html|backend/[^/]+\.py|"
    r"frontend/src/.+\.(tsx?|css)|frontend_runtime/src/.+\.(tsx?|css))$"
)

HIGH = r"(?:8[5-9]|9\d|100)(?:\.\d+)?\s*%"
DENY = [
    (rf"(?:>|&gt;|≥|over\s+)\s*\d+(?:\.\d+)?\s*%\s*(?:accura|sensitiv|specific)", "threshold accuracy claim"),
    (rf"{HIGH}\s*(?:accura|sensitiv|specific)", "high accuracy figure"),
    (rf"(?:accura\w*|sensitiv\w*|specific\w*)\s*(?:of|:|=)?\s*(?:>|&gt;|≥)?\s*{HIGH}", "high accuracy figure"),
    (r"state[- ]of[- ]the[- ]art|\bSOTA\b", "state of the art"),
    (r"highly accurate|clinical[- ]grade|medical[- ]grade|hospital[- ]grade|production[- ]ready", "grade/readiness claim"),
    (r"(?<![\w.\-])grad-cam", "Grad-CAM (none is computed)"),
    (r"federated", "federated learning (none exists)"),
    (r"transmixer", "TransMixer (no such model here)"),
    (r"complies with|compliant with|\bcertified\b|ABDM[- ]compatible|FDA[- ](?:approved|cleared)", "compliance claim"),
    (r"""["']?status["']?\s*:\s*["']final["']""", 'FHIR status "final" (must be preliminary)'),
]
DENY = [(re.compile(p, re.IGNORECASE), why) for p, why in DENY]

# Regulatory and privacy-law claims (ADR-0001). A line passes when it states the
# negative or the provisional status, e.g. "not CDSCO-licensed" or "provisional
# CDSCO Class B". Each tuple: pattern, reason, exemption.
_NEGATED = r"\b(not|no|never|without|unlicensed|provisional\w*|pending|until|before|would|if)\b"
REGULATORY = [
    (re.compile(r"\b(cdsco|fda|ce|bis)[- ]?(approved|cleared|certified|registered|licen[cs]ed|marked)\b", re.I),
     "regulatory approval claim", re.compile(_NEGATED, re.I)),
    (re.compile(r"\bcdsco\s+class\s+[a-d]\b", re.I),
     "regulatory class claim (say provisional and link the analysis)", re.compile(_NEGATED, re.I)),
    (re.compile(r"\b(dpdp|gdpr|abdm|hipaa|nabh|iso\s?27001)(\s+act)?(\s+20\d\d)?[- ](compliant|verified|certified|ready)\b", re.I),
     "privacy-law compliance claim", re.compile(_NEGATED, re.I)),
    (re.compile(r"\b(iso\s?13485|iso\s?14971|iec\s?62304|iec\s?62366|iec\s?60601[-\d]*|iec\s?81001)(:\d{4})?\s+(certified|compliant|conformant|accredited)\b", re.I),
     "standards conformity claim", re.compile(_NEGATED, re.I)),
    (re.compile(r"\bnon[- ]samd\b", re.I), "SaMD status claim (rhythm analysis software is SaMD by function)", re.compile(r"$^")),
    (re.compile(r"\bclinically\s+(validated|proven)\b", re.I),
     "clinical validation claim", re.compile(_NEGATED, re.I)),
    (re.compile(r"\b(ventricular (tachycardia|fibrillation)|\bVT\b|\bVF\b)\s+(detection|detected|alarm|alert)", re.I),
     "VT/VF detection claim (out of intended use, ADR-0001)", re.compile(_NEGATED, re.I)),
]
NEGATION = re.compile(r"\b(?:not|no|never|despite)\b", re.IGNORECASE)


def tracked_files() -> list[Path]:
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return [ROOT / f for f in out.splitlines() if INCLUDE.match(f)]


def scan(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8", errors="ignore")
    lines = text.splitlines()
    findings = []
    for rx, why in DENY:
        for m in rx.finditer(text):
            lineno = text.count("\n", 0, m.start()) + 1
            line = lines[lineno - 1] if lineno <= len(lines) else ""
            if "claims-ok" in line:
                continue
            if NEGATION.search(text[max(0, m.start() - 40):m.start()]):
                continue
            findings.append(f"{path.relative_to(ROOT)}:{lineno}: {why}: {line.strip()[:120]}")
    for lineno, line in enumerate(lines, 1):
        if "claims-ok" in line:
            continue
        for rx, why, exempt in REGULATORY:
            if rx.search(line) and not exempt.search(line):
                findings.append(f"{path.relative_to(ROOT)}:{lineno}: {why}: {line.strip()[:120]}")
                break
    return findings


def main() -> int:
    findings = [f for p in tracked_files() for f in scan(p)]
    for f in findings:
        print(f)
    if findings:
        print(f"\n{len(findings)} unsupported claim(s). See README.md 'Status' for the measured numbers.")
        return 1
    print("claims check: clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())
