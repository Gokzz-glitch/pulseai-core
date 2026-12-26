# 04. Residual risk and open gaps

Status: DRAFT. This list is deliberately plain. The threat model ([02](02-threat-model.md)) and the requirements table
([03](03-requirements-to-evidence.md)) point here by OG id. A gap listed here is not a promise of a date; the "what
would close it" column is a proposal for the owner.

## What to say first

- **Not penetration-tested.** No external security review, no black-box scan, no fuzzing of the HTTP surface beyond the
  unit tests cited. The plan for a third-party test would have to be written (OG-01).
- **No MFA, no SSO, no password-reset flow.** Sign-in is a password and a bearer token (OG-02).
- **Single process.** One backend worker by design. Token revocation, login throttles, rate-limit buckets, the device
  boot history and rejection counters live in that process's memory and reset on restart (OG-03).
- **Per-process limits.** Every rate limit and cap is per process, per principal or per IP as seen by that process; they
  are not shared and not enforced at the TLS proxy (OG-03, OG-17).
- **Firmware unverified on hardware.** The ESP32 sketch (HMAC, TLS with a pinned CA, timing) compiles with pinned tools, its MAC passes the
  known-answer vector in Espressif's emulator, and the backend accepts its frames on a PC. It has not run on a board (OG-04).
- **Keys the owner must generate do not exist yet:** the release-signing key, per-device keys, the token secret, the
  audit receipt key and the broker CA. Until then the release manifest proves consistency, not origin (OG-05).
- **Broker verified only with Mosquitto 2.0.18 on the build machine.** `deploy/mosquitto/verify_broker.py` passed
  there. The compose stack has never been started on a Docker daemon in this environment (OG-06).

## Open gaps

| ID | Gap | What exists today | What would close it (proposal) | Needs the owner |
|---|---|---|---|---|
| OG-01 | No penetration test or external review; no black-box scan of the running API | Unit tests per control; `docs/security/authn-authz.md` states the same limit | A scoped third-party test of the deployed stack with a written rules-of-engagement and a re-test; a local black-box smoke script run in CI | yes: budget and choice of tester |
| OG-02 | No MFA, SSO or OIDC; no self-service password change or reset; no lockout beyond the throttle; no password-breach check | scrypt hashes, 12-character minimum, per-(user, IP) throttle, short token TTL (default 15 min) | Add a second factor or delegate sign-in to an identity provider; document the operator procedure for resetting a user with `scripts/pulseai_users.py` | yes |
| OG-03 | Single process and per-process state: revocation list, login throttle, rate buckets, device boot history, rejection counters; no high availability | Production start refuses `WEB_CONCURRENCY > 1`; tests pin the per-process behaviour; `docs/adr` records the single-worker choice | A shared store (for example a small database or Redis) before any second worker; until then keep one worker and short token TTL | no |
| OG-04 | Firmware unverified on hardware; no secure boot, flash encryption or secure element; the device key is extractable from a dumped flash; the board does not check certificate dates (core built without them), so an expired certificate from our CA is accepted | Source-level `setCACert` with no `setInsecure`; HMAC through mbedtls; revocation in the backend | Run the sketch on a board; enable flash encryption and secure boot on the ESP32 where the part supports it; run a timing and TLS test against the real broker | yes: hardware |
| OG-05 | Keys not yet generated: release-signing key (Ed25519), per-device keys, `PULSEAI_TOKEN_SECRET`, audit receipt key, broker CA and server certificate | `scripts/release_manifest.py` can sign and verify; `scripts/provision_device.py` generates device keys; `PULSEAI_REQUIRE_RELEASE_SIGNATURE` defaults to `0` | Owner generates the keys offline, stores the signing key off the deployment host, sets the signature requirement to `1`, records the public key fingerprint in the release notes | yes |
| OG-06 | Broker verified only with Mosquitto 2.0.18 locally; compose stack never run on a Docker daemon; no flood or load test of the broker; Mosquitto has no per-client rate limit; no certificate rotation or expiry-alert procedure | `deploy/mosquitto/verify_broker.py` (17 checks) passed against 2.0.18; static compose and Dockerfile tests | Bring the stack up on a real host and run the same checks against the version actually deployed; add a certificate-expiry alert | yes: a host |
| OG-07 | Supply chain: container images not scanned, signed or attested; base image digests not pinned; SBOM job, Dependabot and `scripts/deps/audit_all.sh` not exercised in this environment; no package provenance beyond pip hashes | Lockfiles with sha256 hashes, SOUP register, proposed patch deadlines in `docs/security/dependency-management.md`, a CycloneDX SBOM job in `.github/workflows/ci.yml` (not run here) | Run the audit script and the SBOM job on GitHub; pin base digests; scan images; keep the first SBOM as a release artefact | yes: GitHub access |
| OG-08 | Audit anchoring: the receipt file is on the same host unless the operator points it elsewhere; a consistent rollback of chain and receipts, or an attacker holding the receipt key and both files, is not detected; up to 100 records or 300 s can be lost in a crash | Hash chain, HMAC receipts, startup verification, retention and rotation (`docs/ops/audit-log.md`) | Ship receipts to an append-only off-host sink; keep the receipt key off the application host | yes |
| OG-09 | Frame freshness and key symmetry: the MAC does not cover freshness; boot history is small, in memory and empty after a restart; the backend holds every device key, so the MAC attributes a frame to a key holder, not to one device | Sequence and timing checks turn gaps into POOR_RECORDING; replay of an earlier boot refused while remembered | Persist boot history; consider per-device asymmetric keys or certificates (needs firmware work and hardware) | no |
| OG-10 | Detection and response: no intrusion detection, WAF or log aggregation; rejection counters are in memory; alerts reach nobody until the owner starts monitoring and names a receiver, and nothing outside the machine watches it; no incident-response or CERT-In reporting procedure is written (`docs/ops/runbook.md` covers operating faults only) | `/metrics`, Prometheus and Alertmanager with tested alert rules (`deploy/monitoring/`), request IDs, audit chain | Write an incident-response procedure and a vulnerability-report intake; name who is told about an alert; decide on log shipping. CERT-In reporting duties: mapping to be confirmed with the owner's legal adviser | yes |
| OG-11 | Shared machine API key: every machine caller is one identity at role operator, so actions cannot be told apart in the audit log | Key capped at operator, never admin, cannot refresh or hold a session | Issue one key per machine caller or move machines to device-style per-client credentials | no |
| OG-12 | Dashboard: the bearer token lives in browser memory, so any cross-site scripting flaw exposes it; no frontend security review against the web-frontend chapter of OWASP ASVS 5.0 has been done | Token never written to storage (tested); CSP and headers at nginx and the API | A focused frontend review and a CSP report-only trial | no |
| OG-13 | Firebase optional path: project rules, IAM roles, region and retention are outside the repository and unreviewed; no test of behaviour during a Firebase outage; whether each publication is individually audited was not checked | Off unless both settings are present; consent and acknowledgement gate; publish-only, nothing is read back | Review the Firebase project rules and the key's roles; add an outage test | yes: Firebase console |
| OG-14 | Development mode is open: with none of the auth settings and no `PULSEAI_DEPLOYMENT_ENV=production`, every caller is admin and CORS defaults to `*` | Compose fixes `PULSEAI_DEPLOYMENT_ENV: production`; production start refuses unsafe settings; startup log says auth is off | Never expose a development instance; consider failing to start on a non-loopback bind without auth | no |
| OG-15 | Host and OS: no host hardening, patching process, intrusion detection or backup encryption; Docker Engine and the host account are trusted | Container hardening keys (read-only root, dropped capabilities, non-root, isolated networks) tested statically and run once on a Linux Docker engine (`scripts/compose_smoke.sh`) | Host baseline and patching schedule owned by the operator; encrypted backups | yes |
| OG-16 | Secrets handling: secrets sit in an env file and mounted files, not a secret manager; no rotation procedure for the token secret or receipt key; backups unencrypted; no secret scan over git history was run | Secrets absent from compose, images and bundle (tested); key files 0600, or 0640 with a dedicated group in the Docker stack; `.gitignore` covers env files, `secrets.h`, broker certificates | Document and rehearse rotation; run a secret scanner over history; encrypt backups | yes |
| OG-17 | HTTPS entrance: tested with its own certificate authority and three browsers, not with a public certificate or its renewal; no test of the offered ciphers; no rate limiting of its own; the key of the certificate authority lies unencrypted on a volume of the host | `scripts/compose_smoke.py` (step HTTPS entrance), `deploy/caddy/README.md` | Run with a public certificate on the target host; cipher scan | yes |
| OG-18 | Vulnerability-handling process is a draft: no security contact is filled in, response times are proposals, no scheduled dependency audit has been observed running | `SECURITY.md` (draft), `docs/security/dependency-management.md` | Owner fills the contact, accepts or changes the targets, and schedules the audit | yes |

## Frameworks and what was not checked

The documents in this folder use framework names only as headings to organise evidence. They do not state that any
standard is met.

| Framework | How it is used here | What was not done |
|---|---|---|
| IEC 62443-4-1 | Practice names (security management, specification of security requirements, secure design, secure implementation, verification and validation testing, management of security-related issues, security update management, security guidelines) group the rows in [03](03-requirements-to-evidence.md) | Requirement text of the standard was not read in this round; no practice is claimed as met |
| IEC 81001-5-1 | Same topic areas; the standard's activities are the reason for this file | Clause numbers: mapping to be confirmed |
| OWASP ASVS 5.0 | Chapter names only (authentication, session management, authorization, self-contained tokens, cryptography, secure communication, configuration, data protection, security logging and error handling) | Chapter names are from the author's recollection of ASVS 5.0 and were not re-checked against the published text; individual requirement numbers are not cited |
| NIST SP 800-107r1 | The frame MAC tag is 16 bytes (128 bits) per `docs/protocol/frame-v2.md`, so a 64-bit-tag concern does not arise as the protocol is written. The section on truncating HMAC output may still be the right reference for the 128-bit choice | Section number and wording (the task named s5.3.5): mapping to be confirmed |
| FD&C Act s.524B, CERT-In Directions 2022, DPDP Act 2023 | Named in `docs/regulatory/traceability.md` as drivers for GAP-06, GAP-09 and GAP-11 | Not re-read here; applicability to this product depends on its regulatory status, which is the owner's decision |

## Not covered by this file set

Safety risk management (ISO 14971) and software lifecycle (IEC 62304) are in `docs/regulatory/`; this folder covers
cybersecurity only and links to the hazards (HAZ ids) in `docs/regulatory/traceability.md`. A security-risk to
safety-risk linkage review has not been done.
