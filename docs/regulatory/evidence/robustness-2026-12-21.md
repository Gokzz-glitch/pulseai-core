# Robustness evidence for the frozen AF screen (agent A07, 2026-12-21)

Scope: this shows that no input tried can make the analysis crash, hang, return a category outside the
six, or label a rate the screen must not label. It does NOT measure accuracy; the published CinC 2017 /
MIT-BIH numbers belong to `backend/rhythm.py` and `backend/rhythm_params.json`, which are unchanged
(`git diff prod/readiness-2026-12-21..HEAD -- backend/rhythm.py backend/rhythm_params.json` is empty).
Everything below is synthetic or hand-built input. No real patient data, no hardware, no network.

## 1. Call path
`POST /api/predict` (fs 100-2000 Hz, numeric samples; 400 otherwise) and the live buffer both reach
`backend/main.py::_analyse` -> `backend/input_guard.py::safe_analyze_strip` -> frozen
`backend/rhythm.py::analyze_strip` -> result dict (`category` in `rhythm.CATEGORIES`, six values).
Before this work `_analyse` called `rhythm.analyze_strip` directly.

## 2. What was run (commands, seeds, counts)
Environment: Python 3.10.20, numpy 1.26.4, scipy 1.13.1, 4 vCPU box shared with ~20 other agents
(load average 8-10 during the runs, so timings are pessimistic). Not the target device.

| command | seed | synthetic strips | hostile inputs | violations |
|---|---:|---:|---:|---:|
| `python scripts/fuzz_rhythm.py` | 20261221 | 1200 | 78 | 0 |
| `python scripts/fuzz_rhythm.py --seed 7 --n 600` | 7 | 600 | 78 | 0 |

Single case reproducer: `python scripts/fuzz_rhythm.py --seed S --only I`. Seeds are printed on the first line
of every run and in every pytest failure message. hypothesis was not used (not in the shared venv); the corpus
is seeded numpy, so it is fully reproducible.

Invariants checked on every case: the guarded call never raises; `category` in the six; no forbidden diagnosis
words (ventric*, VT, VF, flutter, heart block, STEMI, infarct, myocard*, asystol*, brady*, tachy*); POSSIBLE_AF only at 50-120 bpm
and REGULAR_NO_AF only at 50-100 bpm; result is strict-JSON serialisable (no NaN/inf); two calls give byte-identical
results; the input array is not mutated (passed read-only); for every input the guard lets through, the result is
byte-identical to the raw `rhythm.analyze_strip` result; per-call time under 5 s. Metamorphic checks (12 strips):
scaling and offsetting a strip gives the same category; inverting polarity changes the category in 0 cases.

Families (generated from `scripts/fuzz_rhythm.py`; counts are for seed 20261221, n=1200):

| family | what it feeds the screen | n (seed 20261221) | categories returned | violations |
|---|---|---:|---|---:|
| clean_regular |  | 50 | INCONCLUSIVE_HR_HIGH 10, INCONCLUSIVE_HR_LOW 13, REGULAR_NO_AF 27 | 0 |
| af_like |  | 50 | POSSIBLE_AF 50 | 0 |
| rate_sweep | Regular rhythm warped to 20-300 bpm: exercises every rate gate. | 50 | INCONCLUSIVE_HR_HIGH 30, INCONCLUSIVE_HR_LOW 9, REGULAR_NO_AF 11 | 0 |
| noisy |  | 50 | INCONCLUSIVE 1, INCONCLUSIVE_HR_HIGH 1, INCONCLUSIVE_HR_LOW 3, POOR_RECORDING 39, POSSIBLE_AF 3, REGULAR_NO_AF 3 | 0 |
| flat |  | 50 | POOR_RECORDING 50 | 0 |
| white_noise |  | 50 | POOR_RECORDING 50 | 0 |
| sinusoid |  | 50 | POOR_RECORDING 50 | 0 |
| pacer_regular | Pacemaker-like 2 ms spikes at a fixed period, alone or on top of an ECG. | 50 | INCONCLUSIVE 2, INCONCLUSIVE_HR_HIGH 12, INCONCLUSIVE_HR_LOW 15, POSSIBLE_AF 2, REGULAR_NO_AF 19 | 0 |
| pulses_irregular | Non-cardiac irregular pulse source. NOT asserted to avoid POSSIBLE_AF: the screen is RR-based (documented limit). | 50 | INCONCLUSIVE 29, INCONCLUSIVE_HR_HIGH 11, INCONCLUSIVE_HR_LOW 1, POSSIBLE_AF 9 | 0 |
| wander_dominant |  | 50 | INCONCLUSIVE 1, INCONCLUSIVE_HR_HIGH 1, POOR_RECORDING 46, REGULAR_NO_AF 2 | 0 |
| mains_dominant | 50 or 60 Hz at ~10x QRS amplitude, notch set to either (right and wrong) value. | 50 | INCONCLUSIVE_HR_HIGH 10, INCONCLUSIVE_HR_LOW 9, REGULAR_NO_AF 31 | 0 |
| clipped |  | 50 | INCONCLUSIVE_HR_LOW 7, POOR_RECORDING 35, POSSIBLE_AF 4, REGULAR_NO_AF 4 | 0 |
| alternating_max |  | 50 | POOR_RECORDING 50 | 0 |
| huge_amplitude |  | 50 | POOR_RECORDING 50 | 0 |
| int_adc |  | 50 | INCONCLUSIVE_HR_HIGH 11, INCONCLUSIVE_HR_LOW 12, POSSIBLE_AF 12, REGULAR_NO_AF 15 | 0 |
| spiky |  | 50 | POOR_RECORDING 50 | 0 |
| nonfinite |  | 50 | POOR_RECORDING 50 | 0 |
| random_walk |  | 50 | POOR_RECORDING 50 | 0 |
| vf_like |  | 50 | POOR_RECORDING 50 | 0 |
| length |  | 50 | INCONCLUSIVE_HR_HIGH 4, INCONCLUSIVE_HR_LOW 4, POOR_RECORDING 27, POSSIBLE_AF 6, REGULAR_NO_AF 9 | 0 |
| gap_or_splice | Zero-filled dropout or two different recordings joined: what a silent gap would look like. | 50 | INCONCLUSIVE 9, INCONCLUSIVE_HR_HIGH 6, INCONCLUSIVE_HR_LOW 9, POSSIBLE_AF 10, REGULAR_NO_AF 16 | 0 |
| mains_setting |  | 50 | INCONCLUSIVE_HR_HIGH 9, INCONCLUSIVE_HR_LOW 5, POSSIBLE_AF 15, REGULAR_NO_AF 21 | 0 |
| inverted_scaled |  | 50 | INCONCLUSIVE_HR_HIGH 7, INCONCLUSIVE_HR_LOW 6, POOR_RECORDING 8, POSSIBLE_AF 12, REGULAR_NO_AF 17 | 0 |
| leads_off_flag |  | 50 | POOR_RECORDING 50 | 0 |

The 78 hostile inputs are fixed (not random; `hostile_cases()` in the harness): non-sequence types (None, int, float, str,
bytes, dict, set, object, generator, dict_values); shapes (2-D, column vector, 0-d, ragged, empty list/array); element types
(strings, None, complex, objects, bool, Python ints beyond float range, masked arrays with masked samples); `fs` of 0,
negative, NaN, +-inf, 1e9, 1e-9, 1, 5, 99.99, 2000.01, str, None, bool, list, complex, big int; `mains_hz` of -50, NaN, inf,
1e-9, 44.9, 65.1, 1e9, str, bool, list; a strip over the length cap; amplitude just above and below 1e12. It also holds
in-domain controls that must be analysed, not rejected (tuple, list, range, float32, uint8, strided and reversed views,
fs 100 / 2000 / numpy scalars, mains None / 0 / 45 / 50 / 65). Strip lengths 0, 1, 9.9 s, 10 s, 30 s and 10 min come from the
`length` family above.

## 3. Results
- Seed 20261221: 0 violations; categories {"INCONCLUSIVE": 42, "INCONCLUSIVE_HR_HIGH": 112, "INCONCLUSIVE_HR_LOW": 94, "POOR_RECORDING": 716, "POSSIBLE_AF": 123, "REGULAR_NO_AF": 191}; per-call time p50/p95/max
  8.4/24.0/81.1 ms.
- Seed 7 (n=600): 0 violations; categories {"INCONCLUSIVE": 21, "INCONCLUSIVE_HR_HIGH": 59, "INCONCLUSIVE_HR_LOW": 40, "POOR_RECORDING": 382, "POSSIBLE_AF": 66, "REGULAR_NO_AF": 110}; per-call time p50/p95/max
  10.7/30.3/70.4 ms.
- The guard intervened on 155 / 104 inputs; the raw screen raised on
  34 of the hostile inputs in each run (see finding 1). The guard's last-resort branch
  (`analysis_error`) was never taken: a crash inside `rhythm.py` for an input the guard passes would be flagged.
- `RuntimeWarning`s (numpy overflow, complex-to-real cast) are printed during the run. I did not separate which came
  from the raw comparison call on rejected inputs and which from the guarded call; unverified.

## 4. Findings
1. **Crash on hostile arguments (found, fixed outside the decision logic).** Raw `rhythm.analyze_strip` raises on
   fs = 0 / negative / NaN / inf / below ~11 Hz (ZeroDivisionError, ValueError, OverflowError), on non-numeric
   samples (TypeError/ValueError), on Python ints beyond float range (OverflowError), and on a negative or
   tiny `mains_hz` (ValueError, LinAlgError: Singular matrix). `/api/predict` already rejected most of these with 400,
   but `_analyse` is also reached from the live buffer and other paths. Fix: new `backend/input_guard.py`
   (rejects out-of-domain input with POOR_RECORDING + a reason string; passes everything else through unchanged;
   last-resort catch), `_analyse` now calls it, and `/api/predict` also catches OverflowError for huge JSON ints
   (400 instead of 500). Tests: `tests/test_robust_guard.py` (10 tests incl. raw-still-raises, byte-identical
   pass-through, boundaries, endpoint bodies).
2. **Pacemaker-like spikes over a sinus ECG can reach POSSIBLE_AF (found; not fixed in this run because the algorithm is frozen).** A 2 ms
   fixed-period spike train added on top of a sinus strip at a different period makes the beat sequence irregular.
   Non-AF-source `pacer_regular` cases that returned POSSIBLE_AF: 2 of 24 (seed 20261221, cases 847 and 1063) and
   2 of 13 (seed 7, cases 79 and 199). Reproducer: `python scripts/fuzz_rhythm.py --seed 20261221 --only 1063`; pinned as a
   `strict` xfail in `tests/test_robust_fuzz.py`. Related open gap: GAP-14 (pacemakers not evaluated, excluded in
   intended use). **Update 2026-12-22: fixed in front of the frozen code** on the owner's decision; the
   pinned case is now a normal passing test. See [spike-filter-2026-12-22.md](spike-filter-2026-12-22.md). Spike trains alone (no ECG) did not reach POSSIBLE_AF in these runs.
   `pulses_irregular` (non-cardiac irregular pulses) also reaches POSSIBLE_AF by design of an RR-based screen
   (9 cases in seed 20261221).
3. **Harness false alarm (not a product defect).** The first full run flagged 2 cases over the 5 s bound
   (6.08 s and 10.21 s) while the box was at load average ~8. Re-run alone, the same cases took 22.9 ms and 20.7 ms.
   The harness now re-times a slow first call once and counts such outliers; the final runs had 0.

## 5. Time and memory budget (this 4-vCPU shared box, not the Aspire)
`python scripts/fuzz_rhythm.py --bench` (9 repeats per row, guarded entry point; peak = tracemalloc peak of the
analysis call, i.e. Python/numpy allocations, not process RSS):

| strip | signal | category | p50 ms | p95 ms | max ms | peak alloc MB | input MB |
|---|---|---|---:|---:|---:|---:|---:|
| 30 s @ 250 Hz | regular_72 | REGULAR_NO_AF | 9.6 | 11.8 | 12.3 | 0.6 | 0.06 |
| 30 s @ 250 Hz | af_95 | POSSIBLE_AF | 10.4 | 11.8 | 12.6 | 0.6 | 0.06 |
| 30 s @ 250 Hz | noisy_5dB | POOR_RECORDING | 10.2 | 15.2 | 15.7 | 0.6 | 0.06 |
| 30 s @ 250 Hz | dense_pulse_270bpm | INCONCLUSIVE_HR_HIGH | 19.0 | 26.8 | 27.0 | 0.6 | 0.06 |
| 30 s @ 500 Hz | regular_72 | REGULAR_NO_AF | 20.5 | 25.0 | 25.2 | 1.0 | 0.12 |
| 30 s @ 500 Hz | af_95 | POSSIBLE_AF | 18.3 | 22.3 | 22.6 | 1.0 | 0.12 |
| 30 s @ 500 Hz | noisy_5dB | REGULAR_NO_AF | 12.0 | 15.7 | 17.5 | 1.0 | 0.12 |
| 30 s @ 500 Hz | dense_pulse_270bpm | INCONCLUSIVE_HR_HIGH | 40.0 | 51.8 | 54.3 | 1.0 | 0.12 |
| 30 s @ 1000 Hz | regular_72 | REGULAR_NO_AF | 35.6 | 59.2 | 66.5 | 1.9 | 0.24 |
| 30 s @ 1000 Hz | af_95 | POSSIBLE_AF | 32.6 | 40.9 | 41.8 | 1.9 | 0.24 |
| 30 s @ 1000 Hz | noisy_5dB | REGULAR_NO_AF | 31.1 | 66.7 | 67.3 | 1.9 | 0.24 |
| 30 s @ 1000 Hz | dense_pulse_270bpm | INCONCLUSIVE_HR_HIGH | 53.4 | 201.7 | 206.4 | 1.9 | 0.24 |
| 120 s @ 500 Hz | regular_72 | REGULAR_NO_AF | 77.9 | 134.1 | 145.1 | 3.9 | 0.48 |
| 120 s @ 500 Hz | af_95 | POSSIBLE_AF | 100.0 | 107.5 | 108.0 | 3.9 | 0.48 |
| 120 s @ 500 Hz | noisy_5dB | REGULAR_NO_AF | 92.3 | 100.9 | 101.9 | 3.9 | 0.48 |
| 120 s @ 500 Hz | dense_pulse_270bpm | INCONCLUSIVE_HR_HIGH | 76.5 | 254.3 | 291.8 | 3.9 | 0.48 |
| 120 s @ 2000 Hz | regular_72 | REGULAR_NO_AF | 255.5 | 349.0 | 367.2 | 15.4 | 1.92 |
| 120 s @ 2000 Hz | af_95 | POSSIBLE_AF | 65.3 | 77.8 | 77.8 | 15.4 | 1.92 |
| 120 s @ 2000 Hz | noisy_5dB | REGULAR_NO_AF | 131.3 | 191.9 | 207.0 | 15.4 | 1.92 |
| 120 s @ 2000 Hz | dense_pulse_270bpm | INCONCLUSIVE_HR_HIGH | 225.7 | 328.7 | 349.9 | 15.4 | 1.92 |
| 600 s @ 250 Hz | regular_72 | REGULAR_NO_AF | 90.5 | 97.1 | 97.8 | 9.7 | 1.2 |
| 600 s @ 250 Hz | af_95 | POSSIBLE_AF | 117.3 | 165.3 | 170.7 | 9.7 | 1.2 |
| 600 s @ 250 Hz | noisy_5dB | INCONCLUSIVE | 182.9 | 233.3 | 238.9 | 9.7 | 1.2 |
| 600 s @ 250 Hz | dense_pulse_270bpm | INCONCLUSIVE_HR_HIGH | 315.0 | 330.6 | 332.3 | 9.8 | 1.2 |
| 600 s @ 500 Hz | regular_72 | REGULAR_NO_AF | 150.7 | 246.9 | 257.6 | 19.3 | 2.4 |
| 600 s @ 500 Hz | af_95 | POSSIBLE_AF | 166.9 | 193.8 | 196.7 | 19.3 | 2.4 |
| 600 s @ 500 Hz | noisy_5dB | REGULAR_NO_AF | 141.0 | 141.2 | 141.2 | 19.3 | 2.4 |
| 600 s @ 500 Hz | dense_pulse_270bpm | INCONCLUSIVE_HR_HIGH | 353.8 | 585.2 | 610.9 | 19.4 | 2.4 |
| 600 s @ 1000 Hz | regular_72 | REGULAR_NO_AF | 306.8 | 356.1 | 361.6 | 38.5 | 4.8 |
| 600 s @ 1000 Hz | af_95 | POSSIBLE_AF | 328.6 | 383.6 | 389.8 | 38.5 | 4.8 |
| 600 s @ 1000 Hz | noisy_5dB | REGULAR_NO_AF | 253.1 | 298.2 | 303.2 | 38.5 | 4.8 |
| 600 s @ 1000 Hz | dense_pulse_270bpm | INCONCLUSIVE_HR_HIGH | 564.0 | 604.0 | 608.4 | 38.6 | 4.8 |

Reading: 30 s strips take about 10-55 ms (p50) at 250-1000 Hz; a 10 min strip takes 0.09-0.6 s and under 40 MB peak at
1 kHz. `/api/predict` caps input at 120 s and the guard at 600 s / 2000 Hz / |amplitude| 1e12, so work is bounded for
direct callers too. Worst measured: 0.61 s (600 s @ 1000 Hz). Not measured: process RSS, behaviour under concurrent
requests, the ESP32 side.

## 6. Tests added
- `tests/test_robust_guard.py` (A07, earlier commit): 11 test functions, several parametrised.
- `tests/test_robust_fuzz.py`: seeded corpus slices (seed 20261221 n=130, seed 7 n=60), family coverage, rate-gate sweep,
  determinism, 30 s / 10 min runtime bounds, and the strict-xfail pacer limit. Runs in ~10 s.
- Full suite (measured under load average ~10): `187 passed, 1 xfailed in 23.63s`.

## 7. NOT tried (limits of this evidence)
Real noise (e.g. MIT-BIH Noise Stress Test), real or recorded pacemaker/ICD signals, real AD8232 data, children;
adversarial search that optimises an input to flip a category (only random and hand-built families); fuzzing the
HTTP/JSON layer beyond the six request bodies in `test_robust_guard.py`; threaded or multi-process use;
process RSS and long soak runs; coverage measurement; hypothesis-based shrinking; accuracy of any kind (the
`af_like` family returning 50/50 POSSIBLE_AF only shows the generator's strips are detectable, not sensitivity).
Timings are for this machine only.
