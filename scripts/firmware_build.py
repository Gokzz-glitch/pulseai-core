#!/usr/bin/env python3
"""Compile the ESP32 sketch with the pinned tools and run its MAC self-test in Espressif's emulator.

    python scripts/firmware_build.py [--cache DIR]

A check, not a way to flash a board (hardware/README.md has those steps). It builds with made-up settings and throws the
programs away. Fails if a variant does not compile, the compiler warns about the sketch, or the self-test does not print
the MAC in docs/protocol/frame-v2.md. Versions and checksums: hardware/toolchain.json. Linux x86_64; downloads about 330 MB the
first time and needs 2 GB of disk. The emulator needs these Debian packages: libslirp0 libpixman-1-0 libgcrypt20 libsdl2-2.0-0

The emulator has no ADC and no Wi-Fi: the program prints the self-test and stops there. Its watchdog timers are switched off,
so code that blocks for too long is not noticed here. Not tested by this: a real board.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

import provision_device

ROOT = Path(__file__).resolve().parents[1]
SKETCH = ROOT / "hardware" / "AD8232_ESP32_MQTT.ino"
PINS = ROOT / "hardware" / "toolchain.json"
KAT_MAC = "7ee913e7cc38bfa9124787d48dfa60ab"

# The emulated watchdog counts real time and the emulated chip is slower than a real one, so it fired in most starts (the one
# traced was reading the flash in Espressif's start-up code). The crash text said "Cache error", because the emulator lacks
# the register that names the watchdog.
# https://github.com/espressif/esp-toolchain-docs/blob/main/qemu/esp32/README.md#disabling-the-watchdogs
WATCHDOG_OFF = ("-global", "driver=timer.esp32.timg,property=wdt_disable,value=true")
FIRST_LINE = "PulseAI ECG front end"        # what setup() prints first

# name, settings file, compiler flag, board options
VARIANTS = (
    ("as provisioned", "provisioned", "", ""),
    ("self-test", "provisioned", "-DPULSEAI_SELFTEST", "FlashMode=dio"),     # the emulator cannot do the default QIO mode
    ("bench outputs", "example", "-DPULSEAI_LEGACY_OUTPUTS=1", "PartitionScheme=huge_app"),
)


def fetch(entry, folder):
    """Download once; the checksum decides, also for a file that is already there."""
    path = folder / entry["url"].rsplit("/", 1)[1]
    for attempt in range(3):
        if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == entry["sha256"]:
            return path
        if attempt == 2:
            break
        with urllib.request.urlopen(entry["url"], timeout=120) as r, open(path, "wb") as f:
            shutil.copyfileobj(r, f)
    path.unlink(missing_ok=True)
    raise SystemExit(f"FAIL: {entry['url']} does not have the pinned checksum")


def board_index(pins):
    """The part of Espressif's package index this board needs. arduino-cli checks each download against it."""
    def archive(e):
        return {"url": e["url"], "archiveFileName": e["url"].rsplit("/", 1)[1], "checksum": "SHA-256:" + e["sha256"],
                "size": str(e["size"])}
    core = pins["core"]
    return {"packages": [{
        "name": "esp32", "maintainer": "Espressif Systems", "websiteURL": "", "email": "", "help": {"online": ""},
        "platforms": [{"name": "esp32", "architecture": "esp32", "version": core["version"], "category": "ESP32",
                       "help": {"online": ""}, "boards": [{"name": "ESP32 Dev Board"}], **archive(core),
                       "toolsDependencies": [{"packager": "esp32", "name": t["name"], "version": t["version"]}
                                             for t in pins["tools"]]}],
        "tools": [{"name": t["name"], "version": t["version"], "systems": [{"host": "x86_64-pc-linux-gnu", **archive(t)}]}
                  for t in pins["tools"]]}]}


def install(pins, cache):
    """Returns the arduino-cli command and the emulator."""
    downloads = cache / "downloads"
    downloads.mkdir(parents=True, exist_ok=True)
    tools = cache / hashlib.sha256(PINS.read_bytes()).hexdigest()[:12]       # other pins, other folder
    cli = [str(tools / "arduino-cli"), "--config-file", str(tools / "cli.yaml")]
    qemu = tools / "qemu" / "bin" / "qemu-system-xtensa"
    if (tools / "complete").exists():
        return cli, qemu
    shutil.rmtree(tools, ignore_errors=True)
    (tools / "user" / "libraries").mkdir(parents=True)
    with tarfile.open(fetch(pins["arduino_cli"], downloads)) as t:
        t.extract("arduino-cli", tools, filter="data")
    with tarfile.open(fetch(pins["emulator"], downloads)) as t:
        t.extractall(tools, filter="data")
    with zipfile.ZipFile(fetch(pins["library"], downloads)) as z:
        z.extractall(tools / "user" / "libraries")
    (tools / "package_esp32_index.json").write_text(json.dumps(board_index(pins)))
    (tools / "cli.yaml").write_text(json.dumps({          # JSON is YAML
        "board_manager": {"additional_urls": [f"file://{tools}/package_esp32_index.json"]},
        "directories": {"data": f"{tools}/data", "downloads": f"{tools}/staging", "user": f"{tools}/user"},
        "updater": {"enable_notification": False}}))
    for cmd in (["core", "update-index"], ["core", "install", f"esp32:esp32@{pins['core']['version']}"]):
        r = subprocess.run(cli + cmd, capture_output=True, text=True, timeout=1500)
        if r.returncode:
            raise SystemExit(f"FAIL: arduino-cli {' '.join(cmd)}\n{r.stdout[-1500:]}\n{r.stderr[-1500:]}")
    shutil.rmtree(tools / "staging", ignore_errors=True)
    (tools / "complete").touch()
    return cli, qemu


def settings(kind):
    if kind == "example":
        return (ROOT / "hardware" / "secrets.h.example").read_text()
    pem = "-----BEGIN CERTIFICATE-----\nQUJD\n-----END CERTIFICATE-----\n"
    return provision_device.firmware_header("device-01", bytes(range(1, 33)), "not-a-password", "broker.example.org", 8883, pem)


def build(cli, board, work, name, kind, flag, options):
    sketch = work / SKETCH.stem
    sketch.mkdir(exist_ok=True)
    shutil.copy(SKETCH, sketch)
    (sketch / "secrets.h").write_text(settings(kind))
    out = work / re.sub(r"\W", "-", name)
    cmd = cli + ["compile", "--fqbn", f"{board}:{options}" if options else board, "--warnings", "all", "--build-path", str(out)]
    if flag:
        cmd += ["--build-property", f"build.extra_flags={flag}"]
    r = subprocess.run(cmd + [str(sketch)], capture_output=True, text=True, timeout=900)
    text = r.stdout + r.stderr
    warnings = [ln for ln in text.splitlines() if SKETCH.name in ln and "warning:" in ln]
    if r.returncode or warnings:
        print(f"FAIL  {name}: " + ("the compiler warns about the sketch" if warnings else "does not compile"))
        print("\n".join(warnings) or text[-4000:])
        return None
    size = re.search(r"uses (\d+) bytes \((\d+)%\)", text)
    print(f"PASS  {name}: compiles without a warning, {size.group(1)} bytes ({size.group(2)} % of the program space)")
    return out / f"{SKETCH.name}.merged.bin"


def emulate(qemu, image, work):
    """Start the program once. Returns what it printed, up to the self-test's line or a crash."""
    log = work / "uart.log"
    log.write_text("")
    with open(work / "qemu.log", "w") as err:
        p = subprocess.Popen([str(qemu), "-nographic", "-machine", "esp32", "-drive", f"file={image},if=mtd,format=raw",
                              "-serial", f"file:{log}", "-monitor", "none", *WATCHDOG_OFF],
                             stdin=subprocess.DEVNULL, stdout=err, stderr=err)
        try:
            end = time.monotonic() + 90
            while time.monotonic() < end and p.poll() is None:
                time.sleep(0.5)
                if re.search(r"SELFTEST mac=.*\n|Rebooting", log.read_text(errors="replace")):
                    break
        finally:
            p.kill()
            p.wait()
    return log.read_text(errors="replace").partition("Rebooting")[0]      # the chip restarts by itself; that does not count


def self_test(qemu, image, work):
    text = emulate(qemu, image, work)
    if "(Cache error)" in text and FIRST_LINE not in text:
        # Still seen in 5 of 181 starts with the watchdog off. The one traced was Espressif's start-up code for core 1.
        print("NOTE  cache error before the sketch's first line; starting the emulator once more\n" + text[:4000])
        text = emulate(qemu, image, work)
    line = re.search(r"SELFTEST mac=(\S+) (PASS|FAIL)", text)
    if line and line.group(1) == KAT_MAC and line.group(2) == "PASS":
        print(f"PASS  self-test in the emulator: MAC {KAT_MAC}")
        return True
    print("FAIL  self-test in the emulator\n" + text[:4000] + (work / "qemu.log").read_text()[-1500:])
    return False


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--cache", type=Path, default=Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "pulseai-firmware")
    args = ap.parse_args(argv)
    pins = json.loads(PINS.read_text())
    cli, qemu = install(pins, args.cache.resolve())
    print(f"esp32 board package {pins['core']['version']}, {pins['library']['name']} {pins['library']['version']}, "
          f"arduino-cli {pins['arduino_cli']['version']}")
    with tempfile.TemporaryDirectory(prefix="pulseai-fw-") as tmp:
        work = Path(tmp)
        images = {v[0]: build(cli, pins["board"], work, *v) for v in VARIANTS}
        ok = all(images.values())
        if images["self-test"]:
            ok = self_test(qemu, images["self-test"], work) and ok
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
