"""Bench-only connection check. Never print or persist the data."""
from device_config import Bench
from signal_processing import FS
import serial
import serial.tools.list_ports


def main():
    bench = Bench.load()
    name = bench.select(serial.tools.list_ports.comports())
    if not name or bench.rate != FS:
        raise SystemExit("Set the serial device, baud and supported input rate before starting.")
    with serial.Serial(name, bench.baud, timeout=2) as connection:
        if not connection.read(1):
            raise SystemExit("No data observed within two seconds")
        print("Serial bytes received. Sample timing and accuracy still require verification.")


if __name__ == "__main__":
    main()
