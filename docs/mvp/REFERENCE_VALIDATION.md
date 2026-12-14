# AD8232 reference comparison bench protocol

This harness measures agreement on a bench recording. Synthetic checks exercise
software arithmetic; they do not establish performance on AD8232 recordings.

**No live subjects are used until power isolation is reviewed.** Record the
reviewer and reviewed wiring/power arrangement before proposing any subject
session. Battery operation alone is not an isolation review. Follow the electrical
safety restriction in the root README. This protocol starts with a simulator.

## Bench setup and acquisition

1. Record the simulator/reference device model, settings, firmware revision,
   AD8232 board and ESP32 revision, ADC range, gain, nominal sample rates, filter
   settings, wiring diagram and power arrangement in the bench log. Use synthetic
   session identifiers. Keep raw files unchanged and save the command and JSON.
2. Use an ECG patient simulator with suitable isolated outputs, following its
   manual. Connect the AD8232 lead wires to the corresponding labelled simulator
   terminals for the chosen vector; document the module's RA/LA/RL or other
   labelling explicitly. Do not infer a lead vector from wire colours. For a
   reference recorder, acquire the same vector and document its lead mapping.
   Have the bench owner review any split connections, grounds and power paths
   before connection. Human electrode placement is outside this simulator run.
3. Acquire both channels concurrently, with a distinctive simulator rate change
   or timing marker to disambiguate periodic beats. Start with a 30 second stable
   segment, then record at least 60 seconds each at several simulator rates and
   with controlled noise/lead-disconnect segments. Log the actual duration and
   settings of every segment. For a reference device, obtain its exported beat
   annotations or independently reviewed reference beat marks.
4. Export uniformly sampled CSVs as below. Preserve dropped-sample information:
   the loader rejects gaps and changing rates. Repair acquisition or split the
   recording at gaps and report the excluded duration separately; do not silently
   fill missing data. Remove identifying metadata before using recordings here.
5. Run the command, inspect the aligned traces independently and verify lag against
   the timing marker. Repeat with reversed polarity if appropriate to the setup.
   A lag at the search boundary needs investigation and a documented search range.
   Stable periodic signals can produce several plausible correlation maxima.
   A single constant lag cannot correct clock drift: compare lag in successive
   segments and report drift rather than assuming alignment remains valid.

## CSV format and command

Both CSVs have `timestamp,raw_adc,sample_rate` columns. Timestamp is in seconds,
strictly increasing, within 1% of the declared interval. Sample rate is constant
and at least 100 Hz. `raw_adc` holds finite counts (reference amplitudes may be
in arbitrary units). Each file's first timestamp is treated as time zero;
correlation estimates the relative waveform delay, not an absolute clock offset.

The reference CSV additionally requires `r_peak`, `1` on each reference beat
sample and `0` elsewhere. An all-zero annotation column means no reference beats,
not missing annotations. There is no automatic reference beat detection. The
existing MIT-BIH evaluation uses optional WFDB, which is outside the pinned CI
dependencies; this command uses CSV exports and adds no dependency.

```bash
python scripts/reference_validation.py device.csv reference.csv > bench-result.json
python scripts/reference_validation.py tests/fixtures/reference_ecg/device.csv tests/fixtures/reference_ecg/reference.csv --fs 250
python -m pytest -q tests/test_reference_validation.py
```

Options: `--fs 500` selects the common rate, `--tolerance-ms 150` the inclusive
beat tolerance, `--max-lag-s 2` the symmetric alignment search bound, and
`--quality-window-s 30` the disjoint quality window (minimum 10 seconds).

## Metric definitions and limitations

- Remove the ADC DC offset, polyphase resample both waveforms, and cross-correlate
  centred signals within the lag bound. Select maximum absolute correlation to
  allow reversed polarity. Positive lag means the device waveform is late.
  Lag samples are at the reported common rate. Only the common overlap is scored;
  report its samples/seconds and original input sample counts alongside metrics.
- Run the existing QRS detector on the whole resampled device signal before
  cropping detections to the overlap. Reference beats are cropped to the same
  interval. Match in chronological order, consuming each beat at most once within
  tolerance. Sensitivity is TP / reference beats; PPV is TP / detected beats.
  JSON includes TP, FN, FP and both denominators. Empty denominators produce null.
  Quality-rejected samples remain in beat scoring, so rejection cannot hide misses.
- Compute instantaneous HR as 60 / RR seconds. Compare intervals only when both
  endpoints match and are consecutive in both beat sequences. Missed/extra beats
  break a pair; report the paired interval count. MAE is the mean absolute HR
  difference; Bland-Altman bias is mean(device HR minus reference HR), and limits
  are bias +/- 1.96 times sample SD (ddof=1). No pairs produces null HR metrics;
  fewer than two pairs produces null SD/limits. These intervals within a recording
  are correlated; descriptive limits are not independent-subject inference.
- Apply the existing `analyze_strip` quality check to disjoint windows of the
  original device capture, including the tail. Reject a window exactly when it
  returns `POOR_RECORDING`. A tail under 10 seconds is rejected by that existing
  rule. The rejected fraction is rejected original samples / all original samples,
  with per-window reasons. Rate-based inconclusive results are not quality rejection.

## Synthetic CI pair

`tests/fixtures/reference_ecg/generate.py` regenerates two 12 second, 250 Hz files
using seed 32. The device is the reference delayed by 37 samples (148 ms), scaled
by 600, offset by 2048 counts and perturbed by small Gaussian noise. Reference
marks are at samples 200, 450, 700, 975, 1200, 1475, 1700, 1975, 2225, 2450, 2725.
All 11 beats lie inside the overlap: expected TP=11, FN=0, FP=0, sensitivity=11/11,
PPV=11/11. All 10 paired RR intervals are equal in the two files after alignment,
so expected HR MAE, bias and limits are zero up to floating-point precision.
Expected quality rejection is 0/3000 original samples. Tests also check nonzero
hand-computed HR errors, misses, extras, resampling and rejected tails. No bench
measurement or performance claim is inferred from this pair.

## Reading the comparison audit

The CSV loader checks both neighboring intervals and accumulated deviation from the declared sampling clock. At a discrepancy of half a sample or greater the comparison stops. This is an engineering tolerance chosen because this comparator assigns samples to the nearest nominal index. It is not a device performance standard. Preserve the source recording. Investigate timing or use a separately validated time reconstruction process before comparing a drifting clock.

The JSON records SHA-256 values for both files, maximum clock residual in samples, overlap correlation and polarity, excluded samples at the common rate and excluded beats. Malformed reference annotations are rejected before cropping. High absolute correlation alone cannot rule out alignment to a neighboring cycle. Review the actual lag, boundary flag and overlap before using the scores. A result with no annotated beats cannot establish sensitivity.

The supplied pair is tagged `synthetic_fixture` by content. Other inputs remain `unverified`. Confirm the source, acquisition chain and annotations independently. Keep the hashes and results together in restricted storage.
