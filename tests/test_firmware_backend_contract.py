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
