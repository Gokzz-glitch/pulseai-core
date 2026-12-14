"""Local synthetic bench only. Route inter-host traffic through a reviewed, authenticated gateway."""
import os
from pathlib import Path
import socket
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import serial
import serial.tools.list_ports
from device_config import Bench
from signal_processing import FS


def start_bridge():
    if os.getenv("PULSEAI_DEPLOYMENT_ENV", "").strip().lower() == "production":
        raise SystemExit("Local test bridge is disabled in production")
    bench = Bench.load()
    selected = bench.select(serial.tools.list_ports.comports())
    if not (selected and bench.host and bench.rate == FS):
        raise SystemExit("Supply a complete local bench profile and connect that exact device")
    family = socket.AF_INET6 if ":" in bench.host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as listener:
        listener.bind((bench.host, bench.bridge_port))
        listener.listen(1)
        while True:
            client, _ = listener.accept()
            with client, serial.Serial(selected, bench.baud, timeout=1) as source:
                client.settimeout(2)
                try:
                    while True:
                        chunk = source.read(max(1, min(source.in_waiting, 8192)))
                        if not chunk:
                            break
                        client.sendall(chunk)
                except (ConnectionError, TimeoutError):
                    continue


if __name__ == "__main__":
    start_bridge()
