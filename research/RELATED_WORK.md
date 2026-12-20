# PulseAI comparison and implementation decisions

## Which ideas transfer?

| Work | Practical lesson | PulseAI decision |
|---|---|---|
| [Pan and Tompkins, 1985](https://pubmed.ncbi.nlm.nih.gov/3997178/) | Use slope and duration to find candidate QRS complexes | Implemented a simplified derivative-energy detector. It does not reproduce the full algorithm. |
| [de Chazal et al., 2004](https://pubmed.ncbi.nlm.nih.gov/15248536/) and [Mondéjar ECG features](https://github.com/mondejar/ecg-classification/blob/master/python/features_ECG.py) | Beat shape and interbeat timing give complementary information | Implemented relative RR, shape similarity and slope changes against recent beats. No reference peak locations used as inputs. |
| [PVC detection with temporal features](https://pmc.ncbi.nlm.nih.gov/articles/PMC4678438/) | Evaluate timing alongside morphology | Compute previous and following intervals. Full-record filtering and future context restrict this experiment to retrospective review. |
| [PhysioNet/CinC 2017](https://physionet.org/content/challenge-2017/1.0.0/) | Separate noisy traces from rhythm classes | Added a quality-first review analysis. Use this dataset separately for AF with its recording-level labels. |
| [Ambiq heartKIT](https://github.com/AmbiqAI/heartkit) | Measure the deployed model on its target platform | Exported a JSON tree scorer with sklearn parity checks. ESP32 RAM, timing and power measurements are still needed. |
| [ESP32-ECG](https://github.com/bromoket/ESP32-ECG) | Combine AD8232 capture and local processing | Added corruption detection and tested disconnect behavior. Bench capture remains separate from MQTT. |

These are design references. Endpoints, splits and devices differ. No published
accuracy is presented as directly comparable with PulseAI.

## Reproduce on CPU

Follow the [base experiment](README.md) first. Stage the 21 additional files
in replication.sha256 from the same MIT-BIH v1.0.0 mirror, retaining original
header bytes. Use the same environment.

```sh
OPENBLAS_NUM_THREADS=1 python scripts/context_benchmark.py "$PULSEAI_RECORDS" research
python -m unittest discover -s tests
```

The model uses 70 shallow boosted trees and 31 features. It takes minima and
maxima over candidate beats in two-second blocks plus the count. It sees the
continuous record, including surrounding and excluded beats. The baseline
only sees an isolated block. This comparison measures the entire pipeline
change, not the causal effect of one feature. Both use the same N/V window
definition, split, and F1 threshold selection on four validation recordings.
The new threshold was 0.58291. The context model uses all eligible training
and validation windows. The baseline SQI rejected none of those. Both test
models use identical retained windows. Full-precision metrics, false positive
windows per scored hour, and individual records are in [context_results.json](context_results.json).

| Set | Pipeline | TP | FN | FP | TN | Sensitivity | Precision | F1 |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| Original six | Baseline | 894 | 740 | 249 | 3337 | 54.7% | 78.2% | 0.644 |
| Original six | Context | 1469 | 165 | 56 | 3530 | 89.9% | 96.3% | 0.930 |
| Seven additional | Baseline | 250 | 87 | 112 | 5278 | 74.2% | 69.1% | 0.715 |
| Seven additional | Context | 235 | 102 | 142 | 5248 | 69.7% | 62.3% | 0.658 |

**Decision: keep both offline.** Original test results were already known.
Additional records 105, 116, 121, 123, 201, 220 and 222 are from the same
database. They are not independent external validation. Record 201 accounts
for 190 of 337 positive windows and the new model misses 67 of them. In 105
it misses 32 of 36. The new model alone flags 1,701 of 2,706 noise blocks.

After seeing these results we explored rejecting noise before comparing
models. On the last 450 blocks of each noise source, the quality gate reduced
context flags from 859 to 5. Those sources share recordings with gate training.
On the additional ECG set the gate rejected 142 windows including 5 positives.
230 windows disagreed, including 67 positives. Both models flagged 226,
including 206 positives. Both missed 59 positives among retained windows.
Agreement cannot clear a patient. Windows are correlated and do not count
independent clinical events.

## Next experiments in order

1. Freeze both thresholds. Evaluate a mapped single lead from [INCART](https://physionet.org/content/incartdb/1.0.0/)
   with never-seen Holters grouped by patient. Verify gain, sampling and label
   mapping. Report per-patient misses, alarm episodes per hour and rejection.
2. Compare a causal detector with dual-detector quality checks, including
   [agreement-based SQI](https://ppg-beats.readthedocs.io/en/stable/functions/detect_ecg_beats/).
   Test mixed ECG and motion artifacts, then isolated bench hardware.
3. Build AF screening separately using the CinC labels. Avoid reusing PVC
   predictions as AF labels. Validate patient separation where IDs permit.
4. Only after those checks, profile a streaming implementation on the actual
   ESP32. Compare sample jitter, memory, radio interference and battery draw.
