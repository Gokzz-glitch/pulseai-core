"""Exercise synthetic USB input, selection and framing without human data."""
import asyncio
import os
import sys
from types import SimpleNamespace

import pytest

from device_config import Bench
from ingestion import DataIngestor
from signal_processing import FS


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in list(os.environ):
        if k.startswith("PULSEAI_"):
            monkeypatch.delenv(k)


def settings(monkeypatch, port="COM81"):
    monkeypatch.setenv("PULSEAI_SERIAL_PORT", port)
    monkeypatch.setenv("PULSEAI_SERIAL_BAUD", "230400")
    monkeypatch.setenv("PULSEAI_DEVICE_HZ", str(FS))


def test_no_fallback(monkeypatch):
    ports = [SimpleNamespace(device="COM41")]
    device = DataIngestor(lambda value: None)
    assert device.active_source == "IDLE"
    assert not device.bench.select(ports)
    for name in ("MQTT", "SERIAL", "WIRELESS", "BLUETOOTH", "unknown"):
        with pytest.raises(ValueError):
            device.set_source(name)
    settings(monkeypatch)
    bench = Bench.load()
    assert bench.select(ports) is None
    assert bench.select(ports + [SimpleNamespace(device="COM81")]) == "COM81"
    assert bench.baud == 230400


@pytest.mark.parametrize("name,bad", [
    ("SERIAL_PORT", ""), ("SERIAL_BAUD", "0"), ("SERIAL_BAUD", "fast"),
    ("DEVICE_HZ", "125"), ("DEVICE_HZ", ""), ("MQTT_TOPIC", "bench/#"),
    ("SERIAL_PORT", "/dev/../tmp/ref"), ("BRIDGE_HOST", "192.0.2.1")
])
def test_invalid_profile(monkeypatch, name, bad):
    settings(monkeypatch)
    monkeypatch.setenv("PULSEAI_BRIDGE_PORT", "22000")
    monkeypatch.setenv("PULSEAI_BRIDGE_HOST", "127.0.0.1")
    monkeypatch.setenv("PULSEAI_" + name, bad)
    with pytest.raises(ValueError):
        DataIngestor(lambda value: None)


def test_mqtt_requires_explicit_profile(monkeypatch):
    monkeypatch.setenv("PULSEAI_MQTT_HOST", "localhost")
    monkeypatch.setenv("PULSEAI_MQTT_TOPIC", "lab/fixture")
    monkeypatch.setenv("PULSEAI_DEVICE_HZ", str(FS))
    assert "MQTT" in DataIngestor(list().append).available_sources()
    monkeypatch.setenv("PULSEAI_DEPLOYMENT_ENV", "production")
    device = DataIngestor(list().append)
    assert "MQTT" not in device.available_sources()
    with pytest.raises(RuntimeError):
        device.assert_secure_transport()


def test_invalid_samples_rejected(capsys):
    data, status = [], []
    ing = DataIngestor(data.append, status.append)
    for raw in (b"0.27", b"nan", b"+Inf", b"LEADS_OFF", b"-1", b"9"*129, b"1\xff", b"CB:99"):
        ing._accept_device_line(raw)
    assert data == [0.27, -1] and status == [True, False, True]
    assert capsys.readouterr().out == ""


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux pseudo-terminal")
def test_synthetic_usb_framing_and_disconnect(monkeypatch):
    import pty
    import serial.tools.list_ports
    master, slave = pty.openpty()
    name = os.ttyname(slave)
    settings(monkeypatch, name)
    ports = [SimpleNamespace(device="/dev/ttyUnrelated"), SimpleNamespace(device=name)]
    monkeypatch.setattr(serial.tools.list_ports, "comports", lambda: ports)
    samples = []
    ing = DataIngestor(samples.append)
    async def run():
        ing.is_running = True
        task = asyncio.create_task(ing._run_serial())
        try:
            await asyncio.sleep(.08)
            assert ing._serial_conn.port == name
            os.write(master, b"3"*260 + b"\nnan\n1")
            await asyncio.sleep(.03)
            os.write(master, b"2\n")
            for start in range(0, FS, 25):
                os.write(master, b"".join(f"{x}\n".encode() for x in range(start, start+25)))
                await asyncio.sleep(25 / FS)
            await asyncio.sleep(.05)
            assert samples == [12, *range(FS)]
            ports.clear()
            os.close(master)
            await asyncio.sleep(.15)
            assert ing._serial_conn is None
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await ing.stop()
    try:
        asyncio.run(run())
    finally:
        os.close(slave)
        try:
            os.close(master)
        except OSError:
            pass
