# Pacemaker-like spike pre-filter: measurement, 2026-12-22

Code: `backend/spike_filter.py`, called by `backend/input_guard.py` before the frozen screen. Script:
`scripts/spike_filter_eval.py`. Numbers: `test_results/spike_filter_eval.json`. Research prototype; no clinical evaluation.

## What it does

A strip that holds at least 6 very narrow, equal, regularly spaced spikes (median spacing 0.3 to 2.0 s, at least 70 % of
spacings within 15 % of the median, height variation at most 35 %) is returned as `POOR_RECORDING` with the reason
`pacing_like_spikes`. The frozen screen is not run on it. It is always on; there is no switch. `rhythm.py` and
`rhythm_params.json` are unchanged.

## Results

| Question | Data | Result |
|---|---|---|
| What does it cost? | CinC 2017, all 8,528 strips (300 Hz source, resampled to 500 Hz) | **0 refused**, in both halves and in every label (N, A, O, noisy). The published CinC numbers are therefore unchanged |
| | MIT-BIH, 44 records without pacing, 30 s windows, 2 channels | 0 of 5,280 refused |
| Does it remove the known failure? | Synthetic spikes over an ECG (fuzz family `pacer_regular`, seeds 0 to 2999, 1,478 strips) | `POSSIBLE_AF` falls from **135 to 8**. All 72 strips it lets through are sampled at 125 Hz |
| | Synthetic spikes with no ECG (1,522 strips) | all refused; none reached `POSSIBLE_AF` before either |
| **Does it find real pacing?** | MIT-BIH records 102, 104, 107, 217 (paced beats), 480 windows | **No: 1 of 480 at 360 Hz, 0 of 480 at 500 Hz** |

## What this means

- The filter closes the synthetic reproducer (fuzz seed 20261221 case 1063, now a normal passing test) at no measured cost.
- **It is not a pacemaker detector and must not be described as one.** In real recordings with a narrow analogue band the
  pulses are no longer visible as spikes. An AD8232 board with its usual 40 Hz low-pass is likely to do the same (not measured).
- A paced person whose device was not declared can still get a wrong result. In the three paced records without annotated AF
  (102, 104, 107) the screen says `POSSIBLE_AF` on **15 of 360 windows (4.2 %)**. Record 217 gives 38 of 120, but its rhythm
  annotations include atrial fibrillation, so those cannot be counted as errors here.
- The control for people with a pacemaker therefore stays the declared-device gate ([../eligibility.md](../eligibility.md)):
  `pacemaker`, `icd` and, in production, `unknown` get no result. Operators have to ask.

## How the constants were chosen

They were written from the shape of a pacing pulse, not fitted to recordings. One was changed here: the upper spacing
bound went from 1.5 s to 2.0 s after the synthetic runs showed misses at 30 to 40 spikes per minute (116 of 135 caught before,
127 after). Nothing was tuned on CinC 2017 or MIT-BIH, and the held-out
CinC half was only looked at with the final constants.

## Reproduce

```
python scripts/spike_filter_eval.py --cinc PATH/training2017 --mitdb PATH/mit-bih-arrhythmia-database-1.0.0
python -m pytest -q tests/test_spike_filter.py tests/test_robust_fuzz.py
```

Run time here: 22 s on 4 cores.
