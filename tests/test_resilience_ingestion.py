"""MQTT / serial / socket resilience (A20), driven by fake clients and ports: no broker, no hardware."""
import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

import ingestion
import main
from ingestion import DataIngestor


def run(coro):
    return asyncio.run(coro)


async def until(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        await asyncio.sleep(0.005)
    return cond()


def make_ingestor(samples, source):
    ing = DataIngestor(on_data_callback=samples.append)
    ing.active_source = source
    ing.is_running = True
    ing.reconnect_base_s = 0.01
    ing.reconnect_cap_s = 0.04
    ing.reconnect_stable_s = 10.0
    ing.discontinuities = []
    ing.on_discontinuity = ing.discontinuities.append
    return ing


# ------------------------------------------------------------------ MQTT

class FakeMqtt:
    """paho.mqtt.client.Client stand-in. `script` is shared by every instance the code creates."""
    script = None

    def __init__(self, *a, **kw):
        self.on_connect = self.on_message = None
        self.connects = 0
        self.subscribed = []
        self.session = None
        FakeMqtt.last = self

    def username_pw_set(self, *a): pass
    def tls_set(self, *a, **kw): pass
    def subscribe(self, topic): self.subscribed.append(topic)
    def disconnect(self): pass

    def connect(self, host, port, keepalive=60):
        sc = FakeMqtt.script
        sc["connect_calls"] += 1
        if sc["refuse"] > 0:
            sc["refuse"] -= 1
            raise ConnectionRefusedError(111, "Connection refused")
        self.session = sc["sessions"].pop(0) if sc["sessions"] else {"messages": [], "then": "hold"}
        self._announced = False

    def loop(self, timeout=1.0):
        if not self._announced:
            self._announced = True
            self.on_connect(self, None, {}, self.session.get("rc", 0))
            if self.session.get("rc", 0):
                return 5                      # CONNACK refused: paho closes the socket and returns an error
        if self.session["messages"]:
            for payload in self.session["messages"][:50]:
                self.on_message(self, None, SimpleNamespace(payload=payload))
            del self.session["messages"][:50]
            return 0
        if self.session["then"] == "drop":
            return 7                          # MQTT_ERR_CONN_LOST
        time.sleep(0.002)
        return 0


@pytest.fixture
def fake_mqtt(monkeypatch):
    FakeMqtt.script = {"refuse": 0, "connect_calls": 0, "sessions": []}
    monkeypatch.setattr(ingestion.mqtt, "Client", FakeMqtt)
    return FakeMqtt.script


def nums(n, start=0):
    return [str(float(i)).encode() for i in range(start, start + n)]


def test_broker_down_at_start_backs_off_then_connects(fake_mqtt):
    fake_mqtt["refuse"] = 3
    fake_mqtt["sessions"] = [{"messages": nums(20), "then": "hold"}]
    samples = []
    async def go():
        ing = make_ingestor(samples, "MQTT")
        seen_failures = []
        orig = ing._reconnect_delay
        ing._reconnect_delay = lambda f: (seen_failures.append(f), orig(f))[1]
        task = asyncio.create_task(ing._run_mqtt())
        assert await until(lambda: len(samples) == 20)
        status = ing.link_status()["mqtt"]
        ing.is_running = False
        await asyncio.wait_for(task, 3.0)
        return ing, seen_failures, status
    ing, seen_failures, status = run(go())
    assert seen_failures == [1, 2, 3]                     # one growing delay per consecutive failure
    assert fake_mqtt["connect_calls"] == 4
    assert status["state"] == "connected" and status["last_error"] == "ConnectionRefusedError"
    assert status["messages"] == 20 and status["active"] is True
    assert FakeMqtt.last.subscribed == [ing.mqtt_topic]
    assert ing.discontinuities == []                      # no samples existed before the first connection


def test_drop_mid_stream_reconnects_and_restarts_the_strip(fake_mqtt):
    fake_mqtt["sessions"] = [{"messages": nums(30), "then": "drop"},
                             {"messages": nums(10, 100), "then": "hold"}]
    samples = []
    async def go():
        ing = make_ingestor(samples, "MQTT")
        task = asyncio.create_task(ing._run_mqtt())
        assert await until(lambda: len(samples) == 40)
        ing.is_running = False
        await asyncio.wait_for(task, 3.0)
        return ing
    ing = run(go())
    assert ing.discontinuities == ["link_lost"]           # exactly one gap, between sample 29 and 100
    assert ing._links["mqtt"].total_reconnects == 1
    assert samples[:30] == [float(i) for i in range(30)] and samples[30:] == [float(i) for i in range(100, 110)]


def test_refused_credentials_back_off_instead_of_hammering_the_broker(fake_mqtt):
    fake_mqtt["sessions"] = [{"messages": [], "then": "hold", "rc": 5}] * 4
    async def go():
        ing = make_ingestor([], "MQTT")
        failures = []
        orig = ing._reconnect_delay
        ing._reconnect_delay = lambda f: (failures.append(f), orig(f))[1]
        task = asyncio.create_task(ing._run_mqtt())
        assert await until(lambda: len(failures) >= 3)
        ing.is_running = False
        await asyncio.wait_for(task, 3.0)
        return ing, failures
    ing, failures = run(go())
    assert failures[:3] == [1, 2, 3]
    assert ing._links["mqtt"].last_error is not None


def test_message_flood_is_limited_and_never_joins_across_the_hole(fake_mqtt):
    fake_mqtt["sessions"] = [{"messages": nums(300), "then": "hold"}]
    samples = []
    async def go():
        ing = make_ingestor(samples, "MQTT")
        ing.mqtt_max_msgs_per_s = 20.0
        task = asyncio.create_task(ing._run_mqtt())
        assert await until(lambda: ing._links["mqtt"].messages == 300)
        ing.is_running = False
        await asyncio.wait_for(task, 3.0)
        return ing
    ing = run(go())
    link = ing._links["mqtt"]
    assert 20 <= len(samples) <= 30                       # the burst allowance, plus a little refill
    assert link.dropped_flood == 300 - len(samples)
    assert ing.discontinuities and set(ing.discontinuities) == {"message_flood_dropped_samples"}


def test_garbage_payloads_are_counted_and_do_not_kill_the_callback(fake_mqtt):
    fake_mqtt["sessions"] = [{"messages": [b"1.5", b"\xff\xfe", b"banana", b"2.5", b"READY"], "then": "hold"}]
    samples = []
    async def go():
        ing = make_ingestor(samples, "MQTT")
        task = asyncio.create_task(ing._run_mqtt())
        assert await until(lambda: ing._links["mqtt"].messages == 5)
        ing.is_running = False
        await asyncio.wait_for(task, 3.0)
        return ing
    ing = run(go())
    assert samples == [1.5, 2.5] and ing._links["mqtt"].bad_messages == 3


def test_a_public_broker_is_still_refused(monkeypatch, fake_mqtt):
    async def go():
        ing = make_ingestor([], "MQTT")
        ing.mqtt_broker = "broker.hivemq.com"
        await asyncio.wait_for(ing._run_mqtt(), 2.0)
        return ing
    run(go())
    assert fake_mqtt["connect_calls"] == 0


# ------------------------------------------------------------------ the thread that paho runs callbacks on

def test_samples_from_a_device_thread_still_trigger_analysis(monkeypatch):
    calls = []
    async def fake_cycle():
        calls.append(threading.current_thread() is threading.main_thread())
        await asyncio.sleep(0.05)
    monkeypatch.setattr(main, "run_inference_cycle", fake_cycle)
    main.state.ecg_buffer.clear()
    async def go():
        main.manager.set_loop(asyncio.get_running_loop())
        main.state.ecg_buffer.extend([0.0] * (main.BUFFER_SIZE - 1))
        main.state._eval_counter = main.EVAL_EVERY - 1
        errors = []
        def device_thread():                                # what paho's network thread does
            try:
                main.on_raw_sample(0.1)
            except Exception as exc:                        # the old code raised "no running event loop" here
                errors.append(exc)
        t = threading.Thread(target=device_thread)
        t.start()
        t.join()
        assert await until(lambda: len(calls) == 1)
        return errors
    errors = run(go())
    assert errors == [] and calls == [True]                # ran on the event loop thread
    main.state.ecg_buffer.clear()


def test_overlapping_live_cycles_are_skipped_not_stacked(monkeypatch):
    gate = threading.Event()
    calls = []
    async def slow_cycle():
        calls.append(1)
        while not gate.is_set():
            await asyncio.sleep(0.01)
    monkeypatch.setattr(main, "run_inference_cycle", slow_cycle)
    before = main.live_counters["live_skipped_overlap"]
    async def go():
        main._spawn_inference()
        main._spawn_inference()
        main._spawn_inference()
        await asyncio.sleep(0.05)
        gate.set()
        await asyncio.sleep(0.05)
        assert not main._inference_tasks
    run(go())
    assert calls == [1] and main.live_counters["live_skipped_overlap"] == before + 2


# ------------------------------------------------------------------ serial

class FakeSerialModule:
    """Replaces ingestion.serial: a port that can refuse to open, deliver data, then vanish."""

    class SerialException(Exception):
        pass

    def __init__(self, plan):
        self.plan = plan
        self.opened = []
        self.instances = []
        self.tools = SimpleNamespace(list_ports=SimpleNamespace(
            comports=lambda: [SimpleNamespace(device="COM9")] if plan.get("present", True) else []))

    def Serial(self, port, baud, timeout=0):
        self.opened.append(time.monotonic())
        step = self.plan["opens"].pop(0) if self.plan["opens"] else {"data": b"", "fail_after": None}
        if step.get("error"):
            raise step["error"]
        conn = FakeSerialPort(step)
        self.instances.append(conn)
        return conn


class FakeSerialPort:
    def __init__(self, step):
        self.buf = bytearray(step.get("data", b""))
        self.fail_after = step.get("fail_after")
        self.closed = False
        self.reads = 0

    @property
    def in_waiting(self):
        if self.fail_after is not None and not self.buf and self.reads >= self.fail_after:
            raise OSError(5, "Input/output error")          # the USB cable was pulled
        return len(self.buf)

    def read(self, n):
        self.reads += 1
        out, self.buf = bytes(self.buf[:n]), self.buf[n:]
        return out

    def close(self):
        self.closed = True


def test_serial_permission_error_backs_off_without_a_tight_loop(monkeypatch):
    fake = FakeSerialModule({"opens": [{"error": PermissionError(13, "Permission denied")}] * 50})
    monkeypatch.setattr(ingestion, "serial", fake)
    async def go():
        ing = make_ingestor([], "SERIAL")
        ing.serial_port = "COM9"
        ing.reconnect_base_s, ing.reconnect_cap_s = 0.04, 0.16
        task = asyncio.create_task(ing._run_serial())
        await asyncio.sleep(0.8)
        status = ing.link_status()["serial"]
        ing.is_running = False
        await asyncio.wait_for(task, 3.0)
        return status
    status = run(go())
    # the old loop retried every ~10 ms (about 80 attempts in 0.8 s); backoff 0.02-0.04, 0.04-0.08, ... capped at 0.16
    assert 3 <= len(fake.opened) <= 14, len(fake.opened)
    gaps = [b - a for a, b in zip(fake.opened, fake.opened[1:])]
    assert gaps[-1] > gaps[0]                                # delays grow
    assert status["state"] in ("backoff", "connecting") and status["last_error"] == "PermissionError"
    assert status["attempts"] >= 3 and "COM9" not in str(status)


def test_serial_port_loss_closes_the_port_restarts_the_strip_and_reconnects(monkeypatch):
    lines = b"".join(f"{i}\n".encode() for i in range(40))
    fake = FakeSerialModule({"opens": [{"data": lines, "fail_after": 1}, {"data": b"100\n101\n102\n"}]})
    monkeypatch.setattr(ingestion, "serial", fake)
    samples = []
    async def go():
        ing = make_ingestor(samples, "SERIAL")
        ing.serial_port = "COM9"
        task = asyncio.create_task(ing._run_serial())
        assert await until(lambda: len(samples) == 43)
        ing.is_running = False
        await asyncio.wait_for(task, 3.0)
        return ing
    ing = run(go())
    assert ing.discontinuities == ["port_lost"]
    assert fake.instances[0].closed is True                   # the old handle is released, not leaked
    assert samples == [float(i) for i in range(40)] + [100.0, 101.0, 102.0]
    assert ing._links["serial"].total_reconnects == 1


def test_serial_keeps_up_with_a_fast_sensor(monkeypatch):
    # 2000 lines already waiting: the old loop handled one line per 10 ms tick (20 s); this must be one pass
    data = b"".join(f"{i % 100}\n".encode() for i in range(2000))
    fake = FakeSerialModule({"opens": [{"data": data}]})
    monkeypatch.setattr(ingestion, "serial", fake)
    samples = []
    async def go():
        ing = make_ingestor(samples, "SERIAL")
        ing.serial_port = "COM9"
        t0 = time.monotonic()
        task = asyncio.create_task(ing._run_serial())
        assert await until(lambda: len(samples) == 2000, timeout=3.0)
        took = time.monotonic() - t0
        ing.is_running = False
        await asyncio.wait_for(task, 3.0)
        return took
    assert run(go()) < 1.5


def test_serial_garbage_without_newlines_is_bounded_and_leads_off_still_works(monkeypatch):
    fake = FakeSerialModule({"opens": [{"data": b"\x00\x01" * 1000 + b"\nLEADS_OFF\n1.5\n"}]})
    monkeypatch.setattr(ingestion, "serial", fake)
    status, samples = [], []
    async def go():
        ing = DataIngestor(on_data_callback=samples.append, on_status_callback=status.append)
        ing.active_source, ing.is_running, ing.serial_port = "SERIAL", True, "COM9"
        task = asyncio.create_task(ing._run_serial())
        assert await until(lambda: samples == [1.5])
        ing.is_running = False
        await asyncio.wait_for(task, 3.0)
    run(go())
    assert status == [False, True]


def test_no_serial_port_is_a_state_not_an_error(monkeypatch):
    fake = FakeSerialModule({"opens": [], "present": False})
    monkeypatch.setattr(ingestion, "serial", fake)
    async def go():
        ing = make_ingestor([], "SERIAL")
        task = asyncio.create_task(ing._run_serial())
        await asyncio.sleep(0.15)
        status = ing.link_status()["serial"]
        ing.is_running = False
        task.cancel()                                          # it is polling for the port every 2 s
        return status
    status = run(go())
    assert status["state"] == "no_port" and fake.opened == []


# ------------------------------------------------------------------ socket

def test_socket_peer_that_closes_at_once_does_not_cause_a_tight_reconnect_loop():
    accepted = []
    async def go():
        async def handler(reader, writer):
            accepted.append(time.monotonic())
            writer.close()
        server = await asyncio.start_server(handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        ing = make_ingestor([], "SOCKET")
        ing.socket_remote_host, ing.socket_remote_port = "127.0.0.1", port
        ing.reconnect_base_s, ing.reconnect_cap_s = 0.05, 0.2
        task = asyncio.create_task(ing._run_socket())
        await asyncio.sleep(0.8)
        ing.is_running = False
        task.cancel()
        server.close()
        return ing
    ing = run(go())
    assert 2 <= len(accepted) <= 10, len(accepted)             # without backoff this is hundreds of connects
    assert "link_lost" in ing.discontinuities


# ------------------------------------------------------------------ stall watchdog

def test_silent_device_restarts_the_strip_once_and_resumes_cleanly():
    samples = []
    async def go():
        ing = make_ingestor(samples, "MQTT")
        ing.stall_s = 0.2
        ing._watchdog_interval = 0.05
        task = asyncio.create_task(ing._run_stall_watchdog())
        for v in range(5):
            ing.on_data(float(v))
        await asyncio.sleep(0.5)
        first = list(ing.discontinuities)
        await asyncio.sleep(0.3)
        assert ing.discontinuities == first                    # reported once per silence, not every tick
        ing.on_data(9.0)                                       # the device is back
        await asyncio.sleep(0.5)
        ing.is_running = False
        await asyncio.wait_for(task, 2.0)
        return ing, first
    ing, first = run(go())
    assert first == ["no_samples_for_0.2s"] and len(ing.discontinuities) == 2


def test_watchdog_ignores_sources_that_are_not_live_devices():
    async def go():
        ing = make_ingestor([], "REPLAY")
        ing.stall_s = 0.1
        ing._watchdog_interval = 0.02
        ing.on_data(1.0)
        task = asyncio.create_task(ing._run_stall_watchdog())
        await asyncio.sleep(0.4)
        ing.is_running = False
        await asyncio.wait_for(task, 2.0)
        return ing
    assert run(go()).discontinuities == []


def test_serial_invalid_input_never_becomes_a_sample(capsys):
    samples = []
    ing = make_ingestor(samples, "SERIAL")
    ing._drain_serial_lines(bytearray(b"1\xff2\nnan\ninf\n-inf\n" + b"1.25\n" * 15))
    assert samples == [1.25] * 15
    assert ing._links["serial"].bad_messages == 4
    assert "1.25000" not in capsys.readouterr().out


def test_serial_late_open_after_round_trip_is_closed(monkeypatch):
    fake = FakeSerialModule({"opens": [{"data": b"11\n"}, {"data": b"22\n"}]})
    started, release = threading.Event(), threading.Event()
    original = fake.Serial

    def delayed(*args, **kwargs):
        if not started.is_set():
            started.set()
            assert release.wait(4)
        return original(*args, **kwargs)

    monkeypatch.setattr(fake, "Serial", delayed)
    monkeypatch.setattr(ingestion, "serial", fake)
    samples = []

    async def go():
        ing = make_ingestor(samples, "SERIAL")
        ing.serial_port = "COM9"
        task = asyncio.create_task(ing._run_serial())
        try:
            assert await asyncio.to_thread(started.wait, 2)
            ing.set_source("MQTT")
            ing.set_source("SERIAL")
            release.set()
            assert await until(lambda: bool(samples))
            assert samples == [22.0]
            assert fake.instances[0].closed
            ing.set_source("MQTT")
            assert fake.instances[1].closed
        finally:
            release.set()
            ing.is_running = False
            await asyncio.wait_for(task, 3)

    run(go())
