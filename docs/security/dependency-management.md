# Dependency management policy (draft, provisional)

Scope: third-party software that ships in, or builds, PULSEAI: Python packages (`backend/requirements.txt`,
`requirements-ci.txt`), npm packages (`frontend/`), container base images, GitHub Actions and
firmware libraries. What each component is and what it is allowed to affect is in
[../regulatory/soup-register.md](../regulatory/soup-register.md). This file is the process around it. It supports
GAP-11 and does not close it: every deadline below is a **proposal, the owner decides** (marked PROPOSED).

## 1. How versions are fixed

| File | What it is | Rule |
|---|---|---|
| `backend/requirements.txt`, `requirements-ci.txt` | Direct dependencies, human-edited | Every line is an exact `==` pin; packages in both files carry the same version (tested). |
| `backend/requirements.lock`, `requirements-ci.lock` | Complete resolved set with `sha256` hashes, generated | Never edited by hand. The first lines of each file hold the exact `uv pip compile ... --generate-hashes` command. Target: Python 3.12, linux x86_64 (`x86_64-manylinux_2_28`). |
| `scripts/demo/requirements-browser.lock` | Playwright for the browser check, with hashes | The version has to be the one in the image named in `scripts/compose_smoke.sh` (tested). |
| `deploy/caddy/program/go.mod`, `go.sum` | Caddy and its libraries in the HTTPS entrance, with checksums | `scripts/deps/update_caddy.sh` moves them; then `scripts/compose_smoke.sh` and `scripts/scan_images.sh`. |
| `deploy/monitoring/program/prometheus/go.mod`, `alertmanager/go.mod`, their `go.sum`, `web-pages.sha256` | Prometheus and Alertmanager with their libraries and web pages, with checksums | `scripts/deps/update_monitoring.sh` moves them; then `scripts/compose_smoke.sh` and `scripts/scan_images.sh`. |
| `Dockerfile` (five), `cloudbuild.yaml`, `scripts/scan_images.sh`, `scripts/compose_smoke.sh` | Container images | Every image is pinned to its `sha256` digest; `scripts/image_pins.py` checks it and `--update` moves the pins. |
| `frontend/package-lock.json` | npm resolution with integrity hashes | Install with `npm ci --ignore-scripts`, never `npm install`, in CI and in images. |

Install what ships from the lock: `pip install --require-hashes -r backend/requirements.lock`. The backend
Dockerfile does that since 2026-12-23. Not verified: installs on other platforms (arm64, macOS, Windows). Regenerate the lock with that
platform's `--python-platform` before relying on `--require-hashes` there.

## 2. Update procedure (Python)

1. Change the pin in `backend/requirements.txt` (and `requirements-ci.txt` if shared). Dependabot opens this PR; it does
   **not** touch the lock files, so CI fails on a Dependabot PR until step 2 is done. That failure is intended.
2. Re-lock with the command in the lock file header, for both locks.
3. `python scripts/deps/fetch_soup_facts.py` then `python scripts/deps/render_soup_tables.py` (refreshes licences, release
   dates and the generated register tables), and add a note in `scripts/deps/soup_notes.json` for a new direct package.
4. `python -m pytest -q tests` and `python scripts/check_claims.py`.
5. `scripts/deps/audit_all.sh` (needs network); record the result in section 8 of the register.
6. Put the bump in its own commit so a rollback is a plain `git revert`.

**numpy and scipy are frozen** together with `backend/rhythm.py`: the published AF and QRS numbers belong to those exact
versions. Dependabot is told to skip them, and `tests/test_supply_chain_requirements.py` fails if the pins move. A bump
needs `tests/test_rhythm_safety.py`, `tests/test_replay.py` and a re-run of the reference reproduction with the
published numbers compared before and after. If the numbers move, the bump does not ship without an owner decision.
A new Python line (3.12 to 3.13) needs the same.

## 3. Handling an advisory

For each advisory record in register section 8: identifier(s), package and installed version, fixed version, **whether
the vulnerable code path is reachable in PULSEAI (reasoned from the code; write "unsure" when unsure)**, and the
decision: fix, mitigate, remove the package, or accept with a written risk statement and a review date. A package with
no upstream fix is removed if nothing needs it, otherwise accepted for at most 30 days at a time.

## 4. Patch deadlines (PROPOSED, owner decides)

Severity is the advisory's own rating (CVSS v3 base score: critical 9.0+, high 7.0-8.9, medium 4.0-6.9, low below 4.0).
The clock starts when a scheduled audit or Dependabot first reports it. "Reachable" means the vulnerable code runs in the
deployed artefact with the deployment's configuration.

| Severity | Reachable in the deployed artefact | Not reachable, or dev/CI tooling only |
|---|---|---|
| Critical | 7 days (fix, or mitigate within 48 h and fix within 7 days) | 14 days |
| High | 14 days | 30 days |
| Medium | 60 days | next scheduled update, at most 90 days |
| Low | next scheduled update, at most 90 days | next scheduled update |

An advisory in `numpy` or `scipy` keeps its deadline but is gated by the reproduction in section 2: if a patched release
changes the published numbers, escalate to the owner instead of shipping.

Cadence (PROPOSED): Dependabot weekly; `scripts/deps/audit_all.sh` monthly and before every release; the register's
review triggers are in its section 9.

## 5. Rollback and the release manifest

A signed release manifest does not exist yet (GAP-10). Proposed minimum content, one file per release, stored with the
release and kept for every release still deployed:

* git commit SHA and tag
* image digests (`sha256:...`) of backend, frontend and broker
* `sha256sum` of `backend/requirements.lock`, `requirements-ci.lock` and `frontend/package-lock.json`
* date and result of the last `audit_all.sh` run and the test-suite result

Rollback: redeploy the images by **digest** from the previous manifest; do not rebuild, because a rebuild depends on the
package index still serving the same files (a yanked or removed release would break it). If a rebuild is unavoidable,
check out the SHA and install with `--require-hashes`: a changed hash fails the build instead of installing something
else. Triggers: a failing test, a changed reference-reproduction number, a failed health check after deploy, or a new
critical advisory in the update itself.

## 6. `firebase-admin` (optional dependency)

* It publishes summaries to Firebase RTDB only when `FIREBASE_KEY_PATH` and `FIREBASE_DB_URL` are set. It has no path into
  the analysis and the cloud path never raises alerts (REQ-016). Safety class C in the register.
* Cost: it brings about 30 of the 51 locked runtime packages (grpcio, protobuf, google-cloud-*, cryptography, requests,
  urllib3, ...). Most future advisories will land in this chain.
* Triage rule: an advisory in the `firebase-admin` chain is **reachable only in deployments that enable Firebase**. A
  deployment with those variables unset uses the "not reachable" column of section 4. The deployment record must say
  which case applies.
* Proposed (not done): move it to a separate `backend/requirements-firebase.txt` and lock, installed only by a deployment
  that enables Firebase, so the default image stays at about 21 packages. This changes the Dockerfile, which the
  deployment work stream owns.
* Upgrades (pinned 6.5.0, current 7.8.0 per the 2026-12-21 snapshot) need a test against a staging Firebase project with
  credentials. No such test exists, so initialisation and publishing are UNVERIFIED in CI.

## 7. Other ecosystems

* npm: `npm ci --ignore-scripts`; `npm audit --omit=dev` must be clean for what is built into an image. The
  legacy `frontend_runtime/`, whose build chain had 22 open advisories, was deleted on 2026-12-22 (register 8.3).
* Container images: `scripts/scan_images.sh` lists what is in each image we ship and fails when a critical or high finding
  has a fix. Run it weekly and before every release. When it fails: `python scripts/image_pins.py --update` (new base builds
  and new Alpine packages), `scripts/deps/update_caddy.sh` and `update_monitoring.sh` for the Go programs, rebuild, `scripts/compose_smoke.sh`, scan again, one commit. A finding we decide to live with goes
  into `ACCEPTED` in `scripts/scan_report.py` with the reason; the list is empty. The scanner's data can lag: on 2026-12-23 it
  listed nginx fixes only up to 1.30.7 while nginx's own advisories already required 1.30.9, so also read the nginx and
  Mosquitto security pages before a release.
* Actions: Dependabot proposes updates weekly.
* Firmware: compiler, board package and library are pinned by checksum in `hardware/toolchain.json` (register section 6). To
  move them: change that file, run `scripts/firmware_build.py`, and read Espressif's and Mbed TLS's advisories, which no
  scanner here covers. Record the versions of each shipped binary in the release manifest.

## 8. What this does not do

`scripts/scan_images.sh` writes a CycloneDX SBOM per image to `out/sbom/`, but nothing archives or publishes it. No signature
or provenance check on packages beyond pip's hash check, or on images beyond their digest. `.github/dependabot.yml` and the CI behaviour on Dependabot PRs have not been
exercised (no GitHub access in the environment that wrote them). No clause of IEC 62304 or IEC 81001-5-1 was re-read
for this draft.
