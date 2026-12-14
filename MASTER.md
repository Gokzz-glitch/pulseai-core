# 🫀 PULSEAI: Edge-Cloud Arrhythmia Platform
**Master Setup & Onboarding Guide**

Welcome to the PulseAI repository. This document serves as the absolute source of truth for understanding, cloning, and running the PulseAI platform in **under 5 minutes**.

PulseAI is a single-lead ECG AF screen: it ingests raw samples (ESP32 + AD8232, a recording, or a simulator), analyses 30 s strips with a deterministic rhythm algorithm (`backend/rhythm.py`), and reports possible AF, regular rhythm, inconclusive or poor recording, with a preliminary FHIR DiagnosticReport for possible AF.

> **Status: research prototype, not a licensed medical device.** Not for monitoring or emergencies; it does not detect VT, VF or a heart attack. Measured numbers and their limits are in the Status section of `README.md`; the regulatory file is `docs/regulatory/`.

> **Electrical safety:** power the ESP32/AD8232 from a battery only when electrodes are on a person. Never wire it to a laptop on its charger.

---

## 📂 Repository Structure

### 1. Backend (`/backend`)
*   `main.py`: FastAPI server (REST + WebSocket). Keeps a rolling 30 s strip, analyses it every 5 s, writes a hash-chained audit log.
*   `rhythm.py`: QRS detection, signal-quality gates, rate gates and the logistic AF score. Parameters in `rhythm_params.json` (fitted on half of CinC 2017, with provenance).
*   `signal_processing.py`: display filters and the sample rate (`FS`).
*   `ingestion.py`: Serial/USB, private MQTT (public brokers refused) or HTTP input.
*   `ml_model.py`, `hctg_net_model.h5`: the retired Keras CNN, kept for comparison only; not used by the API.

### 2. Dashboards
*   `vanilla_demo.html`: zero-dependency page that connects to the backend WebSocket.
*   `demo2.html`: seven test cases; each sends a seeded 30 s synthetic strip to `/api/predict` and checks the expected safe result.
*   `/frontend`: React/Vite dashboard (needs Node.js).
*   `faculty_demo.html`: scripted walkthrough with preset results; it never calls the backend and shows the old labels.

### 3. Tests and evaluation
*   `tests/`: pytest suite (rhythm safety, API, transport, audit, claims gate).
*   `scripts/qrs_eval_mitdb.py`, `scripts/rhythm_fit_eval.py`: reproduce the MIT-BIH and CinC 2017 evaluations.
*   `fast_feeder.py`: pumps a sine wave into `/api/ingest` for UI testing (expect "poor recording": a sine wave is not ECG).

---

## 🚀 5-Minute Quickstart

### Step 1: Start the backend
Python 3.10+:
```bash
cd backend
pip install -r requirements.txt
python -m uvicorn main:app --host 127.0.0.1 --port 8000
```

### Step 2: Open a dashboard
Open `demo2.html` (seeded test cases) or `vanilla_demo.html` (live stream) in Chrome or Edge.

### Step 3: Stream data
Connect the ESP32 (battery powered) or replay a recording; the backend reports a result once it has 30 s of signal.

---

## 📡 Hardware Integration (ESP32)
If you are connecting an actual ESP32 sensor:
1. Ensure the ESP32 is plugged in (typically `COM4` on Windows).
2. The `ingestion.py` module handles the Serial baud rate (115200). 
3. Run `python backend/serial_test.py` to confirm raw data is arriving cleanly before connecting the AI engine!

## 🎓 Refitting the AF screen
`python scripts/rhythm_fit_eval.py --data training2017 --fit` refits weights and thresholds on the CinC 2017 development half only and rewrites `backend/rhythm_params.json`. Re-score the held-out half and record the run before quoting any number (ADR-0001).

---

## 🤖 AI Agent Boot Protocol
**Attention AI Assistants (Gemini/Claude/ChatGPT, etc):**
If the user tells you to "check MASTER.md and start my project", execute the following tasks sequentially:
1. Verify `requirements.txt` is installed in the local environment. If not, run `pip install -r backend/requirements.txt`.
2. Launch the backend with `python -m uvicorn main:app --host 127.0.0.1 --port 8000` from the `backend/` directory in a background process.
3. Once `/health` answers, open `demo2.html` in the user's default browser (`Start-Process "demo2.html"` on Windows) and run the seven test cases.
4. For a live view, open `vanilla_demo.html` and stream from the ESP32 (battery powered) or a recording.
5. Notify the user the system is fully alive!
