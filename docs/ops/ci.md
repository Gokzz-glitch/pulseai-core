# CI: local run, Google Cloud Build and GitHub workflow

GitHub Actions does not run for this repository (billing). `cloudbuild.yaml` runs the same checks on Google Cloud Build
(section below; not connected yet). Until one of them runs, the only CI evidence is a scripted local run: `scripts/ci_local.sh` executes the same commands as `.github/workflows/ci.yml` and writes
`docs/regulatory/evidence/ci-local-<UTC date>.md` (and `.json`). Nothing here was executed on GitHub.

## Rerun

```bash
uv venv --python 3.12 /tmp/ci-venv && /tmp/ci-venv/bin/python -m pip install --require-hashes -r requirements-ci.lock
PYTHON=/tmp/ci-venv/bin/python CI_LOCAL_NOTE="venv from requirements-ci.lock, --require-hashes" scripts/ci_local.sh
```

- Needs bash 4+, Python 3.12, and for the frontend and audit stages node/npm, `uv` and network. No sudo, no Docker.
  Written for Linux and WSL2; it has not been run on WSL2 (unverified).
- `CONTINUE=1` keeps going after a FAIL (default: stop at the first one). `--only compile,claims` runs some stages.
  `--list` prints stage, ci.yml job and command. `--no-evidence` skips the file.
- Output: logs and `results.tsv` in `${TMPDIR:-/tmp}/pulseai-ci-local`; the evidence file in `docs/regulatory/evidence/`.
  Run on a clean commit: the file records the commit sha and how many tracked files were modified.

## Stages and jobs

| Stage | ci.yml job | Command |
|---|---|---|
| compile, claims, traceability, threatmodel, manifest | `checks` | `compileall`, `check_claims.py`, `regulatory/trace.py`, `security/check_threat_model.py`, `release_manifest.py --check` |
| pytest | `tests` | `python -m pytest -q tests` (CI installs `requirements-ci.lock` with `--require-hashes`) |
| frontend | `frontend` | `npm ci`, `npm run lint`, `npm run build`, `npm test` in `frontend/` |
| audit | `audit` | `scripts/deps/audit_all.sh` (monthly schedule in CI; needs network) |
| none | `sbom` | `anchore/sbom-action`; GitHub only, never run locally. `scripts/scan_images.sh` writes an SBOM of each built image |

`tests/test_ci_workflow.py` fails when `ci.yml` and `ci_local.sh --list` disagree, when a job lacks `timeout-minutes` or
`permissions`, or when `traceability.json` cites a `ci:<job>` that does not exist. The ids `checks`, `tests`, `sbom` are
cited by the traceability file: do not rename them.

## Reading the evidence file

- Results: PASS, FAIL, WARN (expected, with the reason), SKIPPED (did not run; reason given; never a pass).
  Overall: FAIL, then INCOMPLETE (any SKIPPED), then PASS WITH WARNINGS, then PASS.
- `release manifest --check` fails whenever tracked files changed after `release/manifest.json` was written. The
  integrator regenerates it last, so a run taken before that sets `CI_LOCAL_MANIFEST_REGEN_LAST=1` and the stage shows as
  WARN with an explanation. A release run must show PASS.
- `scripts/compose_smoke.sh` is the Docker half: it builds the five images, starts the production stack with the broker, the
  HTTPS entrance and monitoring, checks it, uses the dashboard in Chromium, Firefox and WebKit, and waits for a real alert. `scripts/scan_images.sh` then checks those images for known vulnerabilities and for licences we may not ship. Both need a Docker daemon and are not
  stages of `ci_local.sh`; `docker-ci.yml` runs the same scripts by hand on GitHub.
- "What was NOT run" lists Docker builds, GitHub Actions, real browsers and hardware. Read it before citing the file.

## Google Cloud Build

| Step | What it does | Fails when |
|---|---|---|
| `checks` | every stage of `ci_local.sh` in a clean Debian container, on the backend's Python image, with g++, nginx, mosquitto, openssl and shellcheck installed | a stage fails or is skipped, or a test is skipped (one exception: it needs Docker Compose, which the next step runs) |
| `firmware` | `firmware_build.py`: compiles the ESP32 sketch with the tools pinned in `hardware/toolchain.json` and runs its MAC self-test in Espressif's emulator; downloads about 330 MB | a variant does not compile, the compiler warns about the sketch, or the self-test does not pass |
| `stack` | `compose_smoke.sh`: builds the five images, starts the production stack with the broker, the HTTPS entrance and monitoring, checks it, runs the alert rules on made-up measurements, uses the dashboard in three browsers, waits for a real alert, restarts it, then backup, wipe and restore | any check fails |
| `scan` | `scan_images.sh` on the images `stack` just tested: contents (SBOM), known vulnerabilities and licences | a critical or high finding has a fix, or a licence is not on the list ([LICENCES.md](../LICENCES.md)) |

(`node` only hands Node to `checks`.) The build pushes no image, deploys nothing and reads no secret; the stack uses throwaway
secrets. `cloudbuild_smoke.sh` explains how the stack runs from inside a build step.

Set it up once (project owner). The GitHub connection is shared with the other repositories: make it once, with the commands
in edge-sentinel's `docs/ops/CLOUD_BUILD.md`, steps 1 and 2. Then:

```bash
P=<project-id>; R=asia-south1
gcloud builds repositories create pulseai-core --project=$P --region=$R --connection=github \
  --remote-uri=https://github.com/Gokzz-glitch/pulseai-core.git
gcloud builds triggers create github --name=pulseai-checks --project=$P --region=$R \
  --repository=projects/$P/locations/$R/connections/github/repositories/pulseai-core \
  --branch-pattern='.*' --build-config=cloudbuild.yaml --include-logs-with-status \
  --service-account=projects/$P/serviceAccounts/ci-checks@$P.iam.gserviceaccount.com
```

The code of a pushed branch runs with the `ci-checks` identity, so that account must never get more than the log writer role.

Cost: Google's price page on 22 December 2026 lists 2,500 build minutes a month free per billing account on the default
machine, then USD 0.006 a minute, and calls the free amount promotional. `timeout: 2700s` caps one build at 45 minutes.

Status on 25 December 2026: all steps passed on a local Docker daemon with the step images, mounts and order of Google's
`cloud-build-local`, in about ten minutes on 4 CPUs with part of the image layers already built. Compiling Prometheus and Alertmanager
took two and a half of them, and the smoke test waits three minutes for a real alert. It has not run on Google Cloud, where nothing is built
beforehand, and the time on Google's 2-CPU machine is not measured.

## Workflow notes

- Actions are pinned to major tags; commit-SHA pinning is still to do (needs GitHub access).
- Validated by parsing it as YAML, by the drift tests and by `actionlint` 1.7.12 (installed from PyPI as `actionlint-py` into a scratch venv; no findings on `ci.yml`; `docker-ci.yml` was rewritten later the same day and only parsed as YAML). It has never run on GitHub.
- The `audit` job fails when an advisory is reported; it runs on the monthly schedule and by manual dispatch only.

## Baseline problems found on 2026-12-22, both fixed the same day

- The suite failed in a venv built from `requirements-ci.lock` (test-harness incompatibilities with pytest 9, FastAPI 0.162 and
  Starlette 1.7). The tests now pass on the locked versions and on the older pins.
- `audit` failed on 22 npm advisories in the tool chain of the legacy `frontend_runtime/`. That directory was deleted.
