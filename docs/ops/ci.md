# CI: local run and GitHub workflow

GitHub Actions does not run for this repository (billing). Until it does, the only CI evidence is a scripted local
run: `scripts/ci_local.sh` executes the same commands as `.github/workflows/ci.yml` and writes
`docs/regulatory/evidence/ci-local-<UTC date>.md` (and `.json`). Nothing here was executed on GitHub.

## Rerun

```bash
uv venv --python 3.10 /tmp/ci-venv && /tmp/ci-venv/bin/python -m pip install --require-hashes -r requirements-ci.lock
PYTHON=/tmp/ci-venv/bin/python CI_LOCAL_NOTE="venv from requirements-ci.lock, --require-hashes" scripts/ci_local.sh
```

- Needs bash 4+, Python 3.10, and for the frontend and audit stages node/npm, `uv` and network. No sudo, no Docker.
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
| none | `sbom` | `anchore/sbom-action`; GitHub only, never run locally |

`tests/test_ci_workflow.py` fails when `ci.yml` and `ci_local.sh --list` disagree, when a job lacks `timeout-minutes` or
`permissions`, or when `traceability.json` cites a `ci:<job>` that does not exist. The ids `checks`, `tests`, `sbom` are
cited by the traceability file: do not rename them.

## Reading the evidence file

- Results: PASS, FAIL, WARN (expected, with the reason), SKIPPED (did not run; reason given; never a pass).
  Overall: FAIL, then INCOMPLETE (any SKIPPED), then PASS WITH WARNINGS, then PASS.
- `release manifest --check` fails whenever tracked files changed after `release/manifest.json` was written. The
  integrator regenerates it last, so a run taken before that sets `CI_LOCAL_MANIFEST_REGEN_LAST=1` and the stage shows as
  WARN with an explanation. A release run must show PASS.
- "What was NOT run" lists Docker builds, GitHub Actions, real browsers and hardware. Read it before citing the file.

## Workflow notes

- Actions are pinned to major tags; commit-SHA pinning is still to do (needs GitHub access).
- Validated by parsing it as YAML, by the drift tests and by `actionlint` 1.7.12 (installed from PyPI as `actionlint-py` into a scratch venv; no findings on `ci.yml` or `docker-ci.yml`). It has never run on GitHub.
- The `audit` job fails when an advisory is reported; it runs on the monthly schedule and by manual dispatch only.

## Known baseline problems (measured 2026-12-22 at e5b84ca, see the evidence file)

- `pytest` fails in a venv built from `requirements-ci.lock` (fastapi 0.162.5, starlette 1.7.0, pytest 9.2.0): the same suite
  in a shared venv with older packages (fastapi 0.111.0, starlette 0.37.2) gave 1437 passed, 4 failed (the 4 are
  `tests/test_release_manifest.py`: package-lock hash drift, the manifest is regenerated last). The `tests`
  job installs the lock, so it would fail the same way until the code or the pins are reconciled.
- `audit` fails: `npm audit` reports 22 vulnerabilities in the `frontend_runtime` build and lint tool chain
  (1 low, 10 moderate, 9 high, 2 critical); the Python locks and `frontend` report none.
