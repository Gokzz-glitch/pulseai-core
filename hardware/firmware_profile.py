"""Offline bench profile validation and local configuration generation (stdlib only)."""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import ssl
import tempfile
import subprocess
import stat

HARDWARE = Path(__file__).resolve().parent
LOCAL = HARDWARE / "local"


class ProfileError(ValueError):
    """Invalid bench configuration; messages never include supplied values."""


def keys(value, required):
    if not isinstance(value, dict) or set(value) != set(required):
        raise ProfileError("Unexpected or missing profile fields")


def text(value):
    if (not isinstance(value, str) or not value or len(value) > 4096
            or any(ord(c) < 32 or ord(c) > 126 for c in value)
            or "${" in value):
        raise ProfileError("Expected nonempty printable ASCII text without interpolation")
    return value


def integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ProfileError("Integer outside allowed range")
    return value


def boolean(value):
    if type(value) is not bool:
        raise ProfileError("Expected boolean")
    return value


def validate(profile, profile_dir):
    required = ("source", "pins", "sample_hz", "serial_baud", "serial_port",
                "client_id", "bluetooth", "mqtt")
    if isinstance(profile, dict) and "serial_timeout_ms" in profile:
        required += ("serial_timeout_ms",)
        integer(profile["serial_timeout_ms"], 100, 10000)
    keys(profile, required)
    if profile["source"] not in ("synthetic", "analog_bench"):
        raise ProfileError("Source must be synthetic or analog_bench")
    keys(profile["pins"], ("output", "lo_plus", "lo_minus"))
    pins = profile["pins"]
    # Classic ESP32 ADC1 pins; avoid ADC2 contention when Wi-Fi is enabled.
    for pin in pins.values():
        integer(pin, 32, 39)
        if pin not in (32, 33, 34, 35, 36, 39):
            raise ProfileError("Use a classic ESP32 ADC1 input pin")
    if len(set(pins.values())) != 3:
        raise ProfileError("Pins must be distinct")
    integer(profile["sample_hz"], 500, 500)
    integer(profile["serial_baud"], 57600, 2000000)
    port = text(profile["serial_port"])
    if (not re.fullmatch(r"COM[1-9][0-9]*|/dev/[A-Za-z0-9_.:+/-]+", port, re.I)
            or any(part in ("", ".", "..") for part in port.split("/")[1:])):
        raise ProfileError("Select the exact OS serial port")

    if not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", text(profile["client_id"])):
        raise ProfileError("Client ID must be an explicit bench identifier")
    bt = profile["bluetooth"]
    keys(bt, ("enabled", "name"))
    boolean(bt["enabled"])
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", text(bt["name"])):
        raise ProfileError("Invalid Bluetooth bench name")
    mqtt = profile["mqtt"]
    if not isinstance(mqtt, dict):
        raise ProfileError("Expected MQTT object")
    enabled = boolean(mqtt.get("enabled"))
    ca = ""
    ca_path = ""
    if not enabled:
        keys(mqtt, ("enabled",))
    else:
        keys(mqtt, ("enabled", "host", "port", "tls", "topic", "username",
                    "password", "ca_file", "wifi_ssid", "wifi_password"))
        if mqtt["tls"] is not True:
            raise ProfileError("MQTT requires TLS")
        try:
            address = ipaddress.IPv4Address(text(mqtt["host"]))
        except ipaddress.AddressValueError:
            raise ProfileError("MQTT requires a private IPv4 literal") from None
        if not any(address in ipaddress.IPv4Network(net)
                   for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
            raise ProfileError("MQTT requires an RFC1918 private address")
        integer(mqtt["port"], 1, 65535)
        if not re.fullmatch(r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*", text(mqtt["topic"])):
            raise ProfileError("MQTT topic must be explicit without wildcards")
        for field in ("username", "password", "wifi_ssid", "wifi_password"):
            text(mqtt[field])
        path = Path(text(mqtt["ca_file"]))
        if not path.is_absolute():
            path = profile_dir / path
        try:
            ca = path.read_text(encoding="ascii")
            ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=ca)
        except (OSError, ValueError, UnicodeError, ssl.SSLError):
            raise ProfileError("CA file must contain valid PEM CA certificates") from None
        if "PRIVATE KEY" in ca or len(ca) > 65536:
            raise ProfileError("CA file must contain only public CA certificates")
        ca_path = str(path.resolve())
    return ca, ca_path


def render(profile, ca, ca_path):
    mqtt, bt = profile["mqtt"], profile["bluetooth"]
    enabled = mqtt["enabled"]
    values = {
        "SOURCE_SYNTHETIC": profile["source"] == "synthetic",
        "PIN_OUTPUT": profile["pins"]["output"],
        "PIN_LO_PLUS": profile["pins"]["lo_plus"],
        "PIN_LO_MINUS": profile["pins"]["lo_minus"],
        "SAMPLE_HZ": profile["sample_hz"],
        "SERIAL_BAUD": profile["serial_baud"],
        "CLIENT_ID": profile["client_id"],
        "BLUETOOTH_ENABLED": bt["enabled"], "BLUETOOTH_NAME": bt["name"],
        "MQTT_ENABLED": enabled, "MQTT_PORT": mqtt.get("port", 8883),
        "MQTT_HOST": mqtt.get("host", ""), "MQTT_TOPIC": mqtt.get("topic", ""),
        "MQTT_USERNAME": mqtt.get("username", ""), "MQTT_PASSWORD": mqtt.get("password", ""),
        "WIFI_SSID": mqtt.get("wifi_ssid", ""), "WIFI_PASSWORD": mqtt.get("wifi_password", ""),
        "MQTT_CA": ca,
    }
    def literal(value):
        return str(int(value)) if isinstance(value, (bool, int)) else json.dumps(value)
    header = "// Generated local bench configuration. Do not commit.\n#pragma once\n"
    header += "".join(f"#define BENCH_{key} {literal(value)}\n" for key, value in values.items())
    env = {
        "PULSEAI_SERIAL_PORT": profile["serial_port"],
        "PULSEAI_SERIAL_BAUD": profile["serial_baud"],
        "PULSEAI_SERIAL_TIMEOUT_MS": profile.get("serial_timeout_ms", 1000),
        "PULSEAI_DEVICE_HZ": profile["sample_hz"],
        "PULSEAI_MQTT_TOPIC": mqtt.get("topic", ""),
        "PULSEAI_MQTT_HOST": mqtt.get("host", ""),
        "PULSEAI_MQTT_PORT": mqtt.get("port", 8883),
        "PULSEAI_MQTT_TLS": int(enabled),
        "PULSEAI_MQTT_USERNAME": mqtt.get("username", ""),
        "PULSEAI_MQTT_PASSWORD": mqtt.get("password", ""),
        "PULSEAI_MQTT_CA_FILE": ca_path,
    }
    settings = "# Local python-dotenv settings; do not source in a shell.\n"
    settings += "".join(f"{key}={literal(value)}\n" for key, value in env.items())
    return header, settings


def write_local(name, content):
    target = LOCAL / name
    if target.is_symlink() or (target.exists() and not target.is_file()):
        raise ProfileError("Unsafe local output path")
    fd, temporary = tempfile.mkstemp(dir=LOCAL, prefix=".profile-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            check_local_access(Path(temporary))
            stream.write(content)
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def load(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ProfileError("Duplicate profile field")
            result[key] = value
        return result
    try:
        return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ProfileError("Cannot read profile JSON") from None


def check_local_access(*paths, initialize=False):
    """Only initialize a new empty directory. Never rewrite existing Windows ACLs."""
    for path in paths:
        info = path.lstat()
        if (path.is_symlink() or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or (not path.is_dir() and (not path.is_file() or info.st_nlink != 1))):
            raise ProfileError("Private configuration requires direct local paths")
    if os.name != "nt":
        for path in paths:
            os.chmod(path, 0o700 if path.is_dir() else 0o600)
        return
    command = r"""
$ErrorActionPreference = 'Stop'
$sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
$allowed = @($sid.Value, 'S-1-5-18', 'S-1-5-32-544')
foreach ($path in ($env:BENCH_PATHS | ConvertFrom-Json)) {
    $item = Get-Item -LiteralPath $path -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { exit 4 }
    if ($env:BENCH_INIT -eq '1') {
        if (!$item.PSIsContainer -or (Get-ChildItem -LiteralPath $path -Force)) { exit 5 }
        $acl = New-Object System.Security.AccessControl.DirectorySecurity
        $acl.SetAccessRuleProtection($true,$false)
        $rule = [Security.AccessControl.FileSystemAccessRule]::new(
            $sid,'FullControl','ContainerInherit, ObjectInherit','None','Allow')
        $acl.AddAccessRule($rule)
        $item.SetAccessControl($acl)
    }
    $acl = $item.GetAccessControl()
    if ($allowed -notcontains $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value) { exit 6 }
    $rules = @($acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]))
    if (!$rules.Count) { exit 7 }
    foreach ($rule in $rules) {
        if ($rule.AccessControlType -eq 'Allow' -and $allowed -notcontains $rule.IdentityReference.Value) {
            exit 8
        }
    }
}
"""
    exe = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    try:
        subprocess.run([str(exe), "-NoProfile", "-NonInteractive", "-Command", command],
                       env=dict(os.environ, BENCH_PATHS=json.dumps([str(x.absolute()) for x in paths]),
                                BENCH_INIT=str(int(initialize))),
                       capture_output=True, check=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.SubprocessError:
        raise ProfileError("Private Windows permissions required") from None


def init_private():
    LOCAL.mkdir(mode=0o700, exist_ok=False)
    check_local_access(LOCAL, initialize=True)
    template = load(HARDWARE / "firmware_profile.example.json")
    # An example path can name a real, unrelated device on the operator's host.
    template["serial_port"] = ""
    write_local("profile.json", json.dumps(template, indent=2) + "\n")
    check_local_access(LOCAL / "profile.json")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--init-private", action="store_true", help="Create a new private profile directory")
    group.add_argument("--validate", type=Path, help="Validate JSON without generating files")
    args = parser.parse_args()
    try:
        if args.init_private:
            init_private()
            print("Private synthetic template created. Edit the port before use.")
            return 0
        if args.validate:
            validate(load(args.validate), args.validate.resolve().parent)
            print("Bench profile valid; no files generated.")
            return 0
        if LOCAL.is_symlink() or not LOCAL.is_dir():
            raise ProfileError("Create the ignored hardware/local directory first")
        if (LOCAL / "profile.json").is_symlink():
            raise ProfileError("Local profile must not be a symlink")
        check_local_access(LOCAL, LOCAL / "profile.json")
        profile = load(LOCAL / "profile.json")
        ca, ca_path = validate(profile, LOCAL)
        header, settings = render(profile, ca, ca_path)
        # Check both destinations before replacing either file.
        for name in ("firmware_profile.h", "backend.env"):
            path = LOCAL / name
            if path.is_symlink() or (path.exists() and not path.is_file()):
                raise ProfileError("Unsafe local output path")

        write_local("firmware_profile.h", header)
        write_local("backend.env", settings)
        print("Local bench configuration generated; values withheld.")
        return 0
    except (ProfileError, OSError):
        print("Bench profile rejected; check schema, rate, private transport and local paths.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
