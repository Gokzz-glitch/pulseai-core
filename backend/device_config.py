"""Local bench configuration. A cable being present never authorizes its use."""
from dataclasses import dataclass
import ipaddress
import os
import re


def unsigned(name, low, high):
    text = os.getenv(name, "").strip()
    if not text:
        return None
    if not text.isascii() or not text.isdecimal() or not low <= int(text) <= high:
        raise ValueError(f"{name} must be an integer between {low} and {high}")
    return int(text)


@dataclass(frozen=True)
class Bench:
    port: str
    baud: int | None
    rate: int | None
    host: str
    bridge_port: int | None
    timeout_ms: int = 1000

    @classmethod
    def load(cls):
        port = os.getenv("PULSEAI_SERIAL_PORT", "").strip()
        baud = unsigned("PULSEAI_SERIAL_BAUD", 1200, 4_000_000)
        rate = unsigned("PULSEAI_DEVICE_HZ", 1, 100_000)
        host = os.getenv("PULSEAI_BRIDGE_HOST", "").strip()
        bridge_port = unsigned("PULSEAI_BRIDGE_PORT", 1, 65535)
        if bool(host) != bool(bridge_port):
            raise ValueError("Set both local bridge host and port")
        if host and not ipaddress.ip_address(host).is_loopback:
            raise ValueError("Use a numeric loopback address for the bench bridge")
        if bool(port) != bool(baud):
            raise ValueError("Configure both PULSEAI_SERIAL_PORT and PULSEAI_SERIAL_BAUD")
        if port and not re.fullmatch(r"COM[1-9][0-9]*|/dev/[A-Za-z0-9_.:+/-]+", port, re.I):
            raise ValueError("Use the exact OS serial port name")
        if ".." in port.split("/"):
            raise ValueError("Use a direct serial port path")
        return cls(port, baud, rate, host, bridge_port,
                   unsigned("PULSEAI_SERIAL_TIMEOUT_MS", 100, 10000) or 1000)

    def select(self, ports):
        if not self.port:
            return None
        for port in ports:
            name = port.device
            if self.port == name or (self.port.upper().startswith("COM") and self.port.upper() == name.upper()):
                return name
        return None
