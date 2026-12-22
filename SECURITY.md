# Security policy

Status: DRAFT written by the project's engineering tooling for the owner to review. Contact details, response times
and the safe-harbour wording below are **proposals** until the owner edits and accepts them. Nothing here is a
commitment yet, and the safe-harbour text has not had legal review.

This is a private repository. Don't report security problems in public issues.

## How to report

Report a suspected vulnerability privately to the owner, either as a private security advisory on this repository or by
messaging @Gokzz-glitch on GitHub. Include the affected file, endpoint or version and the steps to reproduce.

- Security contact (owner to fill in before this file is relied on): `<OWNER-TO-FILL: security contact email or private-advisory URL>`
- Encryption key for reports (optional, owner to fill in): `<OWNER-TO-FILL: public key fingerprint, or "none">`

Please do not include real patient, farmer or driver data in a report, issue, commit or test fixture. Use synthetic data.
Secrets never go in this repository; configuration comes from environment variables (see the `.env.example` files).

## Scope

In scope (proposal):

- The backend API and WebSocket (`backend/`), the dashboard (`frontend/`), the deployment files (`docker-compose.prod.yml`,
  `deploy/`), the device firmware sketch (`hardware/`), and the scripts that handle keys, users and the audit log
  (`scripts/`).
- Anything that lets someone read ECG-derived data without sign-in, act above their role, forge or replay device frames,
  alter or hide audit records, bypass the release check, or change a rhythm result without a code change.

Out of scope (proposal):

- Findings that need physical or root access to a host the reporter already controls, social engineering, volumetric
  denial of service, and automated scanner output with no demonstrated impact.
- Third-party services (Firebase projects, GitHub, package registries): report those to their operators. Tell us as well if
  PulseAI's use of them is affected.
- Development mode (no auth settings, no `PULSEAI_DEPLOYMENT_ENV=production`) is open by design; see
  `docs/security/authn-authz.md`.

A report that could cause a wrong rhythm category to be shown is also a patient-safety matter and will be handled with the
hazard process in `docs/regulatory/risk-register.md`, not only as a security fix.

## Response targets (PROPOSAL, owner decides; not measured, not promised)

| Step | Proposed target |
|---|---|
| Acknowledge the report | within 5 business days |
| First assessment and severity (CVSS v3 base score as a guide) | within 10 business days |
| Fix or documented mitigation, critical | within 14 days of confirmation |
| Fix or documented mitigation, high | within 30 days |
| Fix or documented mitigation, medium | within 90 days |
| Fix or documented mitigation, low | next scheduled release |
| Coordinated public disclosure | 90 days after the report, earlier once a fix is available, later by agreement |

For vulnerabilities in third-party packages the proposed patch deadlines in `docs/security/dependency-management.md`
(section 4) apply instead. This is a one-person project: the targets assume the owner is reachable, and the contact
above is monitored (open gap OG-18 in `docs/security/cybersecurity-file/04-residual-risk.md`).

## Coordinated disclosure (PROPOSAL)

1. Report privately. Do not publish details, proofs of concept or affected deployments before the disclosure date.
2. We confirm, fix, and tell the reporter when a fix is available. We credit the reporter if they want that.
3. If a fix is not ready by the disclosure date, we agree a new date with the reporter in writing.
4. No bug bounty is offered and no CVE assignment is promised.

## Safe harbour (DRAFT wording, needs the owner's and a lawyer's review)

If you make a good-faith effort to follow this policy, test only against your own instance or against systems the owner
has told you in writing you may test, avoid reading, changing or keeping other people's data, stop and report as soon as
you see personal data, and give us reasonable time to fix the issue, the owner intends not to start legal action about
that research. This text is not a legal waiver and does not bind third parties such as hosting or cloud providers.

## Supported versions (PROPOSAL)

Only the current head of the main development branch is considered. No tagged release line is maintained and no fixes are
back-ported.

## Statutory reporting

Whether the owner has a duty to report some incidents to authorities (for example under the CERT-In Directions of April
2022 or the DPDP Act 2023) depends on the owner's legal status and has not been confirmed. No incident-response procedure
is written yet (OG-10). Treat this as to be confirmed with legal advice.

## What exists today

The technical evidence, the threat model and the list of what is not done are in `docs/security/cybersecurity-file/`.
The product has not been penetration-tested.
