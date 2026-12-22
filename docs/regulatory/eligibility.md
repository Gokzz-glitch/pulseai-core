# Population eligibility gate (GAP-14)

Status: software enforcement of the intended-use exclusions, written 2026-12-21 on branch
`prod/A09-eligibility`. **Research prototype; not a licensed medical device.** This page says
what the code enforces and, just as important, what it cannot know. Code:
`backend/eligibility.py`. Tests: `tests/test_eligibility_gate.py`,
`tests/test_eligibility_api.py`.

## Why

The intended use ([intended-use.md](intended-use.md)) excludes children and people with an
implanted pacemaker or defibrillator because PULSEAI was not evaluated for them. Until now nothing
in the software stopped such a person getting a result (GAP-14, HAZ-020). The evidence base shows
why a result for them has no support: the MIT-BIH QRS evaluation used the 44 non-paced records
only (intended-use.md, measured-performance table), and no evaluation of any kind used children
or paced patients as a defined group. We did not examine whether the CinC 2017 records contain
any; there is no per-record age or device metadata in what we use.

## What is enforced

A person is **not evaluated, and therefore refused**, when the declared subject falls under any
rule below. The rules are the owner's decision recorded in CONTRACTS C3; the 18 and 110 cut-offs
are not taken from a standard.

| Declared subject | Development | Production | Code |
|---|---|---|---|
| `age_years` < 18 (including 0) | refused | refused | `age_below_18` |
| `age_years` > 110 | refused | refused | `age_above_110` |
| `age_years` missing | allowed, unconfirmed | refused | `age_missing` |
| `age_years` negative, NaN, infinite, bool, string, list | refused | refused | `age_invalid` |
| `implanted_device` = `pacemaker` | refused | refused | `device_pacemaker` |
| `implanted_device` = `icd` | refused | refused | `device_icd` |
| `implanted_device` = `unknown` or missing | allowed, unconfirmed | refused | `device_unknown` |
| `implanted_device` anything else | refused | refused | `device_invalid` |
| no subject at all | allowed, unconfirmed (exempt) | refused | `subject_missing` |
| subject is not an object | refused | refused | `subject_invalid` |
| replay of a public recording (`ingestor.active_source == "REPLAY"`) | allowed, unconfirmed (exempt) | allowed, unconfirmed (exempt) | n/a |

Details of the reading rules: numbers are compared as given (17.99 is under 18; 18.0 passes);
a string such as `"45"` is refused, not coerced; `implanted_device` is matched ignoring case and
surrounding spaces. Whenever a subject is supplied, a value the code cannot read is a refusal in
both modes (fail closed). In production the pass condition is exactly: a valid age from 18 to 110
and `implanted_device == "none"`.

`eligibility_confirmed: true` appears on a result only in that case. It means "the operator
declared an eligible adult without a device", not that anyone verified it. Exempt results carry
`eligibility_confirmed: false` plus `eligibility_exempt` (`public_recording_replay` or
`development_no_subject`). A development call with a partial subject (for example an adult
with no device declared) is analysed with `eligibility_confirmed: false` and no exempt marker.

### What a refusal looks like

- **REST** `POST /api/predict`: HTTP 422, body exactly
  `{"status": "not_analysed", "reason": "population_not_evaluated", "detail": "..."}`.
  No `category`, no `fhir_report`. The subject is the optional `subject` object in the body:
  `{"age_years": 54, "implanted_device": "none"}`. `/api/predict` does **not** fall back to the
  active patient session: it is a stateless strip call, and borrowing another person's
  declaration would be worse than refusing. In production a call without `subject` is refused.
- **Live stream**: each inference cycle reads the session (`state.patient` when present, else
  today's `state.active_patient`; fields `age_years` falling back to `age`, and `implanted_device`)
  and, when refused, broadcasts `{"type": "prediction", "status": "not_analysed",
  "reason": "population_not_evaluated", "detail": ..., "ecg_snapshot": [...]}` with no
  `category`, sets `latest_prediction` to the same body, clears `latest_diagnostic` (so a report
  about the previous person is not served), writes no FHIR report, and pushes nothing to Firebase.
  The waveform snapshot is still sent so the trace on screen keeps moving; it is a display, not an analysis.
- **Audit chain**: event `analysis_refused` with `{"reason", "code", "path"}` only: the rule
  that fired and `predict` or `live`. No age, no device value, no patient reference. On the
  live path it is written once per change of session or rule, not every 5 s cycle.
- **Not touched**: the six categories, `rhythm.py`, `rhythm_params.json`. An eligible result is the
  same as before apart from the added `eligibility_confirmed` key.

## What is attested by the operator

The software checks a **declaration**. It never sees the person. Therefore:

- Age and implanted-device status are whatever the operator typed. A wrong or careless entry
  (an adult's details used for a child's strip, "none" entered without asking) passes.
  The gate is a second line of defence behind operator screening and training, not a replacement.
- `/api/predict` does not bind the `subject` to the strip: nothing proves the strip came from that person.
- In the live stream the session describes who is *supposed* to be wearing the electrodes.
  If the operator swaps people without starting a new session, the old declaration applies.
- Self-declared `unknown` is handled (refused in production). A person who does not know and says
  `none` is not detectable.

## What the software cannot know

- Whether a person has a pacemaker or ICD that nobody declared. Pacing pulses may be absent from
  a single-lead AD8232 trace, filtered out, or hidden in a strip where the heart is intrinsically
  conducting. The signal check below finds almost no real pacing, so its silence means nothing.
- A person's true age. The 18 cut-off is an intended-use boundary, not a physiological one.
- Other people outside the evaluated population that the rules do not name (for example pregnancy,
  congenital heart disease, other implanted devices, people on medication affecting rhythm).
  Those are not enforced here; the "It is not intended to" list in intended-use.md is the reference for what is out of scope.

## Signal check: pacemaker-like spikes

Separate from this gate, `backend/spike_filter.py` refuses a strip that carries a regular train of equal, very narrow spikes:
the result is `POOR_RECORDING` with the reason `pacing_like_spikes`, on REST and live, always on. It exists because such spikes
over a normal ECG could come out as `POSSIBLE_AF`. It replaced the optional `PULSEAI_PACED_ADVISORY` flag on 2026-12-22.

It is **not a pacemaker detector**. It refused 0 of 8,528 CinC 2017 strips and removed 127 of 135 synthetic false `POSSIBLE_AF`
results, but found only 1 of 480 windows in the four MIT-BIH records with real pacing. Its silence means nothing.
Numbers and commands: [evidence/spike-filter-2026-12-22.md](evidence/spike-filter-2026-12-22.md).

## Not done

- No clinical evaluation of PULSEAI in children, in paced patients, or of the spike check.
- No pacemaker/ICD signature in the refusal path: it needs clinical data, and a false refusal or
  false pass there has not been characterised.
- The dashboard (A10) and `/api/patient` (A04) must collect and send `age_years` and
  `implanted_device`. Until A04's session carries those fields, **a production live session is
  refused** because the device is unknown. That is the safe failure, but it is a hard integration dependency.
- When leads come off on an excluded subject the existing leads-off notice
  (`POOR_RECORDING`, reason `leads_off_reported_by_device`) is still shown: it is a signal-quality notice about the electrodes, not a
  rhythm analysis, and it was left untouched to keep the hunk in `main.py` small.
- A refusal appears once the live buffer is full (30 s by default), because the check runs in the
  inference cycle. Refusing at registration would need a hunk in `/api/patient` (A04's).
- The UI must not show "awaiting strip" for a refused session; it must show the `detail` text (A10).
- Operator training and the wording of the screening question are the owner's.

## How this was verified

Run from the repository root with the shared venv:

```
python -m pytest -q tests/test_eligibility_gate.py tests/test_eligibility_api.py tests/test_spike_filter.py
python -m pytest -q tests          # full suite
python scripts/check_claims.py
```

The gate tests cover the whole truth table above (ages 0, 1, 17, 17.99, 18, 110, 110.5, 111,
huge, negative, NaN, infinity, string, bool, list; every device value, garbage and missing; demo and
production). The API tests drive `POST /api/predict` through the Starlette test client and call
`run_inference_cycle()` directly with a full buffer. A mutation check (forcing the gate to always allow)
made the API tests fail, so they do bind to the gate. Not verified: a browser, real MQTT or
serial devices, a real paced recording, and the A04 / A10 merges.
