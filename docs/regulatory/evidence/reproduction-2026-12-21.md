# Reproduction of the published evaluations, 2026-12-21/22

**Result: reproduced.** Starting from the raw PhysioNet downloads on a clean extraction, the two published
evaluations were re-run with the committed code and the committed parameters. Every one of the 247 leaf
values in `test_results/qrs_eval_mitdb.json` and the 86 in `test_results/rhythm_eval_cinc2017.json`
matched to within 1e-6 (only the `generated_utc` timestamps differ), so MIT-BIH QRS Se 0.9939 / +P 0.9853 and
CinC 2017 held-out AF sensitivity 0.965 / specificity 0.977 are regenerated exactly. A refit on the development
half also regenerated the 42 values in `backend/rhythm_params.json` exactly. There is no diff to explain.
This shows the numbers are not an artefact of stale files or data that is not public; it does not show the
algorithm works on the AD8232 hardware, and the CinC held-out half is not an untouched test set (see Caveats).

## Result per metric

| Metric | Committed | Regenerated | Reproduced |
|---|---|---|---|
| MIT-BIH QRS sensitivity, 44 non-paced records (tp 100122, fn 611) | 0.9939 | 0.9939 | yes |
| MIT-BIH QRS positive predictivity (fp 1494) | 0.9853 | 0.9853 | yes |
| MIT-BIH QRS Se / +P, DS2 half (tp 49660, fn 52, fp 151) | 0.999 / 0.997 | 0.999 / 0.997 | yes |
| MIT-BIH per-record table (44 rows) | committed | identical | yes |
| CinC 2017 held-out AF sensitivity when classified (222/230) | 0.9652 [0.9329, 0.9823] | 0.9652 [0.9329, 0.9823] | yes |
| CinC 2017 held-out specificity vs normal when classified (1767/1808) | 0.9773 [0.9694, 0.9832] | 0.9773 [0.9694, 0.9832] | yes |
| CinC 2017 full confusion table, all other rates in the report | committed | identical | yes |
| `backend/rhythm_params.json` refit on development half (42 leaf values) | committed | identical | yes |

Comparison tool: `scripts/reproduce/compare_reports.py` (pure Python, tolerance 1e-6, ignores only
`generated_utc`; unit tests in `tests/test_reproduce_compare.py`).

## Exact commands

One command for the owner (about 2 minutes on 1 core plus about 176 MB of downloads):

```bash
scripts/reproduce/run_all.sh --with-refit
```

What I ran, in a venv with Python 3.10 (`requirements-ci.txt` plus `wfdb`):

```bash
PYTHON=/tmp/A21-venv/bin/python PULSE_DATA=/tmp/pulse-data PULSE_OUT=/tmp/pulseai-repro-final \
  bash scripts/reproduce/run_all.sh --with-refit      # exit code 0, "RESULT: REPRODUCED"
```

Inside it, on a `git archive HEAD` snapshot so the checkout's `test_results/` is never overwritten, under `nice -n 10`:

```bash
python -I scripts/qrs_eval_mitdb.py --db <extracted mit-bih-arrhythmia-database-1.0.0>
python -I scripts/rhythm_fit_eval.py --data <extracted training2017>      # held-out half, no --fit
python -I scripts/reproduce/refit_check.py --work <snapshot> --data <extracted training2017>   # development half only
python -I scripts/reproduce/compare_reports.py <committed.json> <regenerated.json>
```

These are the commands the README documents. The README's `fetch_mitdb.py` step is replaced by
`scripts/reproduce/prepare.py`, which downloads, checks sizes and hashes, and extracts safely; the evaluation
scripts themselves are untouched.

## Versions and machine

| Item | Value |
|---|---|
| Code commit evaluated | `e60b1d0a98e4d3fa900f13ccfadd80a56d0ac492` (branch `prod/A21-reproducibility`; no uncommitted changes in `backend/` or `scripts/`) |
| `backend/rhythm_params.json` SHA-256 | `10d65f8624059140ee275397f3cb7616779549a9b2b818c308caebd4efdc634b` |
| `backend/rhythm.py` SHA-256 | `b0dd8097549b7fb1075de6a86351b31545fa70b436a26a1b66529601721829f5` |
| `scripts/qrs_eval_mitdb.py` SHA-256 | `64fb3b01c42166226822e3bd9b8ad17e8ffa3d094cf9b5a1688ab606d89f00ef` |
| `scripts/rhythm_fit_eval.py` SHA-256 | `faceedaa0c48d4ce68aaaa750607a5f01a51d68b0639e5c592c130b30c43cc48` |
| Python / numpy / scipy / wfdb | 3.10.20 / 1.26.4 / 1.13.1 / 4.3.1 |
| Machine | Linux 6.18 x86_64, Intel Xeon 2.10 GHz, 4 vCPU shared, 15.7 GB RAM, no GPU |
| Wall time (final run, shared machine) | MIT-BIH QRS 7.7 s; CinC held-out half (4,229 records) 49.8 s; refit check about 55 s |

`wfdb` is not in `requirements-ci.txt`; version 4.3.1 was installed on top of it. numpy and scipy are the
versions pinned there.

## Data and hashes

Both datasets are PhysioNet, Open Data Commons Attribution License v1.0 (checked on the project pages), version 1.0.0.

| Archive | URL | Bytes | SHA-256 |
|---|---|---|---|
| `mit-bih-arrhythmia-database-1.0.0.zip` | https://physionet.org/static/published-projects/mitdb/mit-bih-arrhythmia-database-1.0.0.zip | 77,030,320 | `47b26926927c11bd9174154d367c811afc1b186f650f8a205931ca8c520f0a87` |
| `training2017.zip` | https://physionet.org/files/challenge-2017/1.0.0/training2017.zip | 99,226,822 | `25fdbab36bb6724b66a4d2c26ff89f6b9d6ff87e6aed714d24cf5bf071cd1255` |

Beyond the archive hashes: all 704 MIT-BIH member files match PhysioNet's own `SHA256SUMS.txt` (704/704), and
the 17,059 extracted CinC 2017 files have content-manifest SHA-256
`1fe86c9213cb53e09d133f239f03e899a95884db87af577825096cb1cb98120a`. The expected values are stored in
`scripts/reproduce/expected_archives.json`; `prepare.py` fails the run if any of them differs. The archive
hashes are the ones I measured on this machine; PhysioNet's `SHA256SUMS.txt` for the 2017 challenge
returned 404, so there is no published hash for `training2017.zip` to compare against.

## Diffs

None beyond tolerance. The only differing keys are the `generated_utc` timestamps (committed
2026-12-06; regenerated 2026-12-22), which the comparison ignores by design and prints in the logs.

## Process notes (so the numbers can be trusted)

- A first launch of `run_all.sh` overlapped with a second launch writing into the same output folder. The
  log I saw ended in REPRODUCED, but because of the overlap I discarded both and repeated the run once, alone, into a
  fresh folder (`/tmp/pulseai-repro-final`). All numbers above are from that single clean run.
- Timing check before the full run: a 400-record sample of the CinC set (about 200 held-out records) took
  6.7 s, so the full held-out half was expected to take about 1-2 minutes; it took 49.8 s. No chunking was needed.
- I did not seed or vary anything: one run on one machine with the pinned numpy/scipy. Agreement across
  other numpy/scipy versions, CPUs or operating systems is untested (UNVERIFIED).

## Caveats

- **CinC 2017 is AliveCor hand-held single-lead data, not AD8232.** Labels come from dataset annotators, not a
  12-lead read. Nothing here measures the AD8232 chain, the ESP32 firmware, or any person with the device.
- **The held-out half is not untouched.** The README states it was scored three times during development and
  every run is recorded in the report. This reproduction scores it again with the same frozen code and
  parameters; it adds no new tuning, but it is a re-computation, not an independent test.
- **Public, in-distribution data.** CinC 2017 and MIT-BIH are public, so this proves repeatability of the
  published numbers, not generalisation to a new population or device. Clinical performance is unmeasured.
- **MIT-BIH QRS is EC57-style, not a conformance claim** (paced records 102/104/107/217 and
  ventricular-flutter episodes are excluded, per the report's `method` field).
- The refit check regenerates the committed parameters from the development half only and never scores the
  held-out half; it confirms the committed `rhythm_params.json` is what the committed fitting code produces
  from the public data.
- Nothing in this file was checked against paywalled standards text, a clinician, or a regulator.
