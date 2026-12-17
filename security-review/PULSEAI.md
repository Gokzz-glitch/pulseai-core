# PULSEAI private data and gateway review

Candidate: `gokzzchak/assure-c`, baseline `f2430ef`. This review adds only this
report and `security-review/pulse_checks.py`. Application controls are unchanged.
The pre-existing mode-only change to `start_demo.bat` was left untouched.

The checks verify a narrow source boundary for an isolated synthetic rehearsal.
They do not approve deployment or use with people. No credentials, local profiles,
recordings, patient data, datasets or existing logs were opened. No services were
started, packages installed or external publications made.

## Run offline

From the repository root, with Python 3.12 standard library:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 security-review/pulse_checks.py
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s hardware -p 'test_*.py' -v
```

The first command checks SHA-256 fingerprints for 18 explicitly named source
files, normalizing only platform newlines. It fails before executing source
functions if a file is missing, changed, unreadable or reached through a symlink.
It never searches for secrets or reads environment values. Review changes before
updating fingerprints; a new hash alone is not acceptance. Exit 0 means all
checks passed; nonzero means drift or a failed check, with source values withheld
on manifest failure. Run as a script; unittest discovery does not initialize its
source manifest.

Selected exact function ASTs are compiled without decorators or application
imports and exercised with synthetic values and stdlib doubles. Socket connect
and bind are disabled during tests. This avoids backend initialization, serial
devices, Firebase, aiohttp, HTTP listeners and uploads. Gateway forwarding and
framework integration are inspected statically, not exercised end to end.

## Verified boundaries and limits

| Boundary | Exact sources and checks | Limit / remaining control |
|---|---|---|
| Server key isolation | `frontend/src/App.tsx`, `frontend_runtime/src/App.tsx`, both Dockerfiles; no API key references. `frontend/.dockerignore` excludes environment/key files. Compose selects `frontend`. | This is source inspection, not a built-bundle scan or proof that keys are absent from all files/history. Keep API and pseudonymization keys separate, server-side, access controlled and rotated. |
| Local generated secrets | `.gitignore` excludes `/hardware/local/`; `hardware/firmware_profile.py` is fingerprinted. Existing hardware tests verify owner-only outputs and symlink refusals using temporary synthetic profiles. | Ignore rules do not remove already tracked files. Operator must verify private file permissions and tracked-file metadata without displaying values. |
| USB defaults | Example profile is synthetic, 500 Hz, MQTT and Bluetooth disabled. Exact renderer emits matching settings; sketch requires the local header, conditionally compiles transports and prints one protocol payload. | No firmware compilation or physical USB acquisition performed. Explicit analog, Bluetooth and MQTT options remain available; keep them disabled for this rehearsal. |
| Production startup | Exact `_startup_safety_checks` refuses missing API key, identifiable logs, wildcard CORS and HTTP origins; invokes transport validation. | Startup does not require an ID key, distinct keys or strict origin URL parsing. Overlay requires presence of both keys but cannot prove their independence or strength. CORS is not viewer authentication. |
| Upload restrictions | Exact upload guard rejects absent key, incorrect key and disabled uploads before body access. `compose.research.yaml` sets upload off in production. | **Production alone does not disable upload:** opt-in plus a valid key reaches multipart validation. A characterization test records this gap. Preserve overlay off and deny `/api/upload` at a deployed gateway. Other write routes need their own policy. |
| Upload minimization | Exact audit call permits only format, rate, duration, category and a 12-character digest; parser source is fingerprinted. | Digest and summaries are retained and linkable. Hashing does not anonymize an uploaded file. Framework multipart bounds, parser behavior and retention require integration verification. |
| Logging | Exact registration function redacts synthetic name and ID with logging disabled; exact reference function uses keyed HMAC. Production rejects identifiable logging. Overlay disables Firebase; replay gateway disables access logging. | `AuditLogger.append` accepts arbitrary payloads and supplies no automatic redaction, access policy or retention. Legacy Firebase code logs paths, exceptions and BPM reports when enabled. Keep Firebase disabled and review all output sinks. |
| WebSocket credentials | Exact production endpoint rejects a URL-only key and wrong header, accepts a correct header with a synthetic manager. | Backend has no per-viewer authorization or WebSocket Origin check. Authenticated gateway must validate Origin and each viewer before injecting the key. Development query-key fallback still exists. |
| Replay gateway | Exact loopback-origin validator rejects remote hosts, credentials, paths, queries and omitted ports. Exact dispatcher denies missing cookie, wrong Host/Origin, upload/source/audit routes and replay POST without Origin. Source pins server headers, no redirect following, no environment proxies, no access log and loopback bind. | This is a local replay helper, not a deployed identity gateway. It allows replay start with correct Origin and expected query keys, and forwards WebSocket text. A cookie is session possession, not individual identity. HTTP loopback is intentional. |
| Network exposure | `docker-compose.prod.yml` binds API/UI to loopback; research overlay points the browser at one gateway origin. | No authenticated gateway is provisioned. One shared buffer/session per instance; all authorized viewers can receive the same stream and identifiers. Isolate synthetic sessions. |

All three build contexts use named inputs. Run `python3 -I -B scripts/check_build_inputs.py`
before building. Both web clients exclude local environment files and keys.
Production Compose selects `frontend`. The secondary viewer still requires its own
server and gateway review before deployment. The backend includes the checked-in
replay pack. Keep builds private and exclude operator recordings and audit logs.

## Acceptance tests still required before any deployment

Use synthetic fixtures throughout. These are proposed tests, not completed work:

1. Build only the selected frontend in a private environment using a synthetic
   server-key canary. Inspect bundle, image layers and build logs for the canary;
   expect no matches. Confirm key injection occurs only on backend-bound HTTP
   requests and WebSocket upgrades, never static assets, redirects or responses.
2. At the actual HTTPS gateway, unauthenticated/expired viewers must fail on API
   and WebSocket routes. Strip any supplied `X-API-Key` before injecting the server
   value. Reject foreign, null and missing browser Origins on upgrades and writes;
   reject disallowed Host, encoded route variants and unexpected query strings.
   Verify session expiry, logout, secure cookie flags, viewer authorization and
   rate/body/time limits. Confirm internal API ports cannot be reached directly.
3. With production plus research overlay, valid-auth upload must return 403 before
   parsing even a malformed or oversized body. Gateway must also deny upload,
   patient/source/config/ingest/benchmark/audit writes or reads as appropriate to
   its explicit route policy. Confirm which replay operations are permitted.
4. Run the existing synthetic upload/API suite with pinned dependencies. Verify
   byte/rate/duration limits, query-key rejection, no temporary uploaded files,
   no changes to the shared live state, and no raw samples, filenames, fixture
   names or identifiers in logs. Capture gateway, backend and cloud egress logs
   privately; verify Firebase remains disabled and no outbound requests occur.
5. Test separate instances/viewers for session isolation; confirm audit access,
   filesystem permissions, retention/deletion, backups and key rotation policies.
   Verify physical synthetic USB framing and timing with isolated equipment if
   hardware is included. No hardware acceptance is inferred from source tests.

## Local verification

- Release checks: **13/13 passed** with the first command above.
- Existing hardware tests: **14/14 passed** with the second command above.
- Repository suite attempted exactly as
  `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q -p no:cacheprovider tests`:
  **0 tests executed**, unavailable because this interpreter has no `pytest`.
  No dependency installation was attempted. Full API integration remains unverified.
- Paperclip task-control context request failed to connect. Local deliverables
  were completed as requested; comment/status delivery is reported separately.

### Integration review

The later Windows gateway revision runs a selector loop in the gateway thread and joins it on exit. The request allowlist, origin checks and private upstream credential handling are unchanged. The manifest pins that revision after reviewing its diff. See the release results for the integrated tests.
