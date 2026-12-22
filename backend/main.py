import logging
import json
import os
import asyncio
import time
from datetime import datetime, timezone
import collections
import secrets
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Header  # type: ignore
from pydantic import BaseModel  # type: ignore
from signal_processing import FS  # type: ignore
import rhythm  # type: ignore
import input_guard  # type: ignore  # A07: never-raise entry point to the frozen screen
import replay  # type: ignore
import eligibility  # type: ignore  # --- A09 ---
from fhir_generator import generate_fhir_diagnostic_report  # type: ignore
from fastapi.middleware.cors import CORSMiddleware  # type: ignore
from fastapi.responses import JSONResponse  # type: ignore  # --- A09 ---
from typing import List, Optional, Dict
from ingestion import DataIngestor  # type: ignore
from firebase_service import FirebaseService  # type: ignore
from audit_log import AuditLogger, pseudonymous_id, stable_client_id  # type: ignore
import release as release_integrity  # type: ignore  # A08: release manifest check

# --- A12 --- JSON logs with redaction (replaces logging.basicConfig); PULSEAI_LOG_LEVEL / PULSEAI_LOG_FORMAT
import observability as obs  # type: ignore
obs.configure_logging()
# --- /A12 ---
logger = logging.getLogger(__name__)

APP_VERSION = "3.0.0"
app = FastAPI(title="PulseAI single-lead rhythm review (research prototype)", version=APP_VERSION)

cors_origins = os.getenv("CORS_ALLOW_ORIGINS", "*").strip()
allow_origins = [o.strip() for o in cors_origins.split(",") if o.strip()] or ["*"]

app.add_middleware(
    CORSMiddleware,
    allow_origins=allow_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# The remote (Colab) inference bridge was removed from the clinical path (ADR-0001):
# it sent raw ECG to an arbitrary URL and trusted whatever label came back.
if os.getenv("COLAB_INFERENCE_URL", "").strip():
    logger.warning("COLAB_INFERENCE_URL is set but ignored: remote inference is not part of the analysis path.")

DEPLOYMENT_ENV = os.getenv("PULSEAI_DEPLOYMENT_ENV", "development").strip().lower() or "development"
ALLOW_PHI_LOGS = os.getenv("PULSEAI_ALLOW_PHI_LOGS", "0").strip().lower() in ("1", "true", "yes")

REALTIME_ONLY = os.getenv("PULSEAI_REALTIME_ONLY", "1").strip().lower() not in ("0", "false", "no")
if REALTIME_ONLY:
    logger.info("🛡️ Realtime-only policy enabled: synthetic simulation is blocked by default.")

API_KEY = os.getenv("PULSEAI_API_KEY", "").strip()
if API_KEY:
    logger.info("🔐 API key protection enabled for sensitive endpoints.")
else:
    logger.warning("⚠️ PULSEAI_API_KEY not set. Sensitive endpoints are currently unprotected.")

# Rhythm is analysed on whole strips (rhythm.py). 30 s matches the median CinC 2017
# recording the AF screen was evaluated on; never less than rhythm.MIN_STRIP_S.
STRIP_SECONDS = max(rhythm.MIN_STRIP_S, float(os.getenv("PULSEAI_STRIP_SECONDS", "30")))
ANALYSE_EVERY_SECONDS = max(1.0, float(os.getenv("PULSEAI_ANALYSE_EVERY_SECONDS", "5")))

class PatientSession(BaseModel):
    patient_id: str
    name: str
    age: int

class WirelessConfig(BaseModel):
    host: str
    port: int

class FilterConfig(BaseModel):
    mains_hz: int = 50
    notch_enabled: bool = True
    hp_enabled: bool = True
    lp_enabled: bool = True
    ma_enabled: bool = False
    median_enabled: bool = False
    hampel_enabled: bool = False
    clip_enabled: bool = False

BUFFER_SIZE = int(FS * STRIP_SECONDS)
EVAL_EVERY = int(FS * ANALYSE_EVERY_SECONDS)

# Global buffers and state
class State:
    def __init__(self):
        self.ecg_buffer = collections.deque(maxlen=BUFFER_SIZE)
        self._eval_counter = 0
        self.latest_prediction: Optional[dict] = None
        self.latest_diagnostic: Optional[dict] = None
        self.leads_off: bool = False
        self.active_patient: Optional[PatientSession] = None
        self.transition_until: float = 0.0  # Timestamp after which inference is re-enabled
        self.filter_config: dict = {
            "mains_hz": 50,
            "notch_enabled": True,
            "hp_enabled": True,
            "lp_enabled": True,
            "ma_enabled": False,
            "median_enabled": False,
            "hampel_enabled": False,
            "clip_enabled": False,
        }
        self.audit_logger = AuditLogger(os.getenv("PULSEAI_AUDIT_LOG_PATH", "audit/pulseai_audit.log"))
        self.active_viewers: Dict[str, Dict[str, str]] = {}
        # Offline replay of a public recording (ADR-0002); None when no replay has run.
        self.replay: Optional[dict] = None
        self.replay_task: Optional[asyncio.Task] = None
        
        # Firebase is off unless FIREBASE_KEY_PATH and FIREBASE_DB_URL are both set. Its
        # separate heart-rate stream is no longer turned into dashboard alerts: a rate
        # threshold on an unvalidated remote value is not part of the intended use.
        self.firebase_service = FirebaseService(
            key_path=os.getenv("FIREBASE_KEY_PATH", "").strip(),
            db_url=os.getenv("FIREBASE_DB_URL", "").strip(),
            on_alert=None,
        )

    def on_firebase_alert(self, report: str, bpm: int):
        """Callback to broadcast Firebase BPM alerts to all connected clients."""
        logger.info(f"🔥 Firebase Alert: {report}")
        payload = {
            "type": "firebase_alert",
            "message": report,
            "bpm": bpm,
            "timestamp": datetime.now().isoformat()
        }
        manager.broadcast_from_thread(json.dumps(payload))

state = State()
obs.instrument_audit(state.audit_logger)  # --- A12 --- counts audit append failures for /metrics and /ready

# --- Data Ingestion Engine ---
def on_raw_sample(val: float):
    """Callback for every raw sample received from ANY source."""
    if state.leads_off:
        return  # samples during leads-off are not ECG; the strip restarts when leads return
    state.ecg_buffer.append(val)

    state._eval_counter += 1
    if state._eval_counter >= EVAL_EVERY and len(state.ecg_buffer) >= BUFFER_SIZE:
        state._eval_counter = 0
        # Skip inference during the 2-second transition window after a mode switch
        if time.time() < state.transition_until:
            return
        asyncio.create_task(run_inference_cycle())

def on_status_change(is_on: bool):
    """Update leads off status and broadcast to clients."""
    if state.leads_off == (not is_on): return
    state.leads_off = not is_on
    # Never join ECG from before and after a leads-off gap into one strip.
    state.ecg_buffer.clear()
    state._eval_counter = 0
    manager.broadcast_from_thread(json.dumps({
        "type": "leads_off" if state.leads_off else "leads_on"
    }))
    if state.leads_off:
        res = _finalise(rhythm.analyze_strip([], FS, leads_off=True))
        state.latest_prediction = res
        manager.broadcast_from_thread(json.dumps({"type": "prediction", **res}))

# --- A12 --- rebind so the ingestor AND the replay feeder see the instrumented callbacks
on_raw_sample = obs.wrap_sample_callback(on_raw_sample)
on_status_change = obs.wrap_status_callback(on_status_change)
# --- /A12 ---
ingestor = DataIngestor(on_data_callback=on_raw_sample, on_status_callback=on_status_change)

# WebSocket manager
class ConnectionManager:
    def __init__(self):
        self.active_connections: List[WebSocket] = []
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def set_loop(self, loop: asyncio.AbstractEventLoop):
        self._loop = loop

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)
        logger.info(f"WebSocket connected. Active: {len(self.active_connections)}")

        peer = None
        if websocket.client is not None:
            peer = f"{websocket.client.host}:{websocket.client.port}"
        ua = websocket.headers.get("user-agent")
        viewer_id = stable_client_id(peer, ua)
        state.active_viewers[viewer_id] = {
            "peer": peer or "unknown",
            "user_agent": ua or "unknown",
        }
        websocket.state.viewer_id = viewer_id
        state.audit_logger.append("viewer_connected", {
            "viewer_id": viewer_id,
            "peer": peer or "unknown",
            "user_agent": ua or "unknown",
        })

        initial_state = {
            "type": "snapshot",
            "leads_off": state.leads_off,
            "ecg_snapshot": [*state.ecg_buffer],
            "prediction": state.latest_prediction,
            "diagnostic": state.latest_diagnostic,
        }
        await websocket.send_text(json.dumps(initial_state))

    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)
        viewer_id = getattr(websocket.state, "viewer_id", None)
        if viewer_id:
            state.active_viewers.pop(str(viewer_id), None)
            state.audit_logger.append("viewer_disconnected", {"viewer_id": str(viewer_id)})

    async def broadcast(self, message: str):
        dead = []
        for ws in self.active_connections:
            try:
                await ws.send_text(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)

    def broadcast_from_thread(self, message: str):
        loop = self._loop
        if loop is not None and loop.is_running():
            asyncio.run_coroutine_threadsafe(self.broadcast(message), loop)

manager = ConnectionManager()


def _enforce_api_key(x_api_key: Optional[str]) -> None:
    if API_KEY and not secrets.compare_digest((x_api_key or "").encode(), API_KEY.encode()):
        raise HTTPException(status_code=401, detail="Unauthorized")


def _startup_safety_checks() -> None:
    """Fail fast on unsafe production settings."""
    if DEPLOYMENT_ENV == "production":
        if not API_KEY:
            raise RuntimeError("PULSEAI_API_KEY is required in production.")
        if "*" in allow_origins:
            raise RuntimeError("CORS wildcard is not allowed in production.")
        ingestor.assert_secure_transport()



def _finalise(result: dict) -> dict:
    """Attach the decision-support notice. Every result needs clinician review."""
    out = dict(result)
    out["clinical_decision_support_only"] = True
    out["requires_clinician_review"] = True
    out["advisory"] = ("Research prototype, not a licensed medical device. Not for monitoring "
                       "or emergencies; it does not detect heart attack, VT or VF. A clinician "
                       "must confirm any result on a 12-lead ECG.")
    out.pop("r_peaks", None)  # internal detail, not sent to clients
    return out


@app.on_event("startup")
async def startup_event():
    manager.set_loop(asyncio.get_running_loop())
    _startup_safety_checks()  # outside the try: unsafe production settings must stop startup
    release_integrity.startup_check(DEPLOYMENT_ENV)  # A08: production refuses a missing or mismatched manifest
    problems = ingestor.mqtt_transport_problems()
    if problems and ingestor.active_source == "MQTT":
        logger.warning("MQTT settings unsafe for patient data: %s", "; ".join(problems))
    try:
        await ingestor.start()
        logger.info(f"🚀 PulseAI Ingestion Engine started (Active Source: {ingestor.active_source})")
        # Start Firebase Service in a separate thread/background
        state.firebase_service.start()
    except Exception as exc:
        logger.error(f"Ingestion Engine failed to start: {exc}")

@app.on_event("shutdown")
async def shutdown_event():
    logger.info("👋 Shutting down PulseAI platform...")
    await ingestor.stop()
    state.firebase_service.stop()

# --- A09 eligibility gate (GAP-14): an excluded subject gets no rhythm result ---
_refusals = eligibility.RefusalAudit()


def _subject_eligibility(subject, *, demo_mode: bool = False) -> "eligibility.Eligibility":
    return eligibility.check_subject(subject, production=DEPLOYMENT_ENV == "production", demo_mode=demo_mode)


def _publish_live_refusal(elig: "eligibility.Eligibility", pid: str) -> None:
    """Live stream: publish `not_analysed` (no `category`, no FHIR report), audit it once."""
    body = eligibility.refusal_body(elig)
    state.latest_prediction = body
    state.latest_diagnostic = None
    _refusals.refused(state.audit_logger, elig, path="live", key=pseudonymous_id(pid))
    manager.broadcast_from_thread(json.dumps({
        "type": "prediction", **body, "ecg_snapshot": [*state.ecg_buffer][-int(FS * 5):],
    }))
# --- end A09 ---


def _analyse(strip: list, pid: str, fs: float = FS, leads_off: bool = False) -> dict:
    res = _finalise(input_guard.safe_analyze_strip(strip, fs, leads_off=leads_off,
                                         mains_hz=float(state.filter_config.get("mains_hz", 50))))
    eligibility.apply_paced_advisory(res, strip, fs, state.audit_logger)  # A09: off unless PULSEAI_PACED_ADVISORY=1
    if res["category"] == "POSSIBLE_AF":
        res["fhir_report"] = generate_fhir_diagnostic_report(
            patient_id=pid,
            classification=res["classification"],
            confidence=res.get("confidence"),
            explainability_map=None,
            confidence_source=str(res.get("confidence_source", "rule")),
        )
    return res


async def run_inference_cycle():
    """Analyse the latest full strip and broadcast the result."""
    if len(state.ecg_buffer) < BUFFER_SIZE:
        return
    patient = state.active_patient
    pid = patient.patient_id if patient else "pulseai-global"
    # --- A09: tolerant of A04's session structure (state.patient) and today's active_patient ---
    elig = _subject_eligibility(
        eligibility.subject_from_patient(getattr(state, "patient", None) or patient),
        demo_mode=ingestor.active_source == "REPLAY")
    if not elig.ok:
        _publish_live_refusal(elig, pid)
        return
    _refusals.allowed("live")
    res = _analyse(list(state.ecg_buffer), pid, leads_off=state.leads_off)
    eligibility.annotate_result(res, elig)
    state.latest_prediction = res
    if res.get("fhir_report"):
        state.latest_diagnostic = res["fhir_report"]
        state.audit_logger.append("review_flag_generated", {
            "patient_ref": pseudonymous_id(pid),
            "category": res["category"],
            "af_score": res.get("af_score"),
            "algorithm": res["algorithm"],
            "active_viewers": list(state.active_viewers.keys()),
        })

    state.firebase_service.push_prediction_event({
        "patient_ref": pseudonymous_id(pid),
        "category": res["category"],
        "heart_rate_bpm": res.get("heart_rate_bpm"),
        "algorithm": res["algorithm"],
        "timestamp": datetime.now().isoformat(),
    })

    if ingestor.active_source == "REPLAY" and state.replay:
        res["replay_record"] = state.replay["record"]
        state.replay["result"] = res["category"]
    manager.broadcast_from_thread(json.dumps({
        "type": "prediction",
        "patient_id": pid,
        **res,
        "ecg_snapshot": [*state.ecg_buffer][-int(FS * 5):],
    }))
    state.audit_logger.append("prediction_emitted", {
        "patient_ref": pseudonymous_id(pid),
        "category": res["category"],
        "reason": res.get("reason"),
        "algorithm": res["algorithm"],
        "active_viewers": list(state.active_viewers.keys()),
    })

# --- A12 --- analysis metrics and in-flight tracking for /metrics and /ready
_analyse = obs.instrument_analysis(_analyse)
run_inference_cycle = obs.instrument_cycle(run_inference_cycle)
# --- /A12 ---

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    if API_KEY:
        supplied = websocket.query_params.get("api_key") or ""
        if not secrets.compare_digest(supplied.encode(), API_KEY.encode()):
            await websocket.close(code=1008)
            return
    await manager.connect(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(websocket)

@app.get("/health")
@app.get("/api/health")  # the dashboard polls this path
async def health():
    patient = state.active_patient
    prov = rhythm.load_params().get("provenance", {})
    return {
        "status": "ok",
        "version": APP_VERSION,
        "algorithm": rhythm.ALGORITHM_VERSION,
        "algorithm_params_fitted_utc": prov.get("fitted_utc") if isinstance(prov, dict) else None,
        "release": release_integrity.health_block(),  # A08
        "strip_seconds": STRIP_SECONDS,
        "active_source": ingestor.active_source,
        "leads_off": state.leads_off,
        "buffer_samples": len(state.ecg_buffer),
        "active_patient": patient.patient_id if patient else None,
        "filter_config": state.filter_config,
        "realtime_only": REALTIME_ONLY,
        "replay": state.replay,
        "regulatory_status": "research prototype; not CDSCO-licensed, not FDA-cleared, not CE-marked",
    }

@app.post("/api/source")
async def set_source(source: str, x_api_key: Optional[str] = Header(default=None, alias="X-API-Key")):
    """Switch the data source (SIMULATION, MQTT, SERIAL, BLUETOOTH, HTTP, RECORDED_REAL)."""
    _enforce_api_key(x_api_key)
    _stop_replay()
    if REALTIME_ONLY and source.upper() == "SIMULATION":
        raise HTTPException(status_code=403, detail="Realtime-only policy is enabled. SIMULATION source is blocked.")
    ingestor.set_source(source)
    return {"status": "success", "new_source": ingestor.active_source}

@app.post("/api/config/wireless")
async def set_wireless_config(config: WirelessConfig, x_api_key: Optional[str] = Header(default=None, alias="X-API-Key")):
    """Set the IP and Port for the wireless bridge."""
    _enforce_api_key(x_api_key)
    ingestor.socket_remote_host = config.host
    ingestor.socket_remote_port = config.port
    logger.info(f"📶 Wireless config updated: {config.host}:{config.port}")
    return {"status": "success", "config": {"host": config.host, "port": config.port}}

@app.get("/api/config/filters")
async def get_filter_config(x_api_key: Optional[str] = Header(default=None, alias="X-API-Key")):
    _enforce_api_key(x_api_key)
    return {"status": "success", "filter_config": state.filter_config}

@app.post("/api/config/filters")
async def set_filter_config(config: FilterConfig, x_api_key: Optional[str] = Header(default=None, alias="X-API-Key")):
    _enforce_api_key(x_api_key)
    mains = 60 if int(config.mains_hz) == 60 else 50
    state.filter_config = {
        "mains_hz": mains,
        "notch_enabled": bool(config.notch_enabled),
        "hp_enabled": bool(config.hp_enabled),
        "lp_enabled": bool(config.lp_enabled),
        "ma_enabled": bool(config.ma_enabled),
        "median_enabled": bool(config.median_enabled),
        "hampel_enabled": bool(config.hampel_enabled),
        "clip_enabled": bool(config.clip_enabled),
    }
    logger.info(f"🧪 Filter config synchronized: {state.filter_config}")
    return {"status": "success", "filter_config": state.filter_config}

@app.post("/api/simulation/mode")
async def set_simulation_mode(mode: str, x_api_key: Optional[str] = Header(default=None, alias="X-API-Key")):
    """Set the disease simulation mode (0-7)."""
    _enforce_api_key(x_api_key)
    if REALTIME_ONLY:
        raise HTTPException(status_code=403, detail="Realtime-only policy is enabled. Simulation mode is blocked.")
    ingestor.simulation_mode = mode
    # Trigger pristine simulation or live sensor mapping
    if mode == "7":
        ingestor.set_source("SERIAL")
    else:
        ingestor.set_source("SIMULATION")
    
    # Flush buffer + block inference for 2s so stale disease samples don't
    # produce false positives right after switching to Normal / another mode
    state.ecg_buffer.clear()
    state._eval_counter = 0
    state.transition_until = time.time() + 2.0  # 2 second transition grace period
    return {"status": "success", "mode": mode}

@app.post("/api/ingest")
async def ingest_data(value: float, x_api_key: Optional[str] = Header(default=None, alias="X-API-Key")):
    """Manual data entry for 'farhter laptop' or direct connection."""
    _enforce_api_key(x_api_key)
    await ingestor.ingest_http(value)
    return {"status": "data_received"}

@app.post("/api/patient")
async def register_patient(patient: PatientSession, x_api_key: Optional[str] = Header(default=None, alias="X-API-Key")):
    _enforce_api_key(x_api_key)
    state.active_patient = patient
    if ALLOW_PHI_LOGS:
        logger.info(f"Patient registered: {patient.patient_id} — {patient.name}, age {patient.age}")
    else:
        logger.info(f"Patient registered: {patient.patient_id} (PHI-redacted logging)")
    return {"status": "registered", "patient_id": patient.patient_id}

@app.get("/api/ecg")
async def get_ecg(x_api_key: Optional[str] = Header(default=None, alias="X-API-Key")):
    _enforce_api_key(x_api_key)
    return {"data": [*state.ecg_buffer], "leads_off": state.leads_off, "buffer_size": len(state.ecg_buffer)}

@app.get("/api/diagnostic")
async def get_latest_diagnostic(x_api_key: Optional[str] = Header(default=None, alias="X-API-Key")):
    _enforce_api_key(x_api_key)
    if state.latest_diagnostic:
        return state.latest_diagnostic
    if state.latest_prediction:
        return {"status": "monitoring", "last_prediction": state.latest_prediction}
    return {"status": "No data yet — waiting for ECG stream."}

@app.post("/api/predict")
async def predict_ecg_window(payload: dict, x_api_key: Optional[str] = Header(default=None, alias="X-API-Key")):
    """Analyse one strip: {"ecg_window": [...raw samples...], "fs": 500, "leads_off": false}.

    The strip must be at least rhythm.MIN_STRIP_S seconds long; shorter input is
    returned as POOR_RECORDING rather than guessed at.
    """
    _enforce_api_key(x_api_key)
    ecg_window = payload.get("ecg_window") if isinstance(payload, dict) else None
    if not isinstance(ecg_window, list) or len(ecg_window) < 10:
        raise HTTPException(status_code=400, detail="'ecg_window' must be a list of at least 10 samples.")
    try:
        fs = float(payload.get("fs", FS))
        samples = [float(v) for v in ecg_window]
    except (TypeError, ValueError, OverflowError):  # OverflowError: JSON int beyond float range
        raise HTTPException(status_code=400, detail="'ecg_window' and 'fs' must be numeric.")
    if not 100.0 <= fs <= 2000.0:
        raise HTTPException(status_code=400, detail="'fs' must be between 100 and 2000 Hz.")
    if len(samples) > int(fs * 120):
        raise HTTPException(status_code=413, detail="Strips longer than 120 s are not accepted.")
    # --- A09: optional `subject` {"age_years", "implanted_device"}; refusal is not a rhythm result ---
    elig = _subject_eligibility(payload.get("subject"))
    if not elig.ok:
        _refusals.refused(state.audit_logger, elig, path="predict")
        return JSONResponse(status_code=422, content=eligibility.refusal_body(elig))
    pid = str(payload.get("patient_id", "pulseai-api"))
    result = _analyse(samples, pid, fs=fs, leads_off=bool(payload.get("leads_off", False)))
    eligibility.annotate_result(result, elig)
    state.audit_logger.append("api_predict_call", {
        "patient_ref": pseudonymous_id(pid),
        "category": result["category"],
        "reason": result.get("reason"),
        "algorithm": result["algorithm"],
    })
    return result



# --- Offline replay of public recordings (ADR-0002) ---

def _stop_replay() -> None:
    task = state.replay_task
    if task is not None and not task.done():
        task.cancel()
        if state.replay:
            state.replay["status"] = "stopped"
    state.replay_task = None


async def _play_strip(samples: list, speed: float) -> None:
    """Feed one strip into the live callback, paced at `speed` x the recording rate, once."""
    chunk = 50
    try:
        for i in range(0, len(samples), chunk):
            for v in samples[i:i + chunk]:
                on_raw_sample(v)
            await asyncio.sleep(chunk / (FS * speed))
        await asyncio.sleep(0.2)  # let the final strip analysis broadcast first
        if state.replay:
            state.replay["status"] = "finished"
            await manager.broadcast(json.dumps({"type": "replay", **state.replay}))
    except asyncio.CancelledError:
        pass


@app.get("/api/replay")
async def replay_catalogue(x_api_key: Optional[str] = Header(default=None, alias="X-API-Key")):
    """Public recordings available for offline replay, their dataset labels and licence."""
    _enforce_api_key(x_api_key)
    return {"records": replay.catalogue(), "active": state.replay, **replay.pack_info()}


@app.post("/api/replay/start")
async def replay_start(record: str, speed: float = 1.0,
                       x_api_key: Optional[str] = Header(default=None, alias="X-API-Key")):
    """Replay one public recording through the live pipeline, once, at 1-4x speed."""
    _enforce_api_key(x_api_key)
    if not 1.0 <= speed <= replay.MAX_SPEED:
        raise HTTPException(status_code=400, detail=f"'speed' must be between 1 and {replay.MAX_SPEED:g}.")
    found = replay.strip(record)
    if found is None:
        raise HTTPException(status_code=404, detail="Unknown recording. GET /api/replay lists them.")
    rec, samples = found
    _stop_replay()
    ingestor.set_source("REPLAY")  # every device loop goes idle while a recording plays
    on_status_change(True)         # a recording has its leads on; clears any leads-off state
    state.ecg_buffer.clear()
    state._eval_counter = 0
    state.transition_until = 0.0
    state.latest_prediction = None
    state.latest_diagnostic = None
    state.replay = {
        "record": rec["name"], "label": rec["label"], "label_text": rec["label_text"],
        "seconds": rec["seconds"], "speed": speed, "status": "playing", "result": None,
        "started_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    state.audit_logger.append("replay_started", {"record": rec["name"], "speed": speed})
    await manager.broadcast(json.dumps({"type": "replay", **state.replay}))
    state.replay_task = asyncio.create_task(_play_strip(samples, speed))
    return {"status": "playing", **state.replay}


@app.post("/api/firebase/publish-benchmark")
async def publish_benchmark(payload: dict, x_api_key: Optional[str] = Header(default=None, alias="X-API-Key")):
    _enforce_api_key(x_api_key)
    report = payload.get("report") if isinstance(payload, dict) else None
    if not isinstance(report, dict):
        raise HTTPException(status_code=400, detail="'report' object is required.")
    state.firebase_service.push_benchmark_report(report)
    return {"status": "success", "published": True}


@app.get("/api/audit/recent")
async def get_recent_audit(limit: int = 100, x_api_key: Optional[str] = Header(default=None, alias="X-API-Key")):
    _enforce_api_key(x_api_key)
    safe_limit = max(1, min(int(limit), 1000))
    rows = state.audit_logger.recent(safe_limit)
    return {
        "status": "success",
        "count": len(rows),
        "records": rows,
    }

# --- A12 --- request id + access log + metrics middleware, GET /metrics, GET /ready.
# Keep this block AFTER every other app.add_middleware(...) call: the last one added is the
# outermost layer (CONTRACTS C4: A12 outermost, then A01).
def _a12_config_check() -> None:
    """Re-run the production safety checks and make sure the fitted rhythm parameters loaded."""
    _startup_safety_checks()
    if not isinstance(rhythm.load_params().get("provenance"), dict):
        raise RuntimeError("rhythm_params.json missing or unreadable: analysis would use unfitted defaults")


obs.install(app, obs.Context(
    get_state=lambda: state, get_ingestor=lambda: ingestor, get_manager=lambda: manager,
    config_check=_a12_config_check, app_version=APP_VERSION, algorithm_version=rhythm.ALGORITHM_VERSION,
    deployment_env=DEPLOYMENT_ENV, analyse_every_seconds=ANALYSE_EVERY_SECONDS))
# --- /A12 ---

if __name__ == "__main__":
    import uvicorn  # type: ignore
    uvicorn.run(app, host="127.0.0.1", port=8000)
