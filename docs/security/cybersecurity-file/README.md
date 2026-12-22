# Cybersecurity file (draft)

Status: DRAFT, written in the readiness round on top of the wave-1 hardening (sign-in and roles, device identity and
broker configuration, audit receipts, release manifest, consent and privacy, supply-chain lockfiles). It organises
evidence that already exists in the repository. It does not claim that any standard is met, it is not an independent
assessment, and the product has not been penetration-tested.

| File | Content |
|---|---|
| [01-data-flow-and-trust-boundaries.md](01-data-flow-and-trust-boundaries.md) | Data-flow diagram (ESP32, broker, backend, REST and WebSocket, browser, optional Firebase), assets, flows, six trust boundaries, assumptions |
| [02-threat-model.md](02-threat-model.md) | STRIDE per boundary, each threat mapped to a control with a file and a test, or to an open gap |
| [03-requirements-to-evidence.md](03-requirements-to-evidence.md) | Security requirements (authn/authz, device identity, transport, audit, release integrity, secrets, SBOM/SOUP, vulnerability handling, update and rollback) to evidence |
| [04-residual-risk.md](04-residual-risk.md) | The open gaps OG-01..OG-18, stated plainly, with the framework mapping caveats |
| `../../../SECURITY.md` | Vulnerability handling and coordinated disclosure policy (draft; contact left for the owner) |

Related, written earlier and not duplicated here: `docs/security/authn-authz.md`, `docs/security/device-identity.md`,
`docs/security/dependency-management.md`, `docs/ops/audit-log.md`, `docs/ops/broker.md`, `docs/ops/deployment.md`,
`docs/protocol/frame-v2.md`, `docs/regulatory/traceability.md`, `docs/regulatory/soup-register.md`.

## Keeping the links true

```
python scripts/security/check_threat_model.py          # human-readable
python scripts/security/check_threat_model.py --json   # machine-readable, exit code 1 on any problem
python -m pytest -q tests/test_threat_model_links.py   # the checker on this repository and on broken copies
```

The checker confirms that every cited path exists, that every `path::test_name` names a function defined in that file,
that every OG id used is defined, that `IMPLEMENTED` and `PARTIAL` rows cite a test, and that every boundary has all six
STRIDE letters. It also fails if the documents use any of the phrases the project must not use about itself. It does not
run the cited tests; the full suite does (`python -m pytest -q tests`).

## What only the owner can do

1. Fill the contact placeholders in `SECURITY.md` and accept or change the response targets.
2. Generate and hold the keys listed in OG-05, and decide when the release signature becomes mandatory.
3. Run the stack on a real host with a Docker daemon, with the broker version actually deployed (OG-06).
4. Flash and test the firmware on a board (OG-04).
5. Commission an external penetration test (OG-01) and decide on MFA or an identity provider (OG-02).
6. Review the Firebase project rules and the key's roles, or remove the optional path (OG-13).
7. Confirm with legal advice which incident-reporting and breach-notification duties apply (OG-10).

## Proposed traceability additions (historical, merged on 2026-12-22)

These were merged into `traceability.json` with final numbers. GAP-16 has since been closed by removing the listener.

Fragment in the format of COMMON rule 8, ready to be saved as docs/regulatory/fragments/A23.json (the integrator
renumbers). Standards strings name topics only; clause numbers are not asserted.

```json
{
  "requirements": [
    {"id": "REQ-A23-1",
     "text": "Every control cited in the cybersecurity threat model and the requirements-to-evidence table resolves to an existing file and an existing test function; every open-gap id used is defined; every trust boundary has all six STRIDE categories.",
     "standards": ["IEC 81001-5-1 (security risk management and verification topics; clause numbers: mapping to be confirmed)"],
     "tests": ["tests/test_threat_model_links.py::test_repository_documents_pass_the_checker",
               "tests/test_threat_model_links.py::test_a_test_name_that_does_not_exist_is_reported",
               "tests/test_threat_model_links.py::test_missing_stride_letter_and_missing_boundary_are_reported"]},
    {"id": "REQ-A23-2",
     "text": "The cybersecurity documents and SECURITY.md do not contain the phrases the project must not use about itself, and their relative links and paths resolve.",
     "standards": ["none (project claims rule)"],
     "tests": ["tests/test_threat_model_links.py::test_forbidden_phrases_are_reported",
               "tests/test_threat_model_links.py::test_broken_markdown_link_and_fenced_blocks"]}
  ],
  "hazards": [
    {"id": "HAZ-A23-1",
     "title": "Security documentation drifts from the code (a cited control or test is renamed, removed or never existed), so a reviewer relies on a control that is not there",
     "module": "docs/security/cybersecurity-file, scripts/security/check_threat_model.py",
     "severity": 2, "controls": ["REQ-A23-1", "REQ-A23-2"], "gaps": []},
    {"id": "HAZ-A23-2",
     "title": "Optional Firebase listener on sensors/esp32/bpm builds alert-style text from an unvalidated cloud value; only logged today (alert callback is None) but conflicts with the no-alarm intended use if re-wired",
     "module": "backend/firebase_service.py, backend/main.py",
     "severity": 3, "controls": [], "gaps": ["GAP-16"]}
  ],
  "gap_updates": [
    {"id": "GAP-05", "status": "unchanged", "note": "Firmware HMAC and TLS still unverified on hardware (OG-04); no secure boot or flash encryption."},
    {"id": "GAP-06", "status": "unchanged", "note": "Backend side tested; device side unverified; MAC is symmetric and has no freshness (OG-09)."},
    {"id": "GAP-07", "status": "unchanged", "note": "Closed in software; no MFA or SSO (OG-02); per-process state (OG-03). The GAP text cites OWASP ASVS 4.0 V2/V4 while the cybersecurity file uses ASVS 5.0 chapter names: align after checking the published text."},
    {"id": "GAP-09", "status": "unchanged", "note": "Same-host anchor and consistent rollback not detected (OG-08)."},
    {"id": "GAP-11", "status": "partly closed", "note": "SECURITY.md draft and threat model added; contact, targets and a scheduled audit are the owner's (OG-18, OG-07)."}
  ],
  "new_gaps_proposed": [
    {"id": "GAP-16", "text": "Remove or re-validate the optional Firebase BPM listener and the dead on_firebase_alert callback (OG-13)."},
    {"id": "GAP-17", "text": "No penetration test or external security review (OG-01)."},
    {"id": "GAP-18", "text": "Release-signing, device, token, receipt and broker keys not yet generated by the owner (OG-05)."},
    {"id": "GAP-19", "text": "No incident-response or statutory-reporting procedure (OG-10)."}
  ]
}
```

Other integration notes: no new dependencies, no new environment variables, no change to `backend/`. Suggested
follow-ups outside this folder: add `python scripts/security/check_threat_model.py` as a step in the `checks` job of
`.github/workflows/ci.yml` (owned by the CI agent); link this folder from the README; correct the stale
`device_auth_hook` paragraph in `docs/protocol/frame-v2.md` (it describes the hook as a placeholder that fails closed
until the device-auth module replaces it, but `backend/device_auth.py` is now wired in `backend/ingestion.py`).
