"""Run the actual serial loop with a synthetic cable, clock and application state."""
import asyncio
from types import SimpleNamespace

import pytest

import ingestion
import main
from capture_reliability import UsbCapture


def configure(monkeypatch):
    for k, v in dict(SERIAL_PORT='COM93', SERIAL_BAUD='230400', DEVICE_HZ='500',
                     SERIAL_TIMEOUT_MS='500', DEFAULT_SOURCE='SERIAL',
                     DEPLOYMENT_ENV='production').items():
        monkeypatch.setenv('PULSEAI_' + k, v)


def test_stale_sample_cannot_enter_new_display_or_recording(monkeypatch):
    configure(monkeypatch)
    stamp = 0
    accepted = []
    updates = []

    def store(value):
        accepted.append(value)
        main.on_raw_sample(value)

    monkeypatch.setattr(main.manager, 'broadcast_from_thread', updates.append)
    device = ingestion.DataIngestor(store, main.on_status_change)
    device.on_usb = main.on_usb_change
    device.is_running = True
    device._usb_change('disconnected')
    generations = []
    connections = []

    class Cable:
        closed = False
        data = b''

        def write(self, frame):
            assert frame.startswith(b'SYNC ') and frame.endswith(b'\n')
            generations.append(frame[5:-1])
            if len(generations) == 1:
                self.data = b'READY ' + generations[0] + b'\n'
            else:
                # Reconnect, then attempt to finish the first session's missing packet.
                self.data = (b'READY ' + generations[0] + b'\n' +
                             generations[0] + b':11:811\n' + generations[1] + b':0:812\n')
            return len(frame)

        @property
        def in_waiting(self):
            return len(self.data)

        def read(self, n):
            part, self.data = self.data[:n], self.data[n:]
            return part

        def close(self):
            self.closed = True

    def open_port(*args, **kwargs):
        connections.append(Cable())
        return connections[-1]

    def steps():
        first = generations[0]
        yield 300, first + b':10:100\n' + first + b':12:120\n'
        assert accepted == [100, 120]
        assert list(main.state.ecg_buffer) == [120]  # no strip across an observed gap
        assert 11 in device._usb_capture.gaps.pending
        main.state.latest_prediction = {'category': 'test'}
        main.state.latest_diagnostic = {'status': 'test'}
        yield 310, b'DISCONNECT:bad\xff\n' + first + b':11:711\n'
        assert device.usb_state == 'disconnected'
        assert device._usb_capture.admission.adc_connected_at_ms is None
        assert not device._usb_capture.gaps.pending and connections[0].closed
        assert main.state.latest_prediction is main.state.latest_diagnostic is None
        assert not main.state.ecg_buffer
        yield 400, b''
        yield 401, b''
        second = generations[1]
        assert second != first
        assert device._usb_capture.admission.adc_connected_at_ms is None
        assert device.usb_state == 'waiting'
        yield 500, b'READY ' + second + b'\n'
        yield 600, second + b':1:601\n'
        assert not main.state.ecg_buffer
        assert accepted == [100, 120]
        yield 800, first + b':11:911\n' + second + b':2:200\n' + second + b':2:999\n'
        assert device.usb_state == 'streaming'
        assert list(main.state.ecg_buffer) == [200]
        assert accepted == [100, 120, 200]

    stream = steps()

    async def tick(_):
        nonlocal stamp
        try:
            stamp, data = next(stream)
            if data:
                connections[-1].data = data
        except StopIteration:
            device.is_running = False

    monkeypatch.setattr(ingestion.serial.tools.list_ports, 'comports',
                        lambda: [SimpleNamespace(device='COM93')])
    monkeypatch.setattr(ingestion.serial, 'Serial', open_port)
    monkeypatch.setattr(ingestion, 'time', SimpleNamespace(monotonic=lambda: stamp / 1000))
    monkeypatch.setattr(ingestion, 'asyncio', SimpleNamespace(sleep=tick))
    try:
        asyncio.run(device._run_serial())
        assert len(generations) == 2
    finally:
        device._usb_change('inactive')
        if device._serial_conn:
            device._serial_conn.close()


@pytest.mark.parametrize('payload', [b'0', b'123:4000:123', b'2:4096', b'-1:5', b'4:nan',
                                     b'4294967296:2', b'3:1.2', b'3:5\r\r'])
def test_malformed_current_frame_invalidates_ready(payload):
    gate = UsbCapture()
    generation = gate.begin()[5:-1]
    gate.receive(b'READY ' + generation, 0)
    with pytest.raises(OSError):
        gate.receive(generation + b':' + payload, 301)
    assert gate.admission.adc_connected_at_ms is None and gate.generation is None


def test_framing_requires_sufficient_baud(monkeypatch):
    configure(monkeypatch)
    monkeypatch.setenv('PULSEAI_SERIAL_BAUD', '115200')
    with pytest.raises(ValueError, match='230400'):
        ingestion.DataIngestor(lambda _: None)
