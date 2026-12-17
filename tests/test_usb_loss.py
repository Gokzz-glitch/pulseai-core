"""Synthetic USB transport failures, without touching real serial devices."""
import asyncio
from types import SimpleNamespace

import pytest
import ingestion
import main
from signal_processing import FS


class Cable:
    def __init__(self):
        self.data = b"123\n456\n12"
        self.unplugged = self.closed = False

    @property
    def in_waiting(self):
        if self.unplugged:
            raise OSError("USB lost")
        return len(self.data)

    def read(self, n):
        out, self.data = self.data[:n], self.data[n:]
        return out

    def close(self):
        self.closed = True


def configure(monkeypatch):
    for name, value in dict(SERIAL_PORT="COM93", SERIAL_BAUD="115200", DEVICE_HZ=FS,
                            SERIAL_TIMEOUT_MS="100", DEFAULT_SOURCE="SERIAL").items():
        monkeypatch.setenv("PULSEAI_" + name, str(value))


@pytest.mark.parametrize("failure", ["unplug", "silence", "malformed"])
def test_loss_clears_results_and_waveform(monkeypatch, failure):
    configure(monkeypatch)
    cable = Cable()
    monkeypatch.setattr(ingestion.serial.tools.list_ports, "comports",
                        lambda: [SimpleNamespace(device="COM93")])
    monkeypatch.setattr(ingestion.serial, "Serial", lambda *a, **kw: cable)
    ing = ingestion.DataIngestor(main.on_raw_sample, main.on_status_change)
    ing.on_usb = main.on_usb_change
    monkeypatch.setattr(main, "ingestor", ing)
    monkeypatch.setattr(main, "state", type(main.state)())
    events = []
    monkeypatch.setattr(main.manager, "broadcast_from_thread", events.append)
    async def exercise():
        ing.is_running = True
        task = asyncio.create_task(ing._run_serial())
        try:
            await asyncio.sleep(.04)
            assert len(main.state.ecg_buffer) == 2
            main.state.latest_prediction = {"category":"synthetic"}
            main.state.latest_diagnostic = {"status":"synthetic"}
            if failure == "unplug":
                cable.unplugged = True
            for _ in range(7):
                if failure == "malformed":
                    cable.data = b"invalid\n"
                await asyncio.sleep(.025)
            assert not main.state.ecg_buffer
            assert main.state.latest_prediction is None and main.state.latest_diagnostic is None
            assert not main.state.leads_off
            assert ing.active_source == "SERIAL"
            expected = "disconnected" if failure == "unplug" else "silent"
            assert ing.usb_state == expected
            assert sum(expected in event for event in events) == 1
            if failure != "unplug":
                cable.data = b"34\n8\n"
                await asyncio.sleep(.04)
                assert list(main.state.ecg_buffer) == ([8] if failure == "silence" else [34, 8])
                assert ing.usb_state == "streaming"
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await ing.stop()
    asyncio.run(exercise())


@pytest.mark.parametrize("bad", ["0", "99", "10001", "-1", "1.5", "bad"])
def test_invalid_timeout(monkeypatch, bad):
    configure(monkeypatch)
    monkeypatch.setenv("PULSEAI_SERIAL_TIMEOUT_MS", bad)
    with pytest.raises(ValueError):
        ingestion.DataIngestor(lambda value: None)


def test_leads_and_transport_are_distinct(monkeypatch):
    configure(monkeypatch)
    monkeypatch.setattr(main, "state", main.State())
    ing = ingestion.DataIngestor(main.on_raw_sample, main.on_status_change)
    ing.on_usb = main.on_usb_change
    ing._accept_device_line(b"LEADS_OFF", usb=True)
    assert main.state.leads_off and ing.usb_state == "leads_off"
    ing._usb_change("silent")
    assert not main.state.leads_off and main.state.latest_prediction is None
    ing._accept_device_line(b"19", usb=True)
    assert list(main.state.ecg_buffer) == [19]
    ing.set_source("HTTP")
    assert not main.state.ecg_buffer and ing.usb_state == "inactive"
    asyncio.run(ing.ingest_http(3))
    assert list(main.state.ecg_buffer) == [3]


def test_unplug_and_reconnect_only_to_configured_port(monkeypatch):
    configure(monkeypatch)
    connections = []
    def open_port(name, baud, timeout):
        assert name == "COM93"
        conn = Cable()
        if connections:
            conn.data = b"9\n"
        connections.append(conn)
        return conn
    ports = [SimpleNamespace(device="COM94"), SimpleNamespace(device="COM93")]
    monkeypatch.setattr(ingestion.serial.tools.list_ports, "comports", lambda: ports)
    monkeypatch.setattr(ingestion.serial, "Serial", open_port)
    monkeypatch.setattr(main, "state", main.State())
    ing = ingestion.DataIngestor(main.on_raw_sample, main.on_status_change)
    ing.on_usb = main.on_usb_change
    async def exercise():
        ing.is_running = True
        task = asyncio.create_task(ing._run_serial())
        try:
            await asyncio.sleep(.04)
            assert ing.usb_state == "streaming"
            ports.pop()
            connections[0].unplugged = True
            await asyncio.sleep(1.2)
            assert ing.usb_state == "disconnected" and len(connections) == 1
            assert connections[0].closed and not main.state.ecg_buffer
            ports.append(SimpleNamespace(device="COM93"))
            for _ in range(160):
                if ing.usb_state == "streaming":
                    break
                await asyncio.sleep(.01)
            assert ing.usb_state == "streaming" and len(connections) == 2
            assert list(main.state.ecg_buffer) == [9]
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await ing.stop()
    asyncio.run(exercise())


@pytest.mark.parametrize("gap_ms, expected", [(99, [1234, 8]), (100, [8]), (150, [8])])
def test_partial_frame_while_already_silent(monkeypatch, gap_ms, expected):
    """A second pause must not splice two fragments into a synthetic reading."""
    cable = Cable()
    cable.data = b""
    stamp = 0
    accepted = []
    events = []
    frames = iter([(125, b"12"), (125 + gap_ms, b"34\n8\n")])

    def state(value):
        if device.usb_state != value:
            events.append(value)
            device.usb_state = value

    def accept(raw, *, usb):
        assert usb
        accepted.append(int(raw))
        state("streaming")
        return True

    async def tick(_delay):
        nonlocal stamp
        try:
            stamp, cable.data = next(frames)
        except StopIteration:
            device.is_running = False

    device = SimpleNamespace(
        is_running=True, active_source="SERIAL", _usb_epoch=1, _serial_conn=cable,
        usb_state="waiting", bench=SimpleNamespace(timeout_ms=100),
        _accept_device_line=accept, _usb_change=state,
    )
    monkeypatch.setattr(ingestion, "time", SimpleNamespace(monotonic=lambda: stamp / 1000))
    monkeypatch.setattr(ingestion, "asyncio", SimpleNamespace(sleep=tick))
    asyncio.run(ingestion.DataIngestor._run_serial(device))
    assert accepted == expected
    assert events == ["silent", "streaming"]
