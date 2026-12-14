# Synthetic ECG judge rehearsal

Private, offline software rehearsal. Synthetic fixtures only; no diagnosis or
patient use. Run from the repository root using Python 3.10 or later. No network,
backend, hardware, accounts or third-party packages are needed for this folder.
The existing fixture generator needs NumPy; do not regenerate the supplied CSVs.

## Reproduce

```bash
python3 -S demo-kit/pulseai/rehearsal.py
python3 -S demo-kit/pulseai/rehearsal.py --invalid-sample
python3 -S -m unittest discover -s demo-kit/pulseai -p 'test_*.py' -v
```

The first command exits 0 with JSON `status: PASS`. The second intentionally exits
1, writes `{"status": "FAIL", "error": "sample 0: values must be finite"}` to
stderr and leaves the fixture unchanged. It changes device sample 0 to NaN in
memory. The third command runs 13 standard-library regression tests, including
both CLI paths, malformed rows, missing/invalid annotations, non-finite samples,
timestamp gaps, accumulated clock drift, flat inputs, polarity and lag direction.

The rehearsal reads the actual files at
`tests/fixtures/reference_ecg/{device,reference}.csv`. Defaults resolve relative
to the script, so the script can also be invoked by absolute path from another
working directory. Optional `--device` and `--reference` paths allow local failure
checks; the PASS contract remains specific to this supplied synthetic pair.

| Check | Actual fixture expectation |
|---|---|
| Samples | 3,000 per CSV at 250 Hz, interval 0.004 seconds |
| Time extent | timestamps 0 to 11.996 seconds; sample-count duration 12 seconds |
| First raw value | device 2048.272744; reference 0.000000 |
| Reference annotations | 11 marks at indices 200, 450, 700, 975, 1200, 1475, 1700, 1975, 2225, 2450, 2725 |
| Device waveform lag | +37 samples / 250 Hz = +0.148 seconds (device late) |
| Common overlap | 2,963/3,000 samples per input, 11.852 seconds; 37 samples per input excluded |
| Aligned correlation | approximately 0.999995358 for this pair; rehearsal threshold 0.999 |

Timestamp integrity checks require finite values, constant rate, neighboring
intervals within 1% plus 0.1 microsecond, and accumulated timing residual below
half a sample, following the existing loader. Each file's first timestamp is
normalized to its own time zero. Absolute start-clock offsets are not measured.
The native-rate alignment removes DC offsets and searches maximum absolute
cross-correlation within +/-2 seconds; positive final polarity is required for
this fixture's PASS. This rehearsal neither resamples nor detects QRS beats,
calculates HR agreement, applies signal-quality gates or verifies file hashes.
Its correlation threshold is a fixture regression threshold, not a device
acceptance criterion. Synthetic correlation cannot establish hardware performance.

## Existing full comparator

In an already provisioned environment with the repository's pinned dependencies,
run the existing full script and its tests from the repository root:

```bash
python3 scripts/reference_validation.py tests/fixtures/reference_ecg/device.csv tests/fixtures/reference_ecg/reference.csv --fs 250
python3 -m pytest -q tests/test_reference_validation.py
python3 -m pytest -q tests
```

Do not install or download anything during this private rehearsal. The full
script uses NumPy, SciPy and the existing rhythm analysis. As documented in
[the existing protocol](../../docs/mvp/REFERENCE_VALIDATION.md), its fixture
expectations are `input_kind: synthetic_fixture`, lag 37 samples, TP=11, FN=0,
FP=0, sensitivity 11/11 annotated beats, PPV 11/11 detections, 10 paired RR
intervals, HR differences near zero and quality rejection 0/3,000 samples.
These are expected full-script outputs; the dependency-free rehearsal does not
compute them. At the full script's default common rate of 500 Hz, the expected
lag is 74 common-rate samples. Keep the common rate with every lag number.

## 90-second speaker script

**0–20 seconds:** “This is an offline rehearsal with two synthetic ECG files.
There are no people or patient recordings in this demonstration. We are checking
file integrity and time alignment. This does not produce a diagnosis or show
performance of a physical ECG device.”

**20–45 seconds:** Run the first command. “Each file has 3,000 samples at 250
samples per second. The reference contains 11 supplied beat marks. The first
device value is 2048.272744 ADC counts. The device waveform was generated with
a delay, scale change, DC offset and small noise. The check reads these files;
it does not manufacture an expected result.”

**45–65 seconds:** Point to alignment. “The recovered delay is 37 samples, or
148 milliseconds. After alignment we compare 2,963 of the 3,000 samples in each
file. Correlation is about 0.999995 on this synthetic pair. That number checks
the rehearsal arithmetic; it is not evidence of agreement on hardware.”

**65–90 seconds:** Run `--invalid-sample`. “Now a non-finite sample is introduced
in memory. The check exits with a failure before alignment and leaves both files
unchanged. Our full comparator additionally checks detected beats, HR intervals
and quality rejection. Independent simulator recordings and independently reviewed
reference marks are still needed before any device agreement claim.”

## Fallback

If the dashboard, device or project dependencies are unavailable, use only the
three standard-library commands above. If Python itself is unavailable, show the
fixture expectation table and narrate the invalid-sample message as an expected
result. Explicitly say execution was not performed; do not present the table as
fresh output. Preserve any actual error for the reviewer. Stop on an unexpected
fixture mismatch; do not edit fixtures or relax thresholds to make the demo pass.

## Independent reference-device checklist (future simulator bench work)

This checklist specifies work still needed; no hardware acquisition was performed
for this handoff. Use only a synthetic ECG simulator, with no person attached.
Follow the [existing bench protocol](../../docs/mvp/REFERENCE_VALIDATION.md).

- [ ] Have the bench owner review isolated simulator outputs, lead mapping,
  grounds and power paths before connecting a device or splitting a signal.
- [ ] Record simulator/reference-recorder models, revisions, settings, rates,
  filters, gain, ADC range, lead vector and reviewed wiring/power arrangement.
- [ ] Set comparison tolerances and acceptance criteria before acquisition;
  do not substitute this fixture's correlation threshold for hardware criteria.
- [ ] Acquire the same simulator vector concurrently on the AD8232 chain and an
  independent reference recorder. Include a timing marker or distinctive rate
  change to distinguish neighboring cycles.
- [ ] Capture an initial 30-second stable segment, then at least 60 seconds at
  each planned rate/noise/disconnect setting. Log actual sample counts, durations
  and settings; use synthetic session identifiers.
- [ ] Obtain exported reference beat marks or independent reviewer annotations.
  Do not derive the reference marks from the device detector being assessed.
- [ ] Preserve original exports and hashes. Check units, finite values, constant
  rates, timestamp gaps and drift. Do not silently fill gaps or discard failures.
- [ ] Run the full script with recorded parameters. Independently inspect aligned
  traces and the timing marker, polarity, lag boundary, overlap and exclusions.
  Compare successive segments to assess drift; a single lag cannot correct it.
- [ ] Report TP, FN, FP, both beat denominators, paired HR interval count and
  rejection numerator/denominator, including failed/excluded segments and reasons.
- [ ] Archive commands, JSON, raw synthetic captures and reviewer signoff. State
  exactly which simulator settings were tested and which remain untested.

## Validation in the assigned workspace

- `PYTHONDONTWRITEBYTECODE=1 python3 -S -m unittest discover -s demo-kit/pulseai -p 'test_*.py' -v`: 13 passed, 0 failed.
- `PYTHONDONTWRITEBYTECODE=1 python3 -S demo-kit/pulseai/rehearsal.py`: PASS; fixture values above observed.
- The invalid-sample CLI exits 1 as intended, confirmed by its regression test.
- `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q tests` and
  `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q tests/test_reference_validation.py`:
  unable to start because pytest is absent; 0 tests executed in each command.
- `PYTHONDONTWRITEBYTECODE=1 python3 scripts/reference_validation.py tests/fixtures/reference_ecg/device.csv tests/fixtures/reference_ecg/reference.csv --fs 250`:
  unable to start because NumPy is absent. Full-comparator metrics were not verified
  here. No dependencies were installed. The independent bench checklist remains
  unexecuted.
