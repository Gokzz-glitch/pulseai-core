# PULSEAI demo script

The product is a **30-second AF spot check**: a single-lead ECG strip goes in,
and the laptop answers "possible AF, see a clinician", "no sign of AF",
"inconclusive" or "poor recording, record again". It never guesses on a bad
strip and never claims to detect anything else. For the demo, public
recordings with expert labels are replayed through exactly the same pipeline as
the sensor.

Before you start: `KEEP=1 bash scripts/demo/run_demo.sh` (or `BUILD=0 KEEP=1 ...`
when there is no internet; the images must have been built once), Wi-Fi **off**,
browser at `http://localhost:8080`, replay speed 4x. Keep the fallback video
open in a second window (see [JUDGE_README.md](JUDGE_README.md#offline-fallback)).

## 30-second version

| Time | Say | Do |
|---|---|---|
| 0-5 s | "Wi-Fi is off. This laptop is the whole system." | Show the Wi-Fi icon off. Click Start session. |
| 5-15 s | "This is a public AF recording, labelled by experts. Same pipeline as our sensor." | Click **A01376**. The trace runs; the chip turns to REVIEW: POSSIBLE AF. |
| 15-22 s | "It says possible AF, asks for a clinician, and writes a preliminary FHIR report." | Point at the agreement line and the FHIR panel ("preliminary"). |
| 22-30 s | "Noisy strip: it refuses to guess." | Click **A07786**: POOR RECORDING, "check electrodes and record again". |

## 3-minute version

**0:00-0:20 The problem.** "The ESC 2020 AF guideline attributes 20 to 30% of
ischaemic strokes to AF, and AF is often silent. A 12-lead ECG at a district hospital is far from most villages. We want
a 30-second check a health worker can run, that says 'see a doctor' only when it
should, and never pretends on a bad recording."

**0:20-0:50 Offline, real data.** Wi-Fi off on screen. Start session; LIVE badge.
"These are recordings from the PhysioNet 2017 challenge, from the half our
thresholds never saw. The dataset label is shown next to our result, so you can
check us." Click **A01376** (AF). Possible AF, agrees.

**0:50-1:20 Normal.** Click **A08144** (Normal). "No sign of AF in this strip.
Note what it does not say: it does not say 'your heart is fine'. It is a screen
for one condition."

**1:20-1:50 Honest miss.** Click **A08353** (AF, fast). Not classified, rate above
120 bpm. "This one is AF and we do not flag it. Above 120 beats per minute we
refuse to make the call, because fast rhythms are where AF screens make
dangerous mistakes. We kept this strip in the demo on purpose."

**1:50-2:15 Bad recording.** Click **A07786** (Noisy). Poor recording. "Three
quarters of noisy strips in the test set get this answer instead of a guess."

**2:15-2:45 Numbers.** Show [METRICS_CARD.md](METRICS_CARD.md): "On 4,229
held-out recordings, when it commits it flags 96 of 100 AF strips and wrongly
flags about 2 of 100 normal ones. It also says 'inconclusive' to 4 in 10 AF
strips; that is the price of not guessing. All of this is on public hand-held
recordings, not yet on our board or on Indian patients; that is the pilot."

**2:45-3:00 Ask.** "A low-cost ESP32 + AD8232 board, a laptop, no cloud, FHIR
output for the clinic's records. We want one primary health centre and one cardiologist to
run the first comparison against 12-lead ECGs."

## If something goes wrong

| Problem | Do |
|---|---|
| Dashboard shows OFFLINE or 401s | `docker compose -f docker-compose.prod.yml ps`; `.env` must have the same `PULSEAI_API_KEY` and `VITE_PULSEAI_API_KEY` (run_demo.sh checks this). |
| A replay seems stuck | Click the same record again; switching source also stops a replay. |
| Anything else | Switch to the fallback video and keep talking. |

Words to avoid: "diagnoses", "detects heart attacks", "accurate", "clinical
grade", "certified", "real-time monitoring". Say "screen", "flags for a
clinician", "on public recordings". <!-- claims-ok -->
