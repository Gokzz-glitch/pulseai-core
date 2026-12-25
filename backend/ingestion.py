import logging
import asyncio
from device_config import Bench
from capture_reliability import UsbCapture
from signal_processing import FS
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


class DataIngestor:
    """
    Unified ingestion engine for PulseAI.
    Subscribes to multiple sources and emits a unified stream of ECG samples.
    """
    def __init__(self, on_data_callback: Callable[[float], None], on_status_callback: Optional[Callable[[bool], None]] = None):
        self.on_data = on_data_callback
        self.on_status = on_status_callback # True = leads on, False = leads off
        self.realtime_only = os.getenv("PULSEAI_REALTIME_ONLY", "1").strip().lower() not in ("0", "false", "no")
        default_source = os.getenv("PULSEAI_DEFAULT_SOURCE", "").strip().upper()
        self.bench = Bench.load()
        self.active_source = "IDLE"
        self.production = os.getenv("PULSEAI_DEPLOYMENT_ENV", "").strip().lower() == "production"
        # Sources Config. MQTT carries raw ECG, which is health data: the default is a
        # broker on this machine, public brokers are refused, and production needs TLS
        # plus a username (see assert_secure_transport).
        self.mqtt_broker = os.getenv("PULSEAI_MQTT_HOST", "127.0.0.1").strip() or "127.0.0.1"
        self.mqtt_tls = os.getenv("PULSEAI_MQTT_TLS", "0").strip().lower() in ("1", "true", "yes")
        self.mqtt_port = int(os.getenv("PULSEAI_MQTT_PORT", "8883" if self.mqtt_tls else "1883"))
        self.mqtt_username = os.getenv("PULSEAI_MQTT_USERNAME", "").strip()
        self.mqtt_password = os.getenv("PULSEAI_MQTT_PASSWORD", "")
        self.mqtt_ca_file = os.getenv("PULSEAI_MQTT_CA_FILE", "").strip() or None
        self.mqtt_topic = os.getenv("PULSEAI_MQTT_TOPIC", "").strip()
        if any(ch in self.mqtt_topic for ch in ("+", "#", "\x00")):
            raise ValueError("MQTT requires one explicit device topic")
        if self.mqtt_topic and not os.getenv("PULSEAI_MQTT_HOST", "").strip():
            raise ValueError("Configure PULSEAI_MQTT_HOST for the device topic")
        if self.bench.port or self.bench.host or self.mqtt_topic:
            if self.bench.rate != FS:
                raise ValueError(f"Declare PULSEAI_DEVICE_HZ={FS} for the current live analysis protocol")
        self.mitbih_path = Path(
            os.getenv(
                "PULSEAI_MITBIH_PATH",
                str(Path(__file__).resolve().parents[1] / "mit-bih-arrhythmia-database-1.0.0"),
            )
        )
        
        self.socket_remote_host = self.bench.host
        self.socket_remote_port = self.bench.bridge_port

        # State
        self.is_running = False
        self._tasks: List[asyncio.Task] = []
        self._mqtt_client: Optional[Any] = None
        self._serial_conn: Optional[serial.Serial] = None
        self.simulation_mode = "1"
        self.on_usb = None
        self.usb_state = "inactive"
        self._usb_epoch = 0
        self._usb_capture = UsbCapture() if self.production and self.bench.port else None
        if self._usb_capture and self.bench.baud < 230400:
            raise ValueError("Production USB framing at 500 Hz requires at least 230400 baud")
        self._recorded_samples: list[float] = []
        self._recorded_index = 0
        self._recorded_loaded = False
        self._packet_error_count = 0
        if default_source:
            self.set_source(default_source)
        elif self.bench.port:
            self.set_source("SERIAL")

    def available_sources(self):
        sources = ["IDLE", "HTTP", "RECORDED_REAL"]
        if not self.realtime_only and not self.production:
            sources.append("SIMULATION")
        if self.bench.port:
            sources.append("SERIAL")
        if self.mqtt_topic and not self.mqtt_transport_problems():
            sources.append("MQTT")
        if self.bench.host and not self.production:
            sources.extend(["SOCKET", "WIRELESS"])
        return sources

    def _usb_change(self, status):
        if self._usb_capture and status in ("disconnected", "inactive", "silent", "waiting"):
            self._usb_capture.invalidate()
        if self.usb_state != status:
            self.usb_state = status
            if self.on_usb is not None:
                self.on_usb(status)

    def _accept_device_line(self, raw: bytes, *, usb=False):
        if usb and self._usb_capture:
            raw, gap = self._usb_capture.receive(raw, int(time.monotonic() * 1000))
            if raw is None:
                return
            if gap:
                # Clear the existing inference and display window before the new strip.
                self._usb_change("gap")
        if not raw or len(raw) > 128:
            return
        try:
            line = raw.decode("ascii").strip()
            if line == "LEADS_OFF":
                if usb:
                    self._usb_change("leads_off")
                self._update_status(False)
                return True
            value = self._decode_packetized_sample(line) if line.startswith("CB:") else float(line)
            if value is None or not math.isfinite(value):
                return
        except (UnicodeError, ValueError, OverflowError):
            return
        if usb:
            self._usb_change("streaming")
        self._update_status(True)
        self.on_data(value)
        return True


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
        if self.production and self.mqtt_topic and not (self.mqtt_tls and self.mqtt_username and self.mqtt_password):
            problems.append("Configured production MQTT requires TLS and credentials")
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
        if normalized == "REMOTE":
            normalized = "HTTP"
        if normalized != "REPLAY" and normalized not in self.available_sources():
            raise ValueError("Source unavailable. Check the local device profile.")
        logger.info(f"🔄 Switching data source to: {normalized}")
        previous = self.active_source
        self.active_source = normalized
        if "SERIAL" in (previous, normalized):
            self._usb_epoch += 1
            self._usb_change("waiting" if normalized == "SERIAL" else "inactive")

    async def start(self):
        """Initialize all ingestion tasks."""
        self._tasks.clear()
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

    async def stop(self):
        self.is_running = False
        if self._usb_capture:
            self._usb_change("inactive")
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        if self._mqtt_client is not None:
            try:
                self._mqtt_client.loop_stop()  # type: ignore
                self._mqtt_client.disconnect()  # type: ignore
            except Exception:
                pass
        self._mqtt_client = None
        conn, self._serial_conn = self._serial_conn, None
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    async def ingest_http(self, value: float):
        """Manual ingestion via HTTP POST."""
        if self.active_source == "HTTP" or self.active_source == "REMOTE":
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

        max_samples = int(FS * max_seconds)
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
                if int(round(src_fs)) != FS and len(raw) > 8:
                    n_out = max(8, int(len(raw) * (float(FS) / max(src_fs, 1.0))))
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
        freq = float(FS)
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
                    
                await asyncio.sleep(chunk_size / freq)
            else:
                await asyncio.sleep(1.0)

    async def _run_mqtt(self):
        """Bridge MQTT data to local stream."""
        def on_connect(client, userdata, flags, rc):
            client.subscribe(self.mqtt_topic)  # type: ignore
            logger.info(f"✅ Ingestor MQTT Connected: {self.mqtt_topic}")

        if not self.mqtt_topic or self.mqtt_transport_problems():
            return
        loop = asyncio.get_running_loop()

        def dispatch(payload):
            if self.is_running and self.active_source == "MQTT":
                self._accept_device_line(payload)

        def on_message(client, userdata, msg):
            if self.active_source == "MQTT" and msg.topic == self.mqtt_topic and not msg.retain:
                loop.call_soon_threadsafe(dispatch, msg.payload)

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
            client.connect_async(self.mqtt_broker, self.mqtt_port)  # type: ignore
            client.loop_start()  # type: ignore
            self._mqtt_client = client
        except Exception as e:
            logger.error(f"MQTT Ingestion Error: {e}")

    async def _run_serial(self):
        """Read from direct USB connection."""
        pending = bytearray()
        discard = False
        partial_started = None
        epoch = self._usb_epoch
        last_valid = time.monotonic()

        capture = getattr(self, "_usb_capture", None)

        def sync():
            if capture:
                command = capture.begin()
                if self._serial_conn.write(command) != len(command):
                    raise OSError("Incomplete USB sync")

        def release():
            conn, self._serial_conn = self._serial_conn, None
            if conn is not None:
                try:
                    conn.close()
                except OSError:
                    logger.warning("USB close failed")

        while self.is_running:
            if epoch != self._usb_epoch or self.active_source != "SERIAL":
                release()
                pending.clear()
                discard = False
                epoch = self._usb_epoch
            if self.active_source != "SERIAL":
                await asyncio.sleep(0.2)
                continue
            try:
                if self._serial_conn is None:
                    target = self.bench.select(serial.tools.list_ports.comports())
                    if not target:
                        self._usb_change("disconnected")
                        await asyncio.sleep(1)
                        continue
                    self._serial_conn = serial.Serial(target, self.bench.baud, timeout=0)
                    self._usb_change("waiting")
                    if capture:
                        self._serial_conn.write_timeout = 0
                        sync()
                    last_valid = time.monotonic()
                conn = self._serial_conn
                timeout_ms = self.bench.timeout_ms
                if capture and self.usb_state in ("waiting", "silent"):
                    timeout_ms = max(timeout_ms, 1000)  # Handshake and ADC settling.
                elapsed_ms = (time.monotonic() - last_valid) * 1000
                if (self.usb_state != "silent" or capture) and elapsed_ms >= timeout_ms:
                    # A partial line spanning the gap is unusable, including its suffix.
                    discard = discard or bool(pending)
                    pending.clear()
                    self._usb_change("silent")
                    if capture:
                        sync()
                        last_valid = time.monotonic()
                # A partial frame can begin after the first silence notification.
                # Expire it independently so a later suffix cannot become a sample.
                if pending and time.monotonic() >= partial_started + self.bench.timeout_ms / 1000:
                    pending.clear()
                    discard = True
                chunk = conn.read(min(8192, conn.in_waiting))
                for byte in chunk:
                    if byte == 10:
                        if not discard and self._accept_device_line(bytes(pending), usb=True):
                            last_valid = time.monotonic()
                        pending.clear()
                        discard = False
                    elif len(pending) < 128:
                        if not pending:
                            partial_started = time.monotonic()
                        pending.append(byte)
                    else:
                        if capture:
                            raise OSError("Oversized USB frame")
                        discard = True
            except (OSError, serial.SerialException):
                self._usb_change("disconnected")
                release()
                pending.clear()
                discard = False
                await asyncio.sleep(1)
            await asyncio.sleep(0.005)

    async def _run_recorded_real(self):
        """Replay recorded real ECG from MIT-BIH when hardware serial is unavailable."""
        count = 0
        chunk_size = 50
        fs = float(FS)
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
                await asyncio.sleep(chunk_size / fs)
            else:
                await asyncio.sleep(1.0)

    async def _run_socket(self):
        """Connect to a remote data stream (Wireless Bridge)."""
        while self.is_running:
            if not self.bench.host or self.production or self.active_source not in ("SOCKET", "WIRELESS"):
                await asyncio.sleep(0.5)
                continue
            writer = None
            try:
                reader, writer = await asyncio.open_connection(self.bench.host, self.bench.bridge_port, limit=256)
                while self.is_running and self.active_source in ("SOCKET", "WIRELESS"):
                    data = await asyncio.wait_for(reader.readline(), timeout=2)
                    if not data:
                        break
                    if self.active_source in ("SOCKET", "WIRELESS"):
                        self._accept_device_line(data)
            except (OSError, ValueError, asyncio.TimeoutError):
                logger.warning("Bench bridge unavailable")
            finally:
                if writer is not None:
                    writer.close()
            await asyncio.sleep(1)

    async def _run_bluetooth(self):
        """Placeholder for BLE ingestion (requires bleak)."""
        # FUTURE: Implement scanning and characteristic reading
        pass
