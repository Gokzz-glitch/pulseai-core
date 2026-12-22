# Lane-2 branch triage: `gokzzchak/*` and `codex/pulseai-offline-reliability-20261221`

Date: 2026-12-22. Reviewer: agent A03 (wave 2). Report only: nothing in this document has been merged,
cherry-picked, pushed or commented on. Compared against `prod/readiness-2026-12-21` (HEAD e5b84ca).

## 1. Method and limits

- Source: `gh api repos/Gokzz-glitch/pulseai-core/compare/main...<branch>` for each branch (file lists and patches)
  and `.../commits/<sha>` for each of the 44 distinct commits (per-commit file lists and patches). Read access only.
- The remote has **16** `gokzzchak/*` branches, not 14 (I cannot tell which two were reviewed earlier), plus the
  `codex/` branch. All 17 are covered below.
- "Identical to HEAD" means the git blob SHA reported by the compare API for the branch tip equals
  `git rev-parse HEAD:<path>`. "Superseded" means HEAD has a working equivalent that I located by grep or test;
  it does not mean byte-identical.
- Security, claims and ADR scans ran over the added lines of every commit patch (`.json`, `.sha256`, lock files were
  skipped, so data files were not scanned; 13 binary removals in `38a1c74` have no patch).
- Tests were run in throwaway worktrees under `/tmp` (section 6). They are the branches' own synthetic tests. Nothing
  here was run on hardware, Docker, a browser, Node or GitHub Actions.

## 2. Ancestry and size

The 16 `gokzzchak/*` branches are **one linear chain**, each branch being its predecessor plus a few commits. Every
branch is based on `main` e5e4532 (old CNN era), not on HEAD. HEAD itself is 250 files / +50051 / -2421 away from `main`.
`codex/` is a separate 12-commit line, also on `main`.

| # | Branch (head) | Commits vs main | New commits in this step | Files, cumulative |
|---|---|---|---|---|
| 1 | private-review-20261214 (38a1c74) | 1 | 38a1c74 snapshot | 109, +19145/-4161 |
| 2 | pulse-usb-cadence-20261214 (2ac3974) | 2 | 2ac3974 | 109, +19241/-4161 |
| 3 | pulse-review-checks-20261214 (08166dc) | 3 | 08166dc | 112 |
| 4 | pulse-production-upload-policy (918168e) | 4 | 918168e | 112 |
| 5 | pulse-snapshot-viewer (a024639) | 16 | 271f068 57ef337 79d8274 8699a3f dacfbf1 72944dd 5dd93a1 fe1187d 75affa2 18092ac 6fc13f8 a024639 | 127 |
| 6 | pulse-viewer-ci (933da14) | 17 | 933da14 | 127 |
| 7 | pulse-serial-gaps (22bae95) | 18 | 22bae95 | 127 |
| 8 | pulse-build-inputs (5f77074) | 20 | 6b1f621 5f77074 | 128 |
| 9 | pulse-audit-checkpoints (531f431) | 22 | 1b0c16b 531f431 | 132 |
| 10 | pulse-usb-sync (85fbf16) | 23 | 85fbf16 | 133 |
| 11 | pulse-upload-contract (5873e90) | 24 | 5873e90 | 133 |
| 12 | pulse-demo-handoff (8cabfec) | 25 | 8cabfec | 133 |
| 13 | pulse-offline-preflight (8235441) | 26 | 8235441 | 135 |
| 14 | pulse-replay-order (7ad249e) | 28 | ea38940 7ad249e | 135 |
| 15 | pulse-capture-integration (489a1e9) | 31 | 9f8e8f4 662d5e3 489a1e9 | 137 |
| 16 | paperclip-six-teams (1f82266) | 32 | 1f82266 | 138, +21312/-4472 |
| 17 | codex/pulseai-offline-reliability-20261221 (b05f337) | 12 | a1ae03e c36b555 d4d6a24 ac33510 8025315 589d018 d458cea 27f4708 68dbf3b d99a0f5 fd89d2e b05f337 | 47, +4364/-161 |

Facts that shape every recommendation:

1. `38a1c74` is a 109-file squash of the same standards stack that HEAD descends from (it contains ADR-0001/0002,
   `backend/rhythm.py`, `rhythm_params.json`, the replay pack, regulatory docs, the claims gate). Against the chain tip
   (`1f82266`): 32 files are blob-identical to HEAD, 47 differ (older than HEAD's wave-1 work), 46 do not exist in HEAD,
   13 are deletions.
2. **The frozen algorithm is untouched.** `backend/rhythm.py` and `backend/rhythm_params.json` at the chain tip are
   blob-identical to HEAD. No gokzzchak commit edits either file. The `codex/` branch does not contain them at all
   (its base is the CNN-era `main`).
3. Merging any whole branch into HEAD would overwrite wave-1 hardening: for example `backend/main.py` (+726/-613 vs
   main), `backend/ingestion.py` (+550/-473), `frontend/src/App.tsx`, `.env.example`, `requirements-ci.txt` and CI files
   all differ from HEAD.
4. `a024639` rewrites `backend/main.py` as +738/-735 lines. 735 removed lines carry CR characters and the added lines do
   not (CRLF to LF); only 3 lines are real changes (a duplicate-upload-field check). Its diff is a conflict bomb.

## 3. Recommendation table

| Branch | What it adds beyond its predecessor | Already in HEAD? | Risk | Recommendation |
|---|---|---|---|---|
| 1 private-review-20261214 | Squash snapshot. Net-new vs HEAD: `backend/upload_parse.py`, `device_config.py`, `hardware/check_usb.py` + `firmware_profile.py` + tests, `security-review/*` harness, `scripts/demo/replay_gateway.py`, `demo-kit/`, `compose.research.yaml`; deletes 13 stale files | 32 files identical, 47 older than HEAD | Overwrites wave-1 work; harness uses `exec(compile(ast...))` on `backend/main.py` (`security-review/pulse_checks.py:67`) | **DROP** as a branch. Individual files come through branches 2, 10, 15. Optional hygiene: HEAD still tracks 10 of the 13 files it deletes (Arduino bootloader `.bin`s, `Arduino/ECG_Test.ino.cpp`, three stale root `test_*.py`); owner may `git rm` them |
| 2 pulse-usb-cadence | Synthetic USB checker rejects burst delivery and mid-capture stalls (`hardware/check_usb.py` +36/-3, `hardware/test_usb.py` +53, README +10) | No checker in HEAD | Low. Synthetic only | **SALVAGE** `hardware/check_usb.py`, `hardware/test_usb.py`, `hardware/test_usb_startup.py` (branch 10), `hardware/firmware_profile.py`, `hardware/test_firmware_profile.py`, `hardware/firmware_profile.example.json`; README hunks need rewording. 36 passed, 1 skipped on HEAD (R5). Effort S |
| 3 pulse-review-checks | `security-review/current_checks.py` etc., ci.yml +2 | HEAD has its own tests | Harness reads function names out of the snapshot's `main.py` (`mqtt_transport_problems`, `PUBLIC_MQTT_BROKERS`); `exec(compile(...))` at `current_checks.py:33`; breaks on HEAD | **DROP** |
| 4 pulse-production-upload-policy | `_uploads_allowed()` in `main.py` (+8/-2), `.env.example`, README | HEAD has no upload endpoint | Edits two shared files | **DROP** (see conditional note in section 4) |
| 5 pulse-snapshot-viewer | Research viewer (`frontend_runtime/*`), `frame.ts` revision check, upload parser fixes and tests, `response_headers.py`, serial baud bounds (`device_config.py`), Dockerfile library cache, `main.py` CRLF rewrite | Headers: yes (`backend/http_limits.py:29-30` sets nosniff and DENY; `no-store` in `observability.py`). Upload: no endpoint. Viewer: HEAD keeps its own `frontend_runtime/` | `main.py` line-ending rewrite | **DROP**. Conditional only if the owner wants file import: `upload_parse.py` + `tests/test_upload_parse.py` (21 passed standalone on HEAD, R3) |
| 6 pulse-viewer-ci | Chromium CI job (`ci.yml` +41) | CI is A15's | Needs `frontend_runtime/tests/viewer.cjs` from 5 | **DROP**; tell A15 the idea exists |
| 7 pulse-serial-gaps | Expire partial USB records across silent intervals (`ingestion.py` +8, `tests/test_usb_loss.py` +40) | Equivalent intent: `backend/frames.py`, `backend/resilience.py:7` ("never join ECG across a gap"), `tests/test_frames_timing.py` | Hunk uses the snapshot's `self.bench.timeout_ms`, absent in HEAD | **DROP** |
| 8 pulse-build-inputs | `scripts/check_build_inputs.py` (+73), tighter `.dockerignore`s, ci.yml +4; `App.tsx` request cancellation | HEAD already has `backend/.dockerignore` and wave-1 Docker work | Touches CI and Docker files owned by others | **DROP** code. Idea for A13/A15: allow-list check of build contexts |
| 9 pulse-audit-checkpoints | `scripts/audit_checkpoint.py`, startup prefix-receipt check in `audit_log.py`, `compose.audit.yaml` | **Yes**: `scripts/audit_verify.py:8-11` (HMAC receipts, prefix check), `tests/test_audit_receipts.py`, `test_audit_startup.py`, `test_audit_cli.py` | `audit_log.py` hunks conflict with HEAD's | **DROP** (superseded) |
| 10 pulse-usb-sync | Startup framing/direction check (`hardware/test_usb_startup.py` +29, `check_usb.py` +22/-5) | No | Low | **SALVAGE** with branch 2 (same bundle) |
| 11 pulse-upload-contract | `tests/test_upload.py` +38 | No upload endpoint | Test needs the snapshot's `main.py` | **DROP** |
| 12 pulse-demo-handoff | README.md +24/-3 (replay lifetime, rehearsal prerequisites) | README is a shared file | Text not checked against HEAD | **DROP** |
| 13 pulse-offline-preflight | `scripts/demo/check_recorder.py`, `run_demo.sh` +25/-10, `test_offline_runner.py` | HEAD has its own `scripts/demo/run_demo.sh` | Still runs unpinned `pip install -q playwright aiohttp` and `playwright install chromium` (`run_demo.sh:39-40` at the branch tip; guard condition not verified) | **DROP** |
| 14 pulse-replay-order | `ea38940` supersession check after replay broadcast (`main.py` +7/-1, `tests/test_replay.py` +45); `79d8274`, `7ad249e`, `57ef337` touch old `App.tsx` and JS tests | **Gap in HEAD**: `replay_start` (`backend/main.py:780-810`) does `await manager.broadcast(...)` and only then `create_task(_play_strip(...))`; another request can run in between. Not reproduced by a test | Uses `state.stream_revision`, which HEAD does not have | **SALVAGE** the idea of `ea38940` only: re-check `state.replay is pending` after the broadcast and return 409, plus one test. Effort S. Needs a `main.py` edit by the owner of that file |
| 15 pulse-capture-integration | `backend/capture_reliability.py` (CaptureAdmission, GapRepair, RepairLease) + `tests/test_capture_reliability.py`; `489a1e9` hardens validation and bounds cumulative leases | No lease/admission concept in HEAD (`frames.py` and `resilience.py` cover parsing and gaps) | Module is not imported by anything in the branch; fail-closed design, no new output category | **SALVAGE** `backend/capture_reliability.py` and `tests/test_capture_reliability.py` from `489a1e9` (not the older `a1ae03e`/`c36b555` copies). 17 passed on HEAD (R1). Effort S to land inert, M to wire into ingestion; needs a traceability fragment |
| 16 paperclip-six-teams | `ops/paperclip/context.cjs` (349 lines) | n/a | Not product code; pinned to a branch commit (`489a1e97...`); runs `git` and `graphify` via `execFileSync` (`context.cjs:54,77`); no secrets seen | **DROP** |
| 17 codex/pulseai-offline-reliability-20261221 | Remote-inference bounds, ventricular screen, rolling/context screens, monitoring episodes, lean runtime, FHIR validation, contrast CSS, capture module (older copy), accuracy tables | FHIR validation: **not** in HEAD (R6). Rest: n/a | See section 5: conflicts with ADR-0001 and intended use; edits `backend/requirements.txt` | **DROP** the branch. **SALVAGE** only: `backend/fhir_generator.py` validation hunks (take the tip file, not `d4d6a24`) and `tests/test_fhir_r4_subset.py`, minus `remote_unverified` (effort S) |

## 4. Capability map

| Capability | Commits | HEAD equivalent (evidence) | ADR-0001 conflict | Port | Effort |
|---|---|---|---|---|---|
| Audit prefix receipts, startup prefix check | 1b0c16b 531f431 | `scripts/audit_verify.py:8-11`; `tests/test_audit_receipts.py::test_receipt_head_hash_is_the_chain_prefix` | none | SKIP (superseded) | n/a |
| Upload privacy limits, duplicate-field rejection, production refusal | 918168e 75affa2 18092ac a024639 fe1187d 5873e90 | No upload endpoint in HEAD (`backend/main.py` has no multipart handling); request size cap in `backend/http_limits.py:89` | none, but adds a new data-ingress path | SKIP unless owner wants imports; then PORT-WITH-CHANGES (`upload_parse.py`, `_uploads_allowed`, 3-line duplicate check) | M |
| Response headers | 6fc13f8 | `backend/http_limits.py:29-30`, `observability.py:1072` | none | SKIP | n/a |
| USB timing, cadence, startup framing | 2ac3974 85fbf16 (+ `check_usb.py` from 38a1c74) | None for the checker; parser timing tests exist (`tests/test_frames_timing.py`) | none | PORT (bundle) | S |
| Partial-record expiry | 22bae95 | `frames.py`, `resilience.py` | none | SKIP | n/a |
| Replay ordering by stream revision | 79d8274 57ef337 ea38940 7ad249e | No `stream_revision`; `epoch` on `ecg_buffer` (`main.py:479-492`) | none | PORT-WITH-CHANGES (`ea38940` idea only) | S |
| Snapshot viewer, viewer CI | 271f068 72944dd 933da14 | `frontend_runtime/` exists in HEAD (older) | none | SKIP | n/a |
| Remote-inference bounds | 8025315, `routing.py` (d99a0f5, b05f337) | HEAD ignores `COLAB_INFERENCE_URL` (warning only) per ADR-0001 | **conflict** | SKIP, do not merge | n/a |
| Lean offline runtime | b05f337 (`requirements-lite.txt`, Dockerfile `ARG REQUIREMENTS`, `OPERATIONS.md`) | `backend/requirements.lock`, supply-chain tests | drags in the monitoring and cloud code; edits `backend/requirements.txt` (not allowed for this round) | SKIP | n/a |
| FHIR identifier, provenance, finite-score validation | d4d6a24 ac33510 (+ regex fix in d99a0f5) | **Not in HEAD**: HEAD `backend/fhir_generator.py` has no `re` or `isfinite` checks | allowed set contains `remote_unverified`, which must go | PORT-WITH-CHANGES | S |
| High-contrast theme | 589d018 | `frontend/src/styles/ui.css:12` has a 3 px focus outline; no contrast rules | none, but 28 lines of `!important` overrides on the legacy CSS | SKIP the CSS; the palette is measured below | n/a |
| Capture admission, gap repair leases | 9f8e8f4 662d5e3 489a1e9 (dupes a1ae03e c36b555) | none | none | PORT-WITH-CHANGES | S (inert) / M (wired) |
| Build-input allow-list check | 6b1f621 | `backend/.dockerignore` | none | SKIP (idea for A13/A15) | n/a |
| Offline demo preflight | 8235441 | `scripts/demo/run_demo.sh` | none | SKIP | n/a |
| Ventricular, rolling, context screens; monitoring episodes | d99a0f5 fd89d2e b05f337 | n/a | **conflict** (new "V_present" output, rolling monitoring) | SKIP, do not merge | n/a |

Palette contrast for 589d018 (computed with the WCAG 2.x relative-luminance formula by `/tmp/A03-triage/scripts/probe.py`,
not committed): text `#142332` on `#fff` 15.95; `--text-3` `#465a6c` on `#fff` 7.14; cyan on cyan-dim 6.12; violet 7.76;
amber 7.08; rose 6.43; emerald 5.92; border-bright `#6c8194` on `#fff` 4.03 (non-text). Whoever restyles the HEAD frontend can
reuse these values; they have not been checked in a browser.

## 5. Risk findings

### ADR-0001 and intended use

- **Remote inference reintroduced** (codex `8025315`, `d99a0f5`, `b05f337`): `backend/main.py:53-55` reads
  `COLAB_INFERENCE_URL`; `main.py:449-450` calls `route(...)`; `backend/routing.py:26` POSTs the ECG window and patient id
  to `{url}/predict` with a `bypass-tunnel-reminder` header (a public tunnel); `main.py:492` reports the bridge. ADR-0001
  lists the remote Colab override as a defect that was removed.
- **CNN path kept and altered**: `d99a0f5` changes the output mapping in `backend/ml_model.py` (binary output now maps to
  class index 2, "abnormal"). HEAD's `backend/main.py` does not import `ml_model` (grep: no match).
- **New output category**: `backend/ventricular_screen.py` ("V_present", 2 s windows) and `HANDOFF.md:33,154`
  ("ventricular ectopy screen") contradict the six-output scope and the no VT/VF rule in ADR-0001.
- **Monitoring semantics**: `backend/monitoring.py` (`LatestWorker`, `CloudRetry`, `Episodes`), `rolling_screen.py`,
  `context_screen.py`; `main.py:599` returns `{"status": "monitoring"}`. Intended use is spot-check, no alarms.
- **Firebase/MQTT code** is carried by the whole chain (`a024639` `backend/main.py:26,131-144`, including a
  `firebase_alert` broadcast). It is off unless both env vars are set (`main.py:131` comment), and HEAD still references
  Firebase too, so the branches do not add it.
- **Frozen algorithm**: no branch edits `backend/rhythm.py` or `rhythm_params.json` (section 2, fact 2).
- **Dependencies**: `b05f337` rewrites `backend/requirements.txt` to `-r requirements-lite.txt`. This round reserves that
  file for A11/A22.

### Secrets, network, code execution

No credentials, keys or tokens found. Scan patterns: `AKIA`, `ghp_`, `sk-`, `PRIVATE KEY`, key/password/secret/token
assignments, `eval(`, `exec(`, `verify=False`, `shell=True`, `os.system`, `curl|sh`, unpinned `pip install`, `:latest`,
`requests`/`urllib`/`urlopen`, and non-local URLs. File:line below are lines in the commit's new file, which can shift in
later commits.

- `security-review/pulse_checks.py:67` (38a1c74) and `security-review/current_checks.py:33` (08166dc):
  `exec(compile(...))` of code extracted from `backend/main.py` and a previous checker. Test harness only, but brittle.
- `scripts/demo/run_demo.sh:58` (38a1c74), `:39-40` (8235441): unpinned `pip install -q playwright aiohttp`,
  `playwright install chromium`. Contradicts the commit message "disable pulls and installs".
- `scripts/demo/replay_demo.py:32-36` uses `urllib` with a local-only redirect handler and an empty `ProxyHandler`; fine.
- `compose.research.yaml:10`, `docker-compose.prod.yml:18`: `PULSEAI_API_KEY: "${PULSEAI_API_KEY:?set a private API key}"`
  is a placeholder that fails closed, not a secret. Fixture strings (`fixture-server-key`, `test-only`, `*.invalid` hosts)
  appear only in tests.
- `tests/test_fhir_r4_subset.py:30` (ac33510) asserts an extension URL `http://pulseai.health/fhir/extension/` (plain http,
  identifier only, no request is made).
- `ops/paperclip/context.cjs:54,77`: `execFileSync('git' | 'graphify', args)` with a scrubbed env; arguments are not shell-parsed.
- `backend/routing.py:26` and `main.py:260-261`: the only third-party network egress in any branch (see above).
- `research/README.md:13-20` links to third-party GitHub mirrors of PhysioNet data (ODC-By) in `d99a0f5`; provenance
  claim not verified here.

### Claims

- HEAD's `scripts/check_claims.py` run over the chain tip tree and the codex tip tree: both print `claims check: clean` (R8).
  This is not a clearance of the codex numbers: that gate only scans its include set, and `HANDOFF.md` and `research/`
  are not obviously in it (I did not read the gate's include list in detail).
- codex `HANDOFF.md:34-35` ("Test sensitivity 54.7%, specificity 93.1%, precision 78.2%, ROC AUC 0.874"),
  `research/RELATED_WORK.md:39-44` (for example 89.9% / 96.3%), `HANDOFF.md:148-152` (92.5% / 38.6%, 394 false positives).
  These come from `scripts/recorded_benchmark.py` on a different pipeline than the frozen `rhythm.py`, they compete with
  the published CinC 2017 / MIT-BIH numbers, and I did not reproduce any of them. Do not carry them into HEAD.
- Chain: `a024639` `backend/main.py:453` says "not CDSCO-licensed, not FDA-cleared, not CE-marked", which is a negated
  statement and acceptable. No other overclaim found in added prose.
- `HANDOFF.md:99` repeats "CNN AUC 0.355", which is ADR-0001's own figure.

## 6. Test evidence

All run with `/home/user/venv/bin/python -m pytest -q -p no:cacheprovider`, `timeout 90`, in throwaway worktrees
`/tmp/A03-wt-head` (HEAD e5b84ca), `/tmp/A03-wt-six` (chain tip 1f82266) and `/tmp/A03-wt-codex` (b05f337), with branch
files overlaid on HEAD where stated. Script: `/tmp/A03-triage/scripts/runtests.sh` (not committed).

| Id | Run | Result |
|---|---|---|
| R1 | `backend/capture_reliability.py` + `tests/test_capture_reliability.py` (chain tip) on HEAD | 17 passed |
| R2 | `backend/response_headers.py` + `tests/test_response_headers.py` on HEAD | 1 passed (6 warnings: `on_event` deprecation) |
| R3 | `backend/upload_parse.py` + `tests/test_upload_parse.py` on HEAD | 21 passed |
| R4 | `scripts/audit_checkpoint.py` + `tests/test_audit_checkpoint.py` on HEAD | 7 passed, 5 failed (the startup tests need the branch's own `audit_log.py`; not overlaid because HEAD's differs) |
| R5 | `hardware/` checker, startup, firmware profile tests on HEAD | 36 passed, 1 skipped |
| R6 | codex `tests/test_fhir_r4_subset.py` on HEAD's `fhir_generator.py` | 2 passed, 3 failed (bad patient ids, non-finite scores, unknown provenance): HEAD does not validate |
| R7a | codex FHIR test in the codex tree | 5 passed |
| R7b | codex capture / signal / monitoring tests in the codex tree | capture 11 passed; signal 3 passed; monitoring 10 passed, 1 skipped; `test_report_schema.py` not run (needs `jsonschema`, not installed) |
| R7c | codex `tests/test_signal_synthetic.py` on HEAD | 2 passed, 1 failed (`test_sqi_gates_short_and_flat`; targets the main-era `signal_processing.py`) |
| R8 | HEAD `scripts/check_claims.py` in the chain-tip and codex trees | `claims check: clean` for both |

Verified detail: commit `d4d6a24` as committed contains `re.fullmatch(r"[A-Za-z0-9\\-.]{1,64}", patient_id)`. On Python 3.10
that pattern raises `re.error: bad character range`, so a cherry-pick of that commit alone breaks every call. The tip file
uses `[A-Za-z0-9.-]` (changed in `d99a0f5`), and that version passes.

**Not run**: all Node/JS tests (`frontend/visual-tests`, `frontend_runtime/tests`, `frontend/tests/uploadForm.test.mjs`);
tests needing the snapshot's own `main.py` (`test_upload.py`, `test_replay.py`, `test_usb_loss.py`, `test_audit_restart.py`,
`test_shared_view.py`, `test_strip_metadata.py`, `test_device_profile.py`, `test_firmware_backend_contract.py`, the snapshot's
`test_context.py`); `tests/quiet_serial.cpp` and the `QuietSerial` firmware (no toolchain); `tests/test_recorded.py` (needs
data downloads); `scripts/demo/test_offline_runner.py`. The chain-tip full suite stopped at a collection error in
`tests/test_api_and_transport.py` ("RuntimeError: Invalid or changing aud..."), I did not pursue it, so the branch's own full
suite result is **not known**.

## 7. Ranked port list (for the integrator)

1. **FHIR validation** (S): hunks from the codex tip `backend/fhir_generator.py` (patient id pattern, non-empty
   classification, finite confidence in [0,1], timezone-aware timestamp) and `tests/test_fhir_r4_subset.py`. Remove
   `remote_unverified` from the allowed sources. The test file states it is a structural subset, not HL7 profile validation.
2. **Replay start supersession guard** (S): after the broadcast in `replay_start`, check `state.replay is pending` and
   raise 409 (idea of `ea38940`, without `stream_revision`), with one test in `tests/test_replay.py`. Confirm the race with a
   test first; I only read the code.
3. **`backend/capture_reliability.py` + `tests/test_capture_reliability.py`** from `489a1e9` (S inert, M wired). Add a
   `docs/regulatory/fragments/` entry when wired.
4. **USB checker bundle** (S): `hardware/check_usb.py`, `test_usb.py`, `test_usb_startup.py`, `firmware_profile.py`,
   `test_firmware_profile.py`, `firmware_profile.example.json` (R5). Keep it labelled synthetic; no hardware evidence.
5. **Idea only** for A13/A15: allow-list check of Docker build contexts (`scripts/check_build_inputs.py`), Chromium job for
   the viewer.
6. **Conditional** (only if the owner wants file import): `upload_parse.py` and tests, `_uploads_allowed`, the 3-line
   duplicate-field guard from `a024639`.
7. **Optional hygiene**: remove the 10 stale tracked files listed under branch 1.

## 8. Do not merge

- The codex branch as a whole; `8025315`, `d99a0f5`, `fd89d2e`, `b05f337` individually (remote inference, CNN mapping,
  ventricular output, monitoring episodes, unmeasured accuracy tables, `requirements.txt` rewrite).
- Any gokzzchak branch tip: each carries `38a1c74` and would overwrite 47 files that HEAD has since hardened.
- `a024639` `backend/main.py` (CRLF rewrite) and `security-review/*` (brittle `exec` harness).
- `1f82266` (`ops/paperclip/context.cjs`): hosted-worker tooling, not product code.
- `8235441` (`run_demo.sh`) until the unpinned installs are removed.

## 9. Unverified

- Whether the replay race in HEAD is reachable (code reading only).
- Which two of the 16 gokzzchak branches were reviewed before.
- `demo-kit/pulseai/*` and `scripts/demo/replay_gateway.py` were seen only as file names and sizes.
- Everything that needs hardware, Docker, a browser, Node or Actions (section 6).
