# Reproduction on Python 3.12, 2026-12-23

**Result: reproduced, with no difference at all.** The backend image moved from Python 3.10 to 3.12 (soup-register.md, R-1).
Before the move, the two published evaluations and the parameter refit were run again from the raw PhysioNet downloads, on the
old Python and on the new one, with the same numpy, scipy and algorithm files.

| Run | Python | Base image | MIT-BIH QRS report (247 values) | CinC 2017 report (86 values) | Refit parameters (42 values) |
|---|---|---|---|---|---|
| before | 3.10.22 | `python:3.10.22-slim-bookworm` | equal to the committed file | equal | reproduced |
| after | 3.12.16 | `python:3.12-slim-bookworm` | equal | equal | reproduced |
| after, the base that ships | 3.12.16 | `python:3.12-slim-trixie@sha256:d348349087e7...` | equal | equal | reproduced |

"Equal" means every value identical, not only within the tool's 1e-6, `generated_utc` aside. The refit was compared within 1e-6. So
MIT-BIH QRS sensitivity 0.9939 and positive predictivity 0.9853, and CinC 2017 held-out AF sensitivity 0.9652 and specificity
0.9773, stand unchanged on Python 3.12.

Command, in a container of each image with the repository mounted read-only:

    bash scripts/reproduce/run_all.sh --with-refit

numpy 1.26.4, scipy 1.13.1, wfdb 6.3.0; `backend/rhythm.py` sha256 `b0dd8097549b...`, `backend/rhythm_params.json` sha256
`10d65f862405...`; Linux x86_64, 4 vCPU.

Limits: one processor type, x86_64 only. The caveats of [reproduction-2026-12-21.md](reproduction-2026-12-21.md) apply unchanged:
this shows the numbers do not depend on the Python version, not that the algorithm works on the AD8232 hardware.
