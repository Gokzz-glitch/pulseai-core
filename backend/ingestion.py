import logging
import asyncio
import sys
import json
import time
import math
import random
import os
import struct
import binascii
from pathlib import Path
import serial # pyre-ignore[21]
import serial.tools.list_ports # pyre-ignore[21]
from typing import Callable, Optional, List, Any
from paho.mqtt import client as mqtt # pyre-ignore[21]
import numpy as np  # type: ignore
from scipy.signal import resample  # type: ignore
from resilience import LinkState, LogEvery, RateLimiter, backoff_delay, env_float  # type: ignore
import frames  # type: ignore  # --- A02 --- frame v2 parser / stream tracker
try:
    import bleak # pyre-ignore[21]
except ImportError:
    bleak = None
try:
    import wfdb  # type: ignore
except Exception:
    wfdb = None


logger = logging.getLogger(__name__)


def _crc16_ccitt(data: bytes, seed: int = 0xFFFF) -> int:
    crc = seed
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def _cobs_decode(data: bytes) -> bytes:
    if not data:
        return b""
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        code = data[i]
        if code == 0:
            raise ValueError("invalid COBS code 0")
        i += 1
        end = i + code - 1
        if end > n:
            raise ValueError("truncated COBS frame")
        out.extend(data[i:end])
        i = end
        if code != 0xFF and i < n:
            out.append(0)
    return bytes(out)

# Free public test brokers. Anything published there is readable and writable by anyone.
PUBLIC_MQTT_BROKERS = {
    "broker.hivemq.com", "test.mosquitto.org", "broker.emqx.io", "mqtt.eclipseprojects.io",
    "public.mqtthq.com", "broker.mqttdashboard.com",
}


# --- A14 device identity hook (CONTRACTS C2). The frame-v2 path calls this before accepting a batch:
#     ok, reason = device_auth_hook(frame, topic=msg.topic)   # frame: dict or object with dev/boot/seq/t0_us/fs/n/adc/mac
def device_auth_hook(frame, topic=None):
    """Verify the per-device MAC, topic binding and rate cap. Returns (ok, reason); see backend/device_auth.py."""
    from device_auth import check_frame
    result = check_frame(frame, topic=topic)
    return result.ok, result.reason


class DataIngestor:
    """
    Unified ingestion engine for PulseAI.
    Subscribes to multiple sources and emits a unified stream of ECG samples.
    """
    def __init__(self, on_data_callback: Callable[[float], None], on_status_callback: Optional[Callable[[bool], None]] = None,
                 on_strip_callback: Optional[Callable[[Any], None]] = None,
                 strip_seconds: float = 30.0, analyse_every_seconds: float = 5.0):
        self._raw_on_data = on_data_callback
        self.on_data = self._stamped_on_data  # A20: remembers when a sample last arrived (stall watchdog)
        self.on_status = on_status_callback # True = leads on, False = leads off
        # --- A02 --- v2 frames: validated, timing-checked strips are handed to on_strip (a frames.TimedStrip).
        self.on_strip = on_strip_callback
        self.frames = frames.FrameReceiver(frames.TimingConfig.from_env(strip_seconds, analyse_every_seconds))
        self.realtime_only = os.getenv("PULSEAI_REALTIME_ONLY", "1").strip().lower() not in ("0", "false", "no")
        default_source = os.getenv("PULSEAI_DEFAULT_SOURCE", "SERIAL").strip().upper() or "SERIAL"
        if self.realtime_only and default_source == "SIMULATION":
            default_source = "SERIAL"
        self.active_source = default_source
        
        # Sources Config. MQTT carries raw ECG, which is health data: the default is a
        # broker on this machine, public brokers are refused, and production needs TLS
        # plus a username (see assert_secure_transport).
        self.mqtt_broker = os.getenv("PULSEAI_MQTT_HOST", "127.0.0.1").strip() or "127.0.0.1"
        self.mqtt_tls = os.getenv("PULSEAI_MQTT_TLS", "0").strip().lower() in ("1", "true", "yes")
        self.mqtt_port = int(os.getenv("PULSEAI_MQTT_PORT", "8883" if self.mqtt_tls else "1883"))
        self.mqtt_username = os.getenv("PULSEAI_MQTT_USERNAME", "").strip()
        self.mqtt_password = os.getenv("PULSEAI_MQTT_PASSWORD", "")
        self.mqtt_ca_file = os.getenv("PULSEAI_MQTT_CA_FILE", "").strip() or None
        self.mqtt_topic = os.getenv("PULSEAI_MQTT_TOPIC", "pulseai/device-01/ecg").strip()
        self.serial_port = "COM4"
        self.serial_baud = 115200
        self.serial_fallback_source = os.getenv("PULSEAI_SERIAL_FALLBACK_SOURCE", "NONE").strip().upper() or "NONE"
        self.mitbih_path = Path(
            os.getenv(
                "PULSEAI_MITBIH_PATH",
                str(Path(__file__).resolve().parents[1] / "mit-bih-arrhythmia-database-1.0.0"),
            )
        )
        
        # Socket Config (Wireless Stream)
        self.socket_remote_host = "192.168.1.10" # IP of the Friend's laptop (Server)
        self.socket_remote_port = 5555
        
        # State
        self.is_running = False
        self._tasks: List[asyncio.Task] = []
        self._mqtt_client: Optional[Any] = None
        self._serial_generation = 0
        self._serial_conn: Optional[serial.Serial] = None
        self.simulation_mode = "1"
        self._serial_missing_since: Optional[float] = None
        self._recorded_samples: list[float] = []
        self._recorded_index = 0
        self._recorded_loaded = False
        self._packet_error_count = 0
        self._serial_count = 0

        # A20 resilience: reconnects back off (exponential, jittered, capped), every link reports its
        # state, and a lost link or dropped samples restart the strip instead of splicing ECG.
        self.reconnect_base_s = env_float("PULSEAI_RECONNECT_BASE_S", 1.0, 0.01, 60.0)
        self.reconnect_cap_s = env_float("PULSEAI_RECONNECT_CAP_S", 30.0, 0.05, 300.0)
        self.reconnect_stable_s = self.reconnect_cap_s  # a link that stayed up this long counts as healthy again
        self.mqtt_max_msgs_per_s = env_float("PULSEAI_MQTT_MAX_MSGS_PER_S", 2000.0, 1.0, 100000.0)
        self.stall_s = env_float("PULSEAI_STALL_S", 2.0, 0.5, 60.0)
        self._last_sample_mono: Optional[float] = None
        self._watchdog_interval = 0.5
        self._stalled = False
        self.on_discontinuity: Optional[Callable[[str], None]] = None
        self.on_frame: Optional[Callable[[], None]] = None  # after each accepted v2 frame (monitoring clock)
        self._links = {"mqtt": LinkState("mqtt"), "serial": LinkState("serial"), "socket": LinkState("socket")}
        self._discontinuity_log = LogEvery(30.0)

    # --- A02 --- frame v2 + legacy single-sample policy -------------------------------------------
    def _legacy_allowed(self, source: str) -> bool:
        """Legacy single-sample input carries no timing evidence. Refused in production unless
        PULSEAI_ALLOW_LEGACY_SAMPLES=1 (contract C2); always counted when refused."""
        if frames.legacy_samples_allowed():
            return True
        self.frames.legacy_refused += 1
        n = self.frames.legacy_refused
        if n == 1 or n % 1000 == 0:
            logger.warning("legacy single-sample input refused in production (source %s, count %d)", source, n)
        return False

    def frame_health(self) -> dict:
        return self.frames.health()

    def handle_mqtt_message(self, topic: str, payload: bytes) -> None:
        """One MQTT message. Runs on the event loop (see _run_mqtt), never on paho's network thread,
        so the stream trackers and the analysis callbacks are single-threaded."""
        if self.active_source != "MQTT":
            return
        if payload[:1] == b"{":
            # A payload that starts like a v2 frame is never read as a legacy sample, valid or not.
            try:
                frame = frames.parse_frame(payload, topic_dev=frames.topic_device(topic))
            except frames.FrameError as exc:
                self.frames.reject(exc.code)
                return
            ok, why = device_auth_hook(frame, topic=topic)   # A14: per-device MAC, topic binding, rate cap
            if not ok:
                self.frames.reject(f"auth:{why}")
                return
            out = self.frames.receive(frame)
            if out.status != "accepted":
                return
            if self.on_frame is not None:
                self.on_frame()
            if out.lo is not None:
                self._update_status(not out.lo)
            if out.strip is not None and self.on_strip is not None:
                self.on_strip(out.strip)
            return
        if not self._legacy_allowed("MQTT"):
            return
        try:
            text = payload.decode().strip()
            if text == "LEADS_OFF":
                self._update_status(False)
            else:
                value = float(text)
                self._update_status(True)
                self.on_data(value)
        except (ValueError, UnicodeDecodeError):
            pass

    def _stamped_on_data(self, value: float) -> None:
        self._last_sample_mono = time.monotonic()
        self._stalled = False
        self._raw_on_data(value)

    async def _run_stall_watchdog(self):
        """No samples for `stall_s` while a device source is active: the strip has a hole in it.

        Legacy single-sample messages carry no timestamp, so a device that drops off Wi-Fi for 10 s
        and resumes would otherwise be joined onto its old samples. Clear and restart instead.
        """
        links = {"MQTT": "mqtt", "SERIAL": "serial", "SOCKET": "socket", "WIRELESS": "socket"}
        while self.is_running:
            await asyncio.sleep(self._watchdog_interval)
            link = links.get(self.active_source)
            last = self._last_sample_mono
            if link and last is not None and not self._stalled and time.monotonic() - last > self.stall_s:
                self._stalled = True
                self._signal_discontinuity(link, f"no_samples_for_{self.stall_s:g}s")

    def link_status(self) -> dict:
        """State of each device link for /health: connected / connecting / backoff, attempts, last error class."""
        active = {"mqtt": self.active_source == "MQTT", "serial": self.active_source == "SERIAL",
                  "socket": self.active_source in ("SOCKET", "WIRELESS")}
        return {name: {**link.snapshot(), "active": active[name]} for name, link in self._links.items()}

    def _signal_discontinuity(self, link: str, reason: str) -> None:
        """Samples were lost or a link dropped: tell the app to start a new strip (never join across a gap)."""
        self._links[link].discontinuities += 1
        if self._discontinuity_log():
            logger.warning("Sample stream discontinuity on %s (%s): the current strip is discarded.", link, reason)
        cb = self.on_discontinuity
        if cb is not None:
            cb(reason)

    def _reconnect_delay(self, failures: int) -> float:
        return backoff_delay(max(0, failures - 1), base=self.reconnect_base_s, cap=self.reconnect_cap_s)

    def mqtt_transport_problems(self) -> List[str]:
        """Reasons the MQTT settings are unsafe for patient data (empty list = acceptable)."""
        host = self.mqtt_broker.lower()
        problems = []
        if host in PUBLIC_MQTT_BROKERS:
            problems.append(f"{self.mqtt_broker} is a public broker: anyone can read or inject ECG samples")
        loopback = host in ("127.0.0.1", "localhost", "::1")
        if not loopback and not self.mqtt_tls:
            problems.append("MQTT to a non-local broker must use TLS (PULSEAI_MQTT_TLS=1)")
        if not loopback and not self.mqtt_username:
            problems.append("MQTT to a non-local broker must authenticate (PULSEAI_MQTT_USERNAME)")
        return problems

    def assert_secure_transport(self) -> None:
        problems = self.mqtt_transport_problems()
        if problems:
            raise RuntimeError("Unsafe MQTT settings: " + "; ".join(problems))

    def _decode_packetized_sample(self, line: str) -> Optional[float]:
        """Decode a binary packet in CB:<hex> format with COBS + CRC16.

        Payload layout after COBS decode: <float32_le><crc16_le>.
        """
        if not line.startswith("CB:"):
            return None

        hex_payload = line[3:].strip()
        if not hex_payload:
            self._packet_error_count += 1
            return None

        try:
            encoded = bytes.fromhex(hex_payload)
            decoded = _cobs_decode(encoded)
            if len(decoded) != 6:
                raise ValueError("unexpected payload length")
            data_part = decoded[:4]
            crc_recv = int.from_bytes(decoded[4:6], "little", signed=False)
            crc_calc = _crc16_ccitt(data_part)
            if crc_recv != crc_calc:
                raise ValueError("crc mismatch")
            return float(struct.unpack("<f", data_part)[0])
        except (ValueError, struct.error, binascii.Error):
            self._packet_error_count += 1
            return None


    def _update_status(self, leads_on: bool):
        cb = self.on_status
        if cb is not None:
            cb(leads_on)

    def set_source(self, source: str):
        """Set the active data source (SIMULATION, MQTT, SERIAL, BLUETOOTH, HTTP, RECORDED_REAL, REPLAY).

        REPLAY is driven from main.py (offline replay of a public recording); no loop here reads it.
        """
        normalized = source.upper()
        if normalized in ("REAL", "REALDATA", "RECORDED", "MITBIH"):
            normalized = "RECORDED_REAL"
        if self.realtime_only and normalized == "SIMULATION":
            logger.warning("⛔ Realtime-only policy is active. Blocking SIMULATION source; forcing SERIAL.")
            normalized = "SERIAL"
        logger.info(f"🔄 Switching data source to: {normalized}")
        if "SERIAL" in (self.active_source, normalized):
            # Invalidate pending port discovery/open even on SERIAL -> other -> SERIAL.
            self._serial_generation += 1
            self._close_serial()
            self._serial_missing_since = None
        self.active_source = normalized

    async def start(self):
        """Initialize all ingestion tasks."""
        self.is_running = True
        
        # Launch Simulation Task
        self._tasks.append(asyncio.create_task(self._run_simulation()))
        
        # Launch MQTT Task
        self._tasks.append(asyncio.create_task(self._run_mqtt()))
        
        # Launch Serial Task
        self._tasks.append(asyncio.create_task(self._run_serial()))
        
        # Launch Socket Task
        self._tasks.append(asyncio.create_task(self._run_socket()))

        # Launch recorded-real playback task
        self._tasks.append(asyncio.create_task(self._run_recorded_real()))

        self._tasks.append(asyncio.create_task(self._run_stall_watchdog()))

    async def stop(self):
        self.is_running = False
        for t in self._tasks:
            t.cancel()
        if self._mqtt_client is not None:
            try:
                self._mqtt_client.loop_stop()  # type: ignore
                self._mqtt_client.disconnect()  # type: ignore
            except Exception:
                pass
        conn = self._serial_conn
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    async def ingest_http(self, value: float):
        """Manual ingestion via HTTP POST."""
        if self.active_source == "HTTP" or self.active_source == "REMOTE":
            if not self._legacy_allowed("HTTP"):   # --- A02 ---
                return
            self.on_data(value)

    def _ensure_recorded_real_loaded(self) -> bool:
        if self._recorded_loaded:
            return len(self._recorded_samples) > 0

        self._recorded_loaded = True
        records_file = self.mitbih_path / "RECORDS"
        if wfdb is None:
            logger.error("wfdb is not installed; cannot load RECORDED_REAL source. Install with `pip install wfdb`.")
            return False
        if not records_file.exists():
            logger.error(f"Missing MIT-BIH RECORDS file at {records_file}")
            return False

        try:
            max_records = max(1, int(os.getenv("PULSEAI_REALDATA_RECORDS", "4")))
        except ValueError:
            max_records = 4
        try:
            max_seconds = max(30, int(os.getenv("PULSEAI_REALDATA_SECONDS", "120")))
        except ValueError:
            max_seconds = 120

        max_samples = 500 * max_seconds
        records = [r.strip() for r in records_file.read_text(encoding="utf-8", errors="ignore").splitlines() if r.strip()]
        selected = records[:max_records]
        stream: list[float] = []

        for rec in selected:
            if len(stream) >= max_samples:
                break
            try:
                rec_path = str(self.mitbih_path / rec)
                sig, fields = wfdb.rdsamp(rec_path, channels=[0])
                if sig is None or len(sig) == 0:
                    continue
                raw = np.asarray(sig[:, 0], dtype=np.float32)
                src_fs = float(fields.get("fs", 360.0))
                if int(round(src_fs)) != 500 and len(raw) > 8:
                    n_out = max(8, int(len(raw) * (500.0 / max(src_fs, 1.0))))
                    raw = resample(raw, n_out).astype(np.float32)
                stream.extend(float(v) for v in raw.tolist())
            except Exception as exc:
                logger.warning(f"Could not load MIT-BIH record {rec}: {exc}")

        if not stream:
            logger.error("RECORDED_REAL source has no usable samples from MIT-BIH.")
            return False

        self._recorded_samples = stream[:max_samples]
        self._recorded_index = 0
        logger.info(
            f"📚 Loaded RECORDED_REAL stream from MIT-BIH: records={len(selected)} samples={len(self._recorded_samples)}"
        )
        return True

    # --- Private Implementation ---

    async def _run_simulation(self):
        """Clinical ECG simulator capable of dynamic disease states."""
        sim_time = 0.0
        freq = 500.0
        dt = 1.0 / freq
        chunk_size = 50
        time_since_last_beat = 0.0
        current_rr = 0.8

        while self.is_running:
            if self.active_source == "SIMULATION":
                mode = self.simulation_mode
                if mode == "0":
                    self._update_status(False)
                else:
                    self._update_status(True)

                for _ in range(chunk_size):
                    v = 0.0
                    if mode == "0":
                        v = random.uniform(-0.02, 0.02)
                        time_since_last_beat += dt  # type: ignore
                    elif mode == "5":
                        v = 2.0 * math.sin(sim_time * 15.0) + 1.2 * math.cos(sim_time * 25.0) + random.uniform(-0.5, 0.5)  # type: ignore
                        time_since_last_beat += dt  # type: ignore
                    else:
                        if mode == "1": hr, target_rr = 75.0, 60.0 / 75.0
                        elif mode == "3": hr, target_rr = 150.0, 60.0 / 150.0
                        elif mode == "4": hr, target_rr = 180.0, 60.0 / 180.0
                        elif mode == "6": hr, target_rr = 40.0, 60.0 / 40.0
                        else: target_rr = current_rr  # AFib

                        if time_since_last_beat >= target_rr:
                            time_since_last_beat = 0.0
                            if mode == "2":
                                current_rr = random.uniform(0.4, 1.2)

                        qrs_pos = time_since_last_beat * freq
                        noise = random.uniform(-0.02, 0.02)

                        if mode == "4":
                            qrs = 2.5 * math.exp(-((qrs_pos - 50.0)**2.0) / 40.0)
                            t_wave = -0.8 * math.exp(-((qrs_pos - 100.0)**2.0) / 20.0)
                            v = qrs + t_wave + noise
                        else:
                            qrs = 1.5 * math.exp(-((qrs_pos - 100.0)**2.0) / 10.0)
                            t_wave = 0.35 * math.exp(-((qrs_pos - 200.0)**2.0) / 200.0)

                            if mode == "3":
                                f_wave = 0.3 * math.sin(sim_time * 80.0)
                                v = qrs + t_wave + f_wave + noise
                            elif mode == "2":
                                v = qrs + t_wave + 0.1 * math.sin(sim_time * 40.0) + noise
                            else:
                                p_wave = 0.15 * math.exp(-((qrs_pos - 50.0)**2.0) / 50.0)
                                v = p_wave + qrs + t_wave + noise

                    self.on_data(v)
                    sim_time += dt
                    
                    # Print live numerical feed on the same terminal line for the "hacker" visual!
                    if int(sim_time * freq) % 15 == 0:
                        sys.stdout.write(f"\r🫀 Live ECG Telemetry [Mode {mode}]: {v:+.5f} mV    ")
                        sys.stdout.flush()

                await asyncio.sleep(chunk_size / freq)
            else:
                await asyncio.sleep(1.0)

    async def _run_mqtt(self):
        """Bridge MQTT data to local stream."""
        link = self._links["mqtt"]
        loop = asyncio.get_running_loop()  # --- A02 --- v2 frames are handled on the event loop
        # callbacks run on the MQTT pump thread (see _mqtt_supervise), not on the event loop
        flood = RateLimiter(self.mqtt_max_msgs_per_s, burst=self.mqtt_max_msgs_per_s)

        def on_connect(client, userdata, flags, rc):
            if rc != 0:  # broker refused us (bad credentials, not authorised): the supervisor backs off
                link.error(f"connack_refused_rc_{rc}")
                logger.warning("MQTT broker refused the connection (CONNACK rc=%s).", rc)
                return
            client.subscribe(self.mqtt_topic)  # type: ignore
            link.to("connected", connected_since=time.monotonic(), retry_in_s=None)
            logger.info(f"✅ Ingestor MQTT Connected: {self.mqtt_topic}")

        def on_message(client, userdata, msg):
            link.messages += 1
            if self.active_source == "MQTT":
                if not flood.allow():
                    # a flood: samples are being dropped, so the strip must not continue across the hole
                    link.dropped_flood += 1
                    self._signal_discontinuity("mqtt", "message_flood_dropped_samples")
                    return
                raw = bytes(msg.payload)
                if raw[:1] == b"{":
                    # --- A02 --- a v2 frame: parsed, authenticated (A14) and timing-checked on the event
                    # loop so the stream trackers stay single-threaded; never read as a legacy sample.
                    try:
                        loop.call_soon_threadsafe(self.handle_mqtt_message, msg.topic, raw)
                    except RuntimeError:
                        pass  # loop already closed (shutdown)
                    return
                if not self._legacy_allowed("MQTT"):   # --- A02 ---
                    return
                try:
                    payload = msg.payload.decode().strip()
                    if payload == "LEADS_OFF":
                        self._update_status(False)
                    else:
                        self._update_status(True)
                        self.on_data(float(payload))
                except Exception:
                    link.bad_messages += 1  # not numeric / not UTF-8: counted, never allowed to kill the network thread

        if self.mqtt_broker.lower() in PUBLIC_MQTT_BROKERS:
            logger.error("MQTT disabled: %s is a public broker. ECG must not travel over it.", self.mqtt_broker)
            return
        try:
            client = mqtt.Client(client_id=f"PulseAI-Ingestor-{random.randint(0,1000)}")  # type: ignore
            client.on_connect = on_connect  # type: ignore
            client.on_message = on_message  # type: ignore
            if self.mqtt_username:
                client.username_pw_set(self.mqtt_username, self.mqtt_password)  # type: ignore
            if self.mqtt_tls:
                client.tls_set(ca_certs=self.mqtt_ca_file)  # type: ignore  # verifies the broker certificate
            self._mqtt_client = client
            await self._mqtt_supervise(client)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"MQTT Ingestion Error: {e}")

    def _mqtt_pump(self, client) -> None:
        """Process MQTT network events on a worker thread until the link breaks or ingestion stops.

        paho's loop_start() reconnects by itself with its own un-jittered delay and no state; driving
        loop() here keeps the reconnect schedule, state reporting and discontinuity handling ours.
        """
        while self.is_running:
            rc = client.loop(timeout=0.5)  # type: ignore
            if rc != 0:
                raise ConnectionError(f"mqtt network loop returned rc={rc}")

    async def _mqtt_supervise(self, client) -> None:
        """Connect, pump, and on any loss back off (exponential, jittered, capped) and reconnect. Never exits on error."""
        link = self._links["mqtt"]
        loud = LogEvery(300.0)
        failures = 0
        while self.is_running:
            link.to("connecting", attempts=failures, retry_in_s=None)
            connected_at: Optional[float] = None
            try:
                await asyncio.to_thread(client.connect, self.mqtt_broker, self.mqtt_port, 60)  # type: ignore
                connected_at = time.monotonic()
                await asyncio.to_thread(self._mqtt_pump, client)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                link.error(exc)
                if failures == 0 or loud():
                    logger.warning("MQTT link down (%s); retrying with backoff (%d consecutive failures).",
                                   type(exc).__name__, failures + 1)
            finally:
                link.connected_since = None
                try:
                    client.disconnect()  # type: ignore
                except Exception:
                    pass
            if not self.is_running:
                break
            if connected_at is not None:
                link.total_reconnects += 1
                self._signal_discontinuity("mqtt", "link_lost")  # samples were missed while the link was down
            stayed_up = connected_at is not None and time.monotonic() - connected_at >= self.reconnect_stable_s
            failures = 0 if stayed_up else failures + 1
            delay = self._reconnect_delay(failures)
            link.to("backoff", attempts=failures, retry_in_s=delay)
            await asyncio.sleep(delay)
        link.to("idle")

    @staticmethod
    def _list_serial_ports() -> List[str]:
        return [p.device for p in serial.tools.list_ports.comports()]

    def _handle_serial_line(self, line: str) -> Optional[float]:
        """One text line from the device: LEADS_OFF, a CB: packet, or a plain number."""
        if line == "LEADS_OFF":
            self._update_status(False)
            return None
        packet_val = self._decode_packetized_sample(line)
        try:
            val = packet_val if packet_val is not None else float(line)
            if not math.isfinite(val):
                raise ValueError("non-finite serial sample")
        except ValueError:
            self._links["serial"].bad_messages += 1
            return None
        self._update_status(True)
        self.on_data(val)
        return val

    def _drain_serial_lines(self, buf: bytearray, max_lines: int = 2000) -> int:
        """Handle every complete line in `buf` (at most `max_lines` per call); the buffer stays bounded."""
        handled = 0
        count = self._serial_count
        while handled < max_lines:
            i = buf.find(b"\n")
            if i < 0:
                break
            raw = bytes(buf[:i])
            del buf[:i + 1]
            handled += 1
            try:
                line = raw.decode("ascii").strip()
            except UnicodeDecodeError:
                self._links["serial"].bad_messages += 1
                continue
            if line and self._legacy_allowed("SERIAL"):  # --- A02 ---
                val = self._handle_serial_line(line)
                if val is not None:
                    count += 1
        self._serial_count = count
        if len(buf) > 512 and b"\n" not in buf:  # 512 bytes without a newline is not a sample line
            del buf[:]
            self._links["serial"].bad_messages += 1
        return handled

    def _close_serial(self) -> None:
        conn, self._serial_conn = self._serial_conn, None
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    async def _run_serial(self):
        """Read from direct USB connection.

        A missing port is polled every 2 s (hot-plug). A port that fails to open (permission denied,
        busy) or breaks mid-stream (unplugged) is closed, the strip is restarted, and the next try
        waits an exponential, jittered, capped time: no tight loop, no log flood, no crash.
        """
        link = self._links["serial"]
        loud = LogEvery(60.0)
        failures = 0
        opened_at: Optional[float] = None
        rxbuf = bytearray()
        self._serial_count = 0
        while self.is_running:
            if self.active_source != "SERIAL":
                if link.state not in ("idle", "disabled"):
                    link.to("idle")
                await asyncio.sleep(0.1)
                continue
            generation = self._serial_generation
            try:
                if not self._serial_conn:
                    ports = await asyncio.to_thread(self._list_serial_ports)
                    if generation != self._serial_generation or not self.is_running or self.active_source != "SERIAL":
                        continue
                    target_port = None

                    # Try preferred port first
                    if self.serial_port in ports:
                        target_port = self.serial_port
                    elif ports:
                        target_port = ports[0]

                    if not target_port:
                        link.to("no_port", retry_in_s=2.0)
                        if self._serial_missing_since is None:
                            self._serial_missing_since = time.time()
                        if (
                            self.realtime_only
                            and self.serial_fallback_source == "RECORDED_REAL"
                            and time.time() - self._serial_missing_since >= 2.0
                            and self.active_source == "SERIAL"
                        ):
                            logger.warning("⚠️ No serial port detected. Optional fallback enabled -> RECORDED_REAL.")
                            self.set_source("RECORDED_REAL")
                        await asyncio.sleep(2)
                        continue

                    link.to("connecting", attempts=failures, retry_in_s=None)
                    opened = await asyncio.to_thread(serial.Serial, target_port, self.serial_baud, timeout=0.1)
                    if generation != self._serial_generation or not self.is_running or self.active_source != "SERIAL":
                        opened.close()
                        continue
                    self._serial_conn = opened
                    self._serial_missing_since = None
                    opened_at = time.monotonic()
                    rxbuf.clear()
                    link.to("connected", connected_since=opened_at, retry_in_s=None)
                    logger.info(f"🔌 Serial connected on {target_port}")

                conn = self._serial_conn
                waiting = conn.in_waiting if conn is not None else 0
                if conn is not None and waiting > 0:
                    # read what is there without blocking, then handle every complete line: one line per
                    # 10 ms tick (the old behaviour) cannot keep up with a 250-500 Hz sensor
                    rxbuf.extend(conn.read(min(waiting, 65536)))
                    link.messages += self._drain_serial_lines(rxbuf)
                    await asyncio.sleep(0)
                    continue
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                link.error(exc)
                if failures == 0 or loud():
                    logger.warning("Serial Ingestion Error: %s (%s)", exc, type(exc).__name__)
                if generation != self._serial_generation:
                    continue
                was_streaming = opened_at is not None and self._serial_conn is not None
                self._close_serial()
                if was_streaming:
                    self._signal_discontinuity("serial", "port_lost")
                    link.total_reconnects += 1
                stayed_up = opened_at is not None and time.monotonic() - opened_at >= self.reconnect_stable_s
                failures = 0 if stayed_up else failures + 1
                opened_at = None
                if self._serial_missing_since is None:
                    self._serial_missing_since = time.time()
                delay = self._reconnect_delay(failures)
                link.to("backoff", attempts=failures, retry_in_s=delay)
                await asyncio.sleep(delay)
                continue
            await asyncio.sleep(0.01)

    async def _run_recorded_real(self):
        """Replay recorded real ECG from MIT-BIH when hardware serial is unavailable."""
        count = 0
        chunk_size = 50
        fs = 500.0
        while self.is_running:
            if self.active_source == "RECORDED_REAL":
                if not self._ensure_recorded_real_loaded():
                    await asyncio.sleep(2.0)
                    continue

                self._update_status(True)
                for _ in range(chunk_size):
                    if not self._recorded_samples:
                        break
                    val = self._recorded_samples[self._recorded_index]
                    self._recorded_index = (self._recorded_index + 1) % len(self._recorded_samples)
                    self.on_data(val)
                    count += 1
                    if count % 200 == 0:
                        sys.stdout.write(f"\r📚 [RECORDED REAL] MIT-BIH Telemetry: {val:+.5f} mV   ")
                        sys.stdout.flush()

                await asyncio.sleep(chunk_size / fs)
            else:
                await asyncio.sleep(1.0)

    async def _run_socket(self):
        """Connect to a remote data stream (Wireless Bridge). Failures and short-lived connections back off."""
        link = self._links["socket"]
        failures = 0
        while self.is_running:
            if self.active_source == "SOCKET" or self.active_source == "WIRELESS":
                connected_at: Optional[float] = None
                try:
                    logger.info(f"📡 Attempting connection to Wireless Bridge at {self.socket_remote_host}:{self.socket_remote_port}...")
                    link.to("connecting", attempts=failures, retry_in_s=None)
                    reader, writer = await asyncio.wait_for(
                        asyncio.open_connection(self.socket_remote_host, self.socket_remote_port), 5.0
                    )
                    connected_at = time.monotonic()
                    link.to("connected", connected_since=connected_at, retry_in_s=None)
                    logger.info(f"🤝 Wireless connection established with {self.socket_remote_host}")

                    try:
                        while self.is_running and self.active_source in ["SOCKET", "WIRELESS"]:
                            # a silent half-open peer must not hang this task forever
                            data = await asyncio.wait_for(reader.readline(), 10.0)
                            if not data:
                                break
                            line = data.decode().strip()
                            if line and self._legacy_allowed("SOCKET"):  # --- A02 ---
                                if line == "LEADS_OFF":
                                    self._update_status(False)
                                else:
                                    try:
                                        val = float(line)
                                        self._update_status(True)
                                        self.on_data(val)
                                    except ValueError:
                                        link.bad_messages += 1
                    finally:
                        writer.close()
                        try:
                            await asyncio.wait_for(writer.wait_closed(), 2.0)
                        except Exception:
                            pass
                    logger.info("👋 Wireless connection closed.")
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    link.error(e)
                    logger.warning(f"Socket Connection Error: {type(e).__name__}: {e}.")
                if self.active_source in ("SOCKET", "WIRELESS") and self.is_running:
                    if connected_at is not None:
                        link.total_reconnects += 1
                        self._signal_discontinuity("socket", "link_lost")
                    stayed_up = connected_at is not None and time.monotonic() - connected_at >= self.reconnect_stable_s
                    failures = 0 if stayed_up else failures + 1
                    delay = self._reconnect_delay(failures)
                    link.to("backoff", attempts=failures, retry_in_s=delay)
                    await asyncio.sleep(delay)
            else:
                if link.state != "idle":
                    link.to("idle", retry_in_s=None)
                await asyncio.sleep(1.0)

    async def _run_bluetooth(self):
        """Placeholder for BLE ingestion (requires bleak)."""
        # FUTURE: Implement scanning and characteristic reading
        pass
