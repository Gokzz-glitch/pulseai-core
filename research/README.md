# Recorded ECG experiments

Research only. No automatic alert path uses these models. All stages run on CPU
from local files. Missing or mismatched inputs stop execution. No downloads or
synthetic substitutes. See records.sha256 for the exact 72 files. Preserve CRLF
in WFDB headers. Use a private data directory outside the repository.

## Sources and credit

* [MIT-BIH Arrhythmia Database v1.0.0](https://physionet.org/content/mitdb/1.0.0/).
  Moody GB, Mark RG. The impact of the MIT-BIH Arrhythmia Database.
  IEEE Eng Med Biol Mag 20(3), 2001. Stage .hea/.dat/.atr in DATA/data.
  [Mirror used](https://github.com/nikhilcsd45/ecg-arrhythmia-detection-xai/tree/083384a1aead68aa048a971ae68ea9fcc018040e/dataset/mitdb).
* [MIT-BIH Noise Stress Test Database v1.0.0](https://physionet.org/content/nstdb/1.0.0/).
  Moody GB, Muldrow WE, Mark RG. A noise stress test for arrhythmia detectors.
  Computers in Cardiology 1984. Stage bw, em and ma .hea/.dat in DATA/noise.
  [Mirror used](https://github.com/insung3511/ecg-csv/tree/817ce3e1b8420c0eeae6551e5a12e4cc81a8e12b/nstdb/1.0.0).
  Noise checksums cross-checked against [another copy](https://github.com/wjcai/QRS_detector/blob/f93fd0805e7992709745085aa0ce6a25375b7816/data/nstdb/SHA256SUMS.txt).
* PhysioNet, Pollard et al., Nature Health (2026), doi:10.1038/s44360-026-00096-z.
  Both databases use the [Open Data Commons Attribution License 1.0](https://opendatacommons.org/licenses/by/1-0/).
  No raw data committed. Checksums checked against mirror manifests, without
  independent verification against the origin server.

## Run from repository root

Tested with Python 3.12, NumPy 2.3.5, SciPy 1.17.0, scikit-learn 1.8.0,
jsonschema 4.26 and httpx. Use a separate research environment from TensorFlow.

```sh
export OPENBLAS_NUM_THREADS=1
export PULSEAI_RECORDS=/absolute/path/to/DATA
python scripts/recorded_benchmark.py "$PULSEAI_RECORDS" research
python scripts/quality_experiment.py "$PULSEAI_RECORDS" research
python -m unittest discover -s tests
```

The last command checks the recorded replay only when PULSEAI_RECORDS is set.
Default CI lacks the raw files. Both scripts regenerate derived JSON artifacts.

## Endpoint and limitations

The fixed split in benchmark.json uses 12 training, 4 validation and 6 test
records. No overlap, and neither record of the known repeated subject 201/202
is used. This convenience subset is not population representative. First MLII
channel, non-overlapping 720-sample windows at 360 Hz, resampled to 500 Hz
then filtered with PulseAI DSP at 60 Hz. Ignore the trailing partial window.
Only N and V among tracked beat codes are allowed, with at least one V making
a positive. Other tracked beat types and selected artifact markers exclude a
window. No rhythm labels, beat positions or patient IDs are classifier inputs.
The restricted WFDB decoder is only for these pinned files.

Fit standardized, balanced logistic regression to spectral and morphology
features. Choose the F1-maximizing threshold on validation only (0.70889).
At test, 894 true positives, 740 misses, 249 false positives and 3,337 true
negatives. Sensitivity was only 8.3% on record 223. Do not infer AF detection,
clinical performance or performance of the existing CNN from these data.
The examples use signed score changes after replacing each 200 ms interval
with the median. A null interval means no positive contribution was found.
Occlusion is model sensitivity, not evidence of anatomical localization.

The original SQI admitted all 2,706 noise-only windows. After seeing this
failure, a separate exploratory classifier learned from the training ECG
and first 450 windows of each noise source. Test on the last 450 per source
after a two-window gap. The same recordings and previously inspected test
cohort are reused, so this is exploratory. See quality_evaluation.json.
Noise gain is unspecified. Features normalize each window, but gain can
affect the original SQI. Noise alone is easier than corrupted ECG. Verify
on a new cohort and wearable motion recordings before changing live gates.
