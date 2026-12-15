from pathlib import Path
import os,sys,json,tempfile
from unittest.mock import patch
from types import SimpleNamespace
from dotenv import dotenv_values
import io
root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'hardware'))
sys.path.insert(0,str(root/'backend'))
import firmware_profile as firmware
from device_config import Bench

def test_generated_profile_matches_backend():
    profile=json.loads((root/'hardware/firmware_profile.example.json').read_text())
    with tempfile.TemporaryDirectory() as local:
        for port,baud in [('COM27',230400),('/dev/ttyACM3',115200)]:
            profile.update(serial_port=port,serial_baud=baud,serial_timeout_ms=850)
            ca,path=firmware.validate(profile,Path(local))
            header,config=firmware.render(profile,ca,path)
            settings=dotenv_values(stream=io.StringIO(config),interpolate=False)
            with patch.dict(os.environ,settings,clear=True):
                bench=Bench.load()
                assert bench.select([SimpleNamespace(device='COM1')]) is None
                assert bench.select([SimpleNamespace(device=port)])==port
                assert bench.rate==500 and bench.baud==baud and bench.timeout_ms==850
            assert '#define BENCH_SERIAL_BAUD '+str(baud)+'\n' in header
            assert '#define BENCH_SAMPLE_HZ 500\n' in header
            assert '#define BENCH_MQTT_ENABLED 0\n' in header
            assert '#define BENCH_BLUETOOTH_ENABLED 0\n' in header
            assert not settings['PULSEAI_MQTT_TOPIC']


def test_profile_and_backend_share_serial_bounds():
    import pytest

    template = json.loads((root/'hardware/firmware_profile.example.json').read_text())
    for baud in (9600, 19200, 38400, 57599, 57600, 115200, 2000000, 2000001, 4000000):
        valid = 57600 <= baud <= 2000000
        profile = dict(template, serial_baud=baud)
        settings = dict(PULSEAI_SERIAL_PORT=profile['serial_port'],
                        PULSEAI_SERIAL_BAUD=str(baud),
                        PULSEAI_DEVICE_HZ=str(profile['sample_hz']))
        with patch.dict(os.environ, settings, clear=True):
            if valid:
                firmware.validate(profile, root/'hardware')
                assert Bench.load().baud == baud
            else:
                with pytest.raises(firmware.ProfileError):
                    firmware.validate(profile, root/'hardware')
                with pytest.raises(ValueError, match="PULSEAI_SERIAL_BAUD"):
                    Bench.load()


def test_profile_and_backend_reject_ambiguous_port_paths():
    import pytest

    template = json.loads((root/'hardware/firmware_profile.example.json').read_text())
    for port in ('/dev/./ttyUSB0', '/dev//ttyUSB0', '/dev/ttyUSB0/', '/dev/../ttyUSB0'):
        with pytest.raises(firmware.ProfileError):
            firmware.validate(dict(template, serial_port=port), root/'hardware')
        with patch.dict(os.environ, dict(PULSEAI_SERIAL_PORT=port,
                                        PULSEAI_SERIAL_BAUD=str(template['serial_baud'])), clear=True):
            with pytest.raises(ValueError):
                Bench.load()
