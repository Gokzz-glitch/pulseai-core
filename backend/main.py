import logging
import json
import os
import asyncio
import time
from datetime import datetime, timezone
import collections
import secrets
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Header, Depends, Request  # type: ignore
from pydantic import BaseModel  # type: ignore
from signal_processing import FS  # type: ignore

# A blank line in an env file ("PULSEAI_RHYTHM_PARAMS=", as in .env.example) means "not set". rhythm.py and replay.py
# read these two paths at import and would take "" as the current directory; rhythm.py is frozen, so drop them here.
for _blank in ("PULSEAI_RHYTHM_PARAMS", "PULSEAI_REPLAY_PACK"):
    if _blank in os.environ and not os.environ[_blank].strip():
        del os.environ[_blank]
import rhythm  # type: ignore  # noqa: E402
import input_guard  # type: ignore  # A07: never-raise entry point to the frozen screen
import replay  # type: ignore
import eligibility  # type: ignore  # --- A09 ---
import frames  # type: ignore  # --- A02 --- frame-v2 timing (GAP-04)
from fhir_generator import generate_fhir_diagnostic_report  # type: ignore
from fastapi.middleware.cors import CORSMiddleware  # type: ignore
from fastapi.responses import JSONResponse  # type: ignore  # --- A09 ---
from typing import List, Optional, Dict
from ingestion import DataIngestor  # type: ignore
from firebase_service import FirebaseService  # type: ignore
from audit_log import AuditLogger, pseudonymous_id, stable_client_id  # type: ignore
import release as release_integrity  # type: ignore  # A08: release manifest check
from resilience import (AnalysisBusy, AnalysisGate, AnalysisTimeout, LoopLagMonitor, RateLimiter,  # type: ignore
                        StripBuffer, close_quietly, env_float, env_int, send_text_guarded)
import privacy  # type: ignore  # --- A04: notice, consent, patient session, erasure, retention
import auth  # type: ignore  # --- A01 ---
import http_limits  # type: ignore  # --- A01 ---

# --- A12 --- JSON logs with redaction (replaces logging.basicConfig); PULSEAI_LOG_LEVEL / PULSEAI_LOG_FORMAT
import observability as obs  # type: ignore
obs.configure_logging()
# --- /A12 ---
logger = logging.getLogger(__name__)

APP_VERSION = "3.0.0"
# --- A01: every HTTP route goes through auth.enforce_policy (role table in auth.ROUTE_POLICY) ---
app = FastAPI(title="PulseAI single-lead rhythm review (research prototype)", version=APP_VERSION,
              dependencies=[Depends(auth.enforce_policy)], **auth.fastapi_kwargs())

# --- A01: authentication service, security headers and request-body cap ---
# Added before CORS so it sits inside it: a 413/401 still carries CORS headers the dashboard can read.
app.state.auth = auth.AuthService(auth.AuthConfig.from_env())
app.add_middleware(http_limits.HttpLimitsMiddleware)
app.include_router(auth.router)
# --- end A01 ---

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

REALTIME_ONLY = os.getenv("PULSEAI_REALTIME_ONLY", "1").strip().lower() not in ("0", "false", "no")
if REALTIME_ONLY:
    logger.info("🛡️ Realtime-only policy enabled: synthetic simulation is blocked by default.")

# --- A01: authentication mode (details: docs/security/authn-authz.md) ---
API_KEY = app.state.auth.config.api_key  # kept for older code that reads main.API_KEY; enforcement is in auth.py
if app.state.auth.config.enabled:
    logger.info("🔐 %s", auth.describe_mode(app.state.auth.config))
else:
    logger.warning("⚠️ %s. Set PULSEAI_API_KEY or PULSEAI_USERS_FILE to protect the API.",
                   auth.describe_mode(app.state.auth.config))

# Rhythm is analysed on whole strips (rhythm.py). 30 s matches the median CinC 2017
# recording the AF screen was evaluated on; never less than rhythm.MIN_STRIP_S.
MAX_STRIP_SECONDS = 120.0  # same ceiling as /api/predict; bounds the live ring buffer whatever the env says
STRIP_SECONDS = max(rhythm.MIN_STRIP_S, min(MAX_STRIP_SECONDS, float(os.getenv("PULSEAI_STRIP_SECONDS", "30"))))
ANALYSE_EVERY_SECONDS = max(1.0, float(os.getenv("PULSEAI_ANALYSE_EVERY_SECONDS", "5")))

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
        self.ecg_buffer = StripBuffer(maxlen=BUFFER_SIZE)  # bounded; counts clears (see resilience.StripBuffer)
        self._eval_counter = 0
        self.latest_prediction: Optional[dict] = None
        self.latest_diagnostic: Optional[dict] = None
        self.leads_off: bool = False
        self.session_gen = 0  # bumped whenever session data is cleared; in-flight analyses compare it (R1)
        self.active_patient: Optional[privacy.PatientSession] = None  # A04: has age_years / implanted_device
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
        
        # Firebase is off unless FIREBASE_KEY_PATH and FIREBASE_DB_URL are both set. It only
        # publishes consented summaries; the backend reads nothing from it.
        self.firebase_service = FirebaseService(
            key_path=os.getenv("FIREBASE_KEY_PATH", "").strip(),
            db_url=os.getenv("FIREBASE_DB_URL", "").strip(),
        )

state = State()
obs.instrument_audit(state.audit_logger)  # --- A12 --- counts audit append failures for /metrics and /ready
app.state.auth.audit = lambda event, payload: state.audit_logger.append(event, payload)  # --- A01 ---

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
        _schedule_inference()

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
def on_discontinuity(reason: str):
    """A device link dropped or samples were discarded: ECG before and after must never be joined."""
    state.ecg_buffer.clear()
    state._eval_counter = 0
    state.latest_prediction = None
    state.latest_diagnostic = None
    ingestor.frames.restart_strip()
    logger.debug("Sample stream discontinuity (%s): strip restarted.", reason)  # the ingestor logs it, rate-limited



# --- A02 --- frame-v2 strips arrive here already timing-checked (frames.py), on the event loop.
def on_timed_strip(timed) -> None:
    try:
        task = asyncio.get_running_loop().create_task(run_inference_cycle(timed, queued_epoch=state.ecg_buffer.epoch))
    except RuntimeError:
        logger.error("timed strip dropped: no running event loop")
        return
    _inference_tasks.add(task)  # strong reference (A20); the done-callback releases it
    task.add_done_callback(_inference_tasks.discard)


ingestor = DataIngestor(on_data_callback=on_raw_sample, on_status_callback=on_status_change,
                        on_strip_callback=on_timed_strip, strip_seconds=STRIP_SECONDS,
                        analyse_every_seconds=ANALYSE_EVERY_SECONDS)
ingestor.on_discontinuity = on_discontinuity
ingestor.on_frame = obs.note_frame  # A12: v2 frames never pass on_raw_sample, and they are ECG arriving too

# --- A20: analysis runs off the event loop, bounded; live cycles never pile up ---
analysis_gate = AnalysisGate.from_env()
lag_monitor = LoopLagMonitor()
live_counters = {"live_skipped_busy": 0, "live_skipped_overlap": 0, "stale_discarded": 0}
_inference_tasks: set = set()  # strong references: the event loop keeps only weak ones to tasks


def _spawn_inference() -> None:
    if _inference_tasks:  # a cycle is still running; the next one starts from a newer buffer
        live_counters["live_skipped_overlap"] += 1
        return
    task = asyncio.get_running_loop().create_task(run_inference_cycle())
    _inference_tasks.add(task)
    task.add_done_callback(_inference_tasks.discard)


def _schedule_inference() -> None:
    """Start an analysis cycle from the event loop or from a device thread.

    paho's MQTT network thread has no running loop: the old `asyncio.create_task` raised there
    and the exception was swallowed, so MQTT-fed strips were never analysed.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        loop = manager._loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(_spawn_inference)
        return
    _spawn_inference()


# WebSocket manager
class ConnectionManager:
    def __init__(self):
        self.active_connections: List[WebSocket] = []
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        # A20: client cap, per-send timeout, inbound size cap; counters are shown in /health
        self.max_clients = env_int("PULSEAI_MAX_WS_CLIENTS", 20, 1, 1000)
        self.send_timeout_s = env_float("PULSEAI_WS_SEND_TIMEOUT_S", 2.0, 0.05, 60.0)
        self.max_message_bytes = env_int("PULSEAI_WS_MAX_MESSAGE_BYTES", 1024, 16, 1 << 20)
        self.counters = {"rejected_over_cap": 0, "evicted_slow": 0, "evicted_error": 0,
                         "inbound_oversize": 0, "inbound_flood": 0}

    def set_loop(self, loop: asyncio.AbstractEventLoop):
        self._loop = loop

    async def connect(self, websocket: WebSocket, accept: bool = True) -> bool:
        """Accept (unless the auth handshake already did, A01) and send the snapshot.
        False = refused (over the client cap) or evicted at once (A20)."""
        if accept:
            await websocket.accept()
        if len(self.active_connections) >= self.max_clients:
            self.counters["rejected_over_cap"] += 1
            logger.warning("WebSocket refused: %d clients already connected (cap %d).",
                           len(self.active_connections), self.max_clients)
            await close_quietly(websocket, 1013)  # 1013 = try again later
            return False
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
        reason = await send_text_guarded(websocket, json.dumps(initial_state), self.send_timeout_s)
        if reason:
            await self._evict(websocket, reason)
            return False
        return True

    def disconnect(self, websocket: WebSocket):
        """Idempotent: safe to call from the endpoint, from an eviction and from error paths."""
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)
        viewer_id = getattr(websocket.state, "viewer_id", None)
        if viewer_id:
            websocket.state.viewer_id = None
            state.active_viewers.pop(str(viewer_id), None)
            state.audit_logger.append("viewer_disconnected", {"viewer_id": str(viewer_id)})

    async def _evict(self, websocket: WebSocket, reason: str):
        self.counters["evicted_" + reason] += 1  # reason is "slow" or "error"
        logger.warning("WebSocket client evicted (%s). Active: %d", reason, len(self.active_connections) - 1)
        self.disconnect(websocket)
        await close_quietly(websocket, 1013 if reason == "slow" else 1011)

    async def broadcast(self, message: str):
        """Send to every client at once; one slow or dead client cannot delay the others or stall the loop."""
        clients = list(self.active_connections)
        if not clients:
            return
        reasons = await asyncio.gather(*(send_text_guarded(ws, message, self.send_timeout_s) for ws in clients))
        for ws, reason in zip(clients, reasons):
            if reason:
                await self._evict(ws, reason)

    async def serve(self, websocket: WebSocket, session=None):
        """Read and discard client messages (the stream is server to client) under a size and rate cap (A20),
        with token expiry and renewal handled by auth.ws_pump (A01). Always cleans up."""
        limiter = RateLimiter(rate_per_s=5.0, burst=20.0)

        def guard(msg: dict) -> Optional[int]:
            payload = msg.get("text")
            size = len(payload.encode("utf-8", "ignore")) if payload is not None else len(msg.get("bytes") or b"")
            if size > self.max_message_bytes:
                self.counters["inbound_oversize"] += 1
                return 1009  # message too big
            if not limiter.allow():
                self.counters["inbound_flood"] += 1
                return 1008  # policy violation
            return None

        try:
            await auth.ws_pump(websocket, session, guard=guard)
        except (WebSocketDisconnect, RuntimeError):
            pass
        except Exception as exc:
            logger.warning("WebSocket receive loop ended on error: %s", type(exc).__name__)
        finally:
            self.disconnect(websocket)

    def stats(self) -> dict:
        return {"clients": len(self.active_connections), "max_clients": self.max_clients,
                "send_timeout_s": self.send_timeout_s, "max_message_bytes": self.max_message_bytes,
                **self.counters}

    def broadcast_from_thread(self, message: str):
        loop = self._loop
        if loop is not None and loop.is_running():
            asyncio.run_coroutine_threadsafe(self.broadcast(message), loop)

manager = ConnectionManager()


def _enforce_api_key(x_api_key: Optional[str]) -> None:
    """Deprecated no-op, kept so endpoints written against the old shared-key check still run.

    Authentication and the role check now happen for every route in auth.enforce_policy
    (application-level dependency); a route missing from auth.ROUTE_POLICY needs admin.
    """
    return None


def _startup_safety_checks() -> None:
    """Fail fast on unsafe production settings."""
    if DEPLOYMENT_ENV == "production":
        problems = auth.production_problems(app.state.auth.config, app.state.auth.users, allow_origins)  # --- A01 ---
        if problems:
            raise RuntimeError("Unsafe production configuration: " + " | ".join(problems))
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
    out.setdefault("timing_verified", False)  # --- A02 --- only device frames v2 set this True (frames.apply_timing)
    return out


@app.on_event("startup")
async def startup_event():
    manager.set_loop(asyncio.get_running_loop())
    lag_monitor.start()
    _startup_safety_checks()  # outside the try: unsafe production settings must stop startup
    release_integrity.startup_check(DEPLOYMENT_ENV)  # A08: production refuses a missing or mismatched manifest
    problems = ingestor.mqtt_transport_problems()
    if problems and ingestor.active_source == "MQTT":
        logger.warning("MQTT settings unsafe for patient data: %s", "; ".join(problems))
    for warning in privacy_service.startup_warnings():  # A04
        logger.warning("Privacy: %s", warning)
    privacy_service.start()  # A04: session TTL + consent-ledger retention sweep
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
    await privacy_service.stop()  # A04
    await ingestor.stop()
    state.firebase_service.stop()
    await lag_monitor.stop()
    analysis_gate.shutdown()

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


def _analyse(strip: list, pid: str, fs: float = FS, leads_off: bool = False,
             reject_reason: Optional[str] = None) -> dict:
    res = _finalise(input_guard.safe_analyze_strip(strip, fs, leads_off=leads_off,
                                         mains_hz=float(state.filter_config.get("mains_hz", 50))))
    if reject_reason and res["category"] == "POOR_RECORDING":
        # A strip that broke the timing rule arrives without samples. Name the cause here, where the metrics
        # count it: "shorter than 10 s" would hide lost frames from the alert that watches for them.
        res["reason"] = reject_reason
    if res["category"] == "POSSIBLE_AF":
        res["fhir_report"] = generate_fhir_diagnostic_report(
            patient_id=pid,
            classification=res["classification"],
            confidence=res.get("confidence"),
            explainability_map=None,
            confidence_source=str(res.get("confidence_source", "rule")),
        )
    return res


async def run_inference_cycle(timed=None, *, queued_epoch=None):
    """Analyse the latest full strip and broadcast the result.

    `timed` (--- A02 ---): a frames.TimedStrip from device frames v2. It carries its own sample rate
    and timing verdict; a strip that broke the timing rule has no samples and comes out as
    POOR_RECORDING with the timing reason. Every gate added to this function covers both paths.
    """
    # A timed strip may have waited in the event loop across a source or session change.
    if queued_epoch is not None and queued_epoch != state.ecg_buffer.epoch:
        live_counters["stale_discarded"] += 1
        return
    if timed is None and len(state.ecg_buffer) < BUFFER_SIZE:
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
    epoch = state.ecg_buffer.epoch
    gen = state.session_gen
    try:
        # A20: CPU-bound analysis runs in a bounded worker thread, not on the event loop. The live
        # stream may use the slot that REST calls cannot (reserved=True).
        if timed is None:
            res = await analysis_gate.run(_analyse, list(state.ecg_buffer), pid, leads_off=state.leads_off,
                                          reserved=True)
        else:  # --- A02 --- device frames v2: the strip and its sample rate come from the frames
            res = await analysis_gate.run(_analyse, timed.samples, pid, fs=timed.fs, reserved=True,
                                          reject_reason=timed.reason)
    except (AnalysisBusy, AnalysisTimeout) as exc:
        live_counters["live_skipped_busy"] += 1
        logger.warning("Live analysis cycle skipped (%s); the next cycle uses a newer strip.", exc)
        return
    if state.ecg_buffer.epoch != epoch:
        # the strip was cleared (leads off, mode switch, replay start, link loss) while analysing:
        # this result describes ECG that is no longer the current strip, so it is not published
        live_counters["stale_discarded"] += 1
        return
    if state.session_gen != gen:  # R1: session ended / was erased / replaced while a timed strip was analysing
        live_counters["stale_discarded"] += 1
        return
    frames.apply_timing(res, timed)  # --- A02 ---
    eligibility.annotate_result(res, elig)  # A09 (after A20's gated analysis)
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

    privacy_service.cloud_publisher(state.firebase_service.push_prediction_event)({  # A04: consent + acknowledgement gate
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
        "ecg_snapshot": ([*state.ecg_buffer][-int(FS * 5):] if timed is None
                         else timed.samples[-int(timed.fs * 5):]),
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
    # --- A01: first message must be {"type":"auth","token":...} (close 4401 otherwise); no secret in the URL ---
    session = await auth.ws_handshake(websocket)
    if session is None:
        obs.WS_CONNECTIONS.inc(outcome="rejected")  # A12: the socket was accepted first, only to send the close code
        return
    if not await manager.connect(websocket, accept=False):  # A20: over the client cap or evicted while sending the snapshot
        obs.WS_CONNECTIONS.inc(outcome="rejected")
        return
    obs.WS_CONNECTIONS.inc(outcome="accepted")
    await manager.serve(websocket, session)

@app.get("/health")
@app.get("/api/health")  # the dashboard polls this path
async def health(request: Request):
    patient = state.active_patient
    prov = rhythm.load_params().get("provenance", {})
    return auth.shape_health(request, {  # --- A01: open route; anonymous callers get a minimal body
        "status": "ok",
        "version": APP_VERSION,
        "algorithm": rhythm.ALGORITHM_VERSION,
        "algorithm_params_fitted_utc": prov.get("fitted_utc") if isinstance(prov, dict) else None,
        "release": release_integrity.health_block(),  # A08
        "strip_seconds": STRIP_SECONDS,
        "active_source": ingestor.active_source,
        "leads_off": state.leads_off,
        "buffer_samples": len(state.ecg_buffer),
        "timing_verified": (state.latest_prediction or {}).get("timing_verified"),  # --- A02 --- None until a result exists
        "frames": ingestor.frame_health(),                                          # --- A02 ---
        "active_patient": patient.patient_id if patient else None,
        "filter_config": state.filter_config,
        "realtime_only": REALTIME_ONLY,
        "replay": state.replay,
        "resilience": {  # A20
            "analysis": {**analysis_gate.stats(), **live_counters},
            "websocket": manager.stats(),
            "event_loop_lag": lag_monitor.snapshot(),
            "links": ingestor.link_status(),
        },
        "regulatory_status": "research prototype; not CDSCO-licensed, not FDA-cleared, not CE-marked",
    })

@app.post("/api/source")
async def set_source(source: str, x_api_key: Optional[str] = Header(default=None, alias="X-API-Key")):
    """Switch the data source (SIMULATION, MQTT, SERIAL, BLUETOOTH, HTTP, RECORDED_REAL)."""
    _enforce_api_key(x_api_key)
    _stop_replay()
    if REALTIME_ONLY and source.upper() == "SIMULATION":
        raise HTTPException(status_code=403, detail="Realtime-only policy is enabled. SIMULATION source is blocked.")
    ingestor.set_source(source)
    # R1: samples (and a replay's result) from the previous source must not join the next source's strip
    state.ecg_buffer.clear()
    state._eval_counter = 0
    ingestor.frames.restart_strip()
    state.latest_prediction = None
    state.latest_diagnostic = None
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

# --- A04: notice, consent ledger, patient session, erasure (backend/privacy.py) ---
def _clear_session_data() -> None:
    """Drop everything derived from the person's ECG: buffer, latest results, strip counter."""
    state.ecg_buffer.clear()
    state._eval_counter = 0
    state.latest_prediction = None
    state.latest_diagnostic = None
    state.session_gen += 1
    ingestor.frames.restart_strip()  # frame-v2 samples of the previous person (R1: were never dropped)


def _on_session_start(session: "privacy.PatientSession") -> None:
    state.active_patient = session
    if ingestor.active_source != "REPLAY":  # a replay streams a public recording; leave it alone
        _clear_session_data()  # never join one person's ECG to the next person's strip


def _on_session_end(reason: str) -> None:
    state.active_patient = None
    _clear_session_data()
    if reason != "replaced":
        manager.broadcast_from_thread(json.dumps({"type": "session_ended", "reason": reason}))


def _operator_guard(x_api_key: Optional[str] = Header(default=None, alias="X-API-Key")) -> None:
    _enforce_api_key(x_api_key)


privacy_service = privacy.PrivacyService.from_env(
    audit=state.audit_logger,
    on_session_start=_on_session_start,
    on_session_end=_on_session_end,
    is_production=lambda: DEPLOYMENT_ENV == "production",
)
# admin_guard is the operator guard until auth.py supplies roles (POST /api/privacy/erase is admin-only in CONTRACTS C1).
app.include_router(privacy.make_router(lambda: privacy_service, _operator_guard, _operator_guard))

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

def _predict_consent(consent_id) -> Optional[str]:
    """Pseudonymous reference of the consent that covers this strip; 403 when there has to be one and is not."""
    try:
        return privacy_service.verify_screening_consent(consent_id)
    except privacy.PrivacyError as exc:
        state.audit_logger.append("analysis_refused", {"reason": exc.code, "code": exc.code, "path": "predict"})
        raise HTTPException(status_code=exc.status, detail=exc.code)


@app.post("/api/predict")
async def predict_ecg_window(payload: dict, x_api_key: Optional[str] = Header(default=None, alias="X-API-Key")):
    """Analyse one strip: {"ecg_window": [...raw samples...], "fs": 500, "leads_off": false, "consent_id": "c_..."}.

    The strip must be at least rhythm.MIN_STRIP_S seconds long; shorter input is
    returned as POOR_RECORDING rather than guessed at. `consent_id` is required in production and
    follows the same rule as a patient session (403 consent_required).
    """
    _enforce_api_key(x_api_key)
    consent_id = payload.get("consent_id") if isinstance(payload, dict) else None
    subject_ref = _predict_consent(consent_id)  # before any sample is read
    ecg_window = payload.get("ecg_window") if isinstance(payload, dict) else None
    if not isinstance(ecg_window, list) or len(ecg_window) < 10:
        raise HTTPException(status_code=400, detail="'ecg_window' must be a list of at least 10 samples.")
    if len(ecg_window) > app.state.auth.config.max_predict_samples:  # --- A01: cap before any conversion work
        raise HTTPException(status_code=413, detail="Too many samples in 'ecg_window'.")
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
    try:
        result = await analysis_gate.run(_analyse, samples, pid, fs=fs, leads_off=bool(payload.get("leads_off", False)))
    except AnalysisBusy as exc:
        raise HTTPException(status_code=503, detail="analysis_busy", headers={"Retry-After": str(exc.retry_after_s)})
    except AnalysisTimeout as exc:
        raise HTTPException(status_code=503, detail="analysis_timeout", headers={"Retry-After": str(exc.retry_after_s)})
    if subject_ref is not None:
        _predict_consent(consent_id)  # withdrawn or erased while the strip was being analysed: drop the result
    eligibility.annotate_result(result, elig)  # A09
    state.audit_logger.append("api_predict_call", {
        "patient_ref": pseudonymous_id(pid),
        "category": result["category"],
        "reason": result.get("reason"),
        "algorithm": result["algorithm"],
        "consent_verified": subject_ref is not None,
        **({"subject_ref": subject_ref} if subject_ref else {}),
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
        if _inference_tasks:  # A20: analysis runs in a worker thread now; wait for it before "finished"
            await asyncio.wait(set(_inference_tasks), timeout=5.0)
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


# /metrics is PUBLIC at the auth layer (a Prometheus scraper has no user token); observability.metrics_allowed
# lets in an admin principal, a PULSEAI_METRICS_TOKEN bearer, or a direct loopback caller.
obs.set_admin_checker(lambda req: getattr(getattr(req.state, "principal", None), "role", None) == "admin")
obs.install(app, obs.Context(
    get_state=lambda: state, get_ingestor=lambda: ingestor, get_manager=lambda: manager,
    config_check=_a12_config_check, app_version=APP_VERSION, algorithm_version=rhythm.ALGORITHM_VERSION,
    deployment_env=DEPLOYMENT_ENV, analyse_every_seconds=ANALYSE_EVERY_SECONDS))
# --- /A12 ---

if __name__ == "__main__":
    import uvicorn  # type: ignore
    uvicorn.run(app, host="127.0.0.1", port=8000)
