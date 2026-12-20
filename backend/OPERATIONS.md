# PulseAI on a small CPU host

Use one process for one live stream. The capture buffer, active patient, source,
alert history, audit writer and WebSocket viewers share in-memory state. Multiple
workers on the same device split that state and can compete for the serial port.

## Choose the smallest installation that fits

| File | Capabilities |
|---|---|
| requirements-lite.txt | API, WebSockets, NumPy/SciPy filtering, local rules, USB serial, TCP and HTTP input |
| requirements.txt | Lite plus TensorFlow/Keras, MQTT and Firebase dependencies |

For a pre-staged wheelhouse and a compatible Python environment, run from backend:

```sh
python -m pip install --no-index --find-links /path/to/wheels -r requirements-lite.txt
PULSEAI_DEFAULT_SOURCE=HTTP python -m uvicorn main:app --host 127.0.0.1 --workers 1
```

Docker accepts --build-arg REQUIREMENTS=requirements-lite.txt from the backend
build context. The default image still uses the full requirements. Building the
image requires package access or a prepared cache. No model downloads at runtime.
The lite configuration can run local rules without cloud credentials. It does
not load the experimental screening models. The existing RECORDED_REAL replay
source additionally requires wfdb and a local RECORDS directory.

Set PULSEAI_DEFAULT_SOURCE=SERIAL and PULSEAI_SERIAL_PORT for bench USB.
Raw live ingestion expects 500 samples/s. Set COLAB_INFERENCE_URL only if
authorized to send ECG and patient IDs to that endpoint. Leave FIREBASE_KEY_PATH
unset for local operation. MQTT starts only when selected. PULSEAI_MQTT_HOST and
PULSEAI_MQTT_TOPIC override the legacy defaults. Never send patient data to the
public demo broker. Keep this research service isolated. Set an API key and
specific CORS origins for networked testing. Production startup checks now fail
closed. Do not expose /health publicly because it includes session information.

## Request contract and limits

POST /api/predict takes a flat numeric ecg_window, optional sample_rate_hz
(integer 125 through 1000, default 500), patient_id (FHIR id), and filter_config
with optional mains_hz 50 or 60. Supply 2–10 seconds of a single lead. Include
the true sample rate. Resampling cannot restore missing frequency content.
Partial windows previously padded, oversized payloads and malformed inputs now
return 422. Apply a body-size limit upstream since JSON is parsed before these
checks. The returned sample_rate_hz is 500 and input_rate_hz records the original.
Both inference paths score the latest two seconds after filtering available
context. Older versions centered on the largest peak. A flat tail now abstains.
The optional beat_agreement field compares amplitude and slope peaks. This is
an advisory measurement only. It never changes a label or gates an alert.

Default concurrent API predictions per process are limited to two. Configure
PULSEAI_API_CONCURRENCY for the host. HTTP 429 includes Retry-After. Live
inference has a separate worker with one pending snapshot. During overload a
new snapshot replaces an older pending one, so events can be missed. Monitor
/health.stream.coalesced_windows, worker_errors, pending and cloud_skips.
The cloud POST deadline is two seconds. Failures trigger local fallback with
2, 4, 8, 16, 32 and 60 second retry delays. A successful probe resets the delay.

Repeated flags carry an episode ID and window count. A changed label, interrupted
sequence, elapsed gap over 2.5 seconds, non-flag or session reset starts a new
group. Every flagged window retains its report. Clients can group the messages
without hiding individual results. /api/diagnostic reflects the latest decision.

Scale live capture by assigning each independent sensor its own process,
endpoint, serial port or topic, and PULSEAI_AUDIT_LOG_PATH. Keep each viewer
on the corresponding endpoint. For independent window requests, scale HTTP-only
replicas with separate audit files and identical configuration. Do not mix
patients in one live stream. There is no distributed coordination, durable queue
or validated multi-patient isolation in this implementation.
