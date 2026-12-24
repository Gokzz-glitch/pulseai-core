#!/usr/bin/env python3
"""Provision, rotate, revoke and list PULSEAI device identities (A14, GAP-06).

One identity = one device id that is used three ways, so a captured credential is
limited to a single device:

  * the HMAC key the backend verifies every frame with (keys file, PULSEAI_DEVICE_KEYS_FILE),
  * the MQTT username (the broker ACL lets it publish only to pulseai/<device_id>/ecg),
  * a random MQTT password (only its mosquitto hash is stored on the broker).

    # the backend's own read-only broker user (once per broker)
    scripts/provision_device.py --passwd-file /etc/mosquitto/passwd --backend-user

    # new device: key file entry + firmware header + broker passwd line + ACL stanza
    scripts/provision_device.py --keys-file /etc/pulseai/device_keys.json \\
        --passwd-file /etc/mosquitto/passwd --device-id device-01 --secrets-h hardware/secrets.h \\
        --mqtt-host broker.example.org --ca-file deploy/secrets/ca/ca.crt
    scripts/provision_device.py --keys-file ... --list
    scripts/provision_device.py --keys-file ... --passwd-file ... --revoke device-01
    scripts/provision_device.py --keys-file ... --device-id device-01 --rotate

The key and the MQTT password are shown once (stdout, or the 0600 --secrets-h file) and are
not recoverable from the key file listing. hardware/secrets.h must never be committed.
Standard library only; no network.
"""
from __future__ import annotations

import argparse
import base64
import datetime as _dt
import hashlib
import json
import os
import re
import secrets
import stat
import sys
import tempfile
from pathlib import Path
from typing import Dict, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
from device_auth import DEVICE_ID_RE, DeviceKey, KeyStoreError, parse_key_file_text  # noqa: E402

try:  # POSIX advisory lock so two provisioning runs cannot interleave
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore

BACKEND_USER = "pulseai-backend"          # reserved: read-only broker user for the backend
RESERVED_IDS = {BACKEND_USER, "admin", "root", "mosquitto"}
MOSQ_ITERATIONS = 101                      # mosquitto 2.x PBKDF2-SHA512 default
MOSQ_SALT_BYTES = 12


class ProvisionError(Exception):
    pass


def now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---- files ----------------------------------------------------------------------------------
class _Lock:
    def __init__(self, path: str):
        self.path = path + ".lock"
        self.fh = None

    def __enter__(self):
        if fcntl is not None:
            fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
            self.fh = os.fdopen(fd, "w")
            fcntl.flock(self.fh, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        if self.fh is not None:
            fcntl.flock(self.fh, fcntl.LOCK_UN)
            self.fh.close()


def atomic_write(path: str, text: str, default_mode: int = 0o600) -> None:
    """Write via a temp file in the same directory, fsync, rename. Keeps an existing file's mode/owner."""
    path = os.path.abspath(path)
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    mode, owner = default_mode, None
    try:
        st = os.stat(path)
        mode, owner = stat.S_IMODE(st.st_mode), (st.st_uid, st.st_gid)
    except FileNotFoundError:
        pass
    fd, tmp = tempfile.mkstemp(prefix=".prov-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if owner is not None and hasattr(os, "chown"):
            st = os.stat(tmp)
            if (st.st_uid, st.st_gid) != owner:
                try:  # only root can change the owner; the group is kept so a 0640 file stays readable
                    os.chown(tmp, owner[0] if os.geteuid() == 0 else -1, owner[1])
                except OSError:
                    print(f"WARNING: could not keep group {owner[1]} on {path}; check that its reader still can read it",
                          file=sys.stderr)
        os.chmod(tmp, mode)  # after chown, which may clear mode bits
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    try:  # make the rename durable
        dfd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError:
        pass


def load_keys_raw(path: str) -> Dict[str, dict]:
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as fh:
        raw = json.load(fh)
    if not isinstance(raw, dict):
        raise ProvisionError(f"{path} is not a JSON object")
    return raw


def save_keys(path: str, raw: Dict[str, dict]) -> None:
    text = json.dumps(raw, indent=2, sort_keys=True) + "\n"
    try:
        parse_key_file_text(text)  # never write a file the backend would refuse
    except KeyStoreError as exc:
        raise ProvisionError(f"refusing to write an invalid key file: {exc}") from None
    atomic_write(path, text)
    if os.name == "posix" and stat.S_IMODE(os.stat(path).st_mode) & 0o027:
        print(f"WARNING: {path} is too open; production refuses it. chmod 600 (or 640 with a group).", file=sys.stderr)


# ---- mosquitto passwd -----------------------------------------------------------------------
def mosquitto_hash(password: str, salt: Optional[bytes] = None) -> str:
    """`$7$101$<b64 salt>$<b64 PBKDF2-HMAC-SHA512>`: the mosquitto 2.x password-file hash."""
    salt = salt if salt is not None else secrets.token_bytes(MOSQ_SALT_BYTES)
    digest = hashlib.pbkdf2_hmac("sha512", password.encode("utf-8"), salt, MOSQ_ITERATIONS, 64)
    return "$7$%d$%s$%s" % (MOSQ_ITERATIONS, base64.b64encode(salt).decode(), base64.b64encode(digest).decode())


def mosquitto_check(password: str, hashed: str) -> bool:
    try:
        tag, iters, salt_b64, hash_b64 = hashed.split("$")[1:]
        if tag != "7":
            return False
        digest = hashlib.pbkdf2_hmac("sha512", password.encode("utf-8"), base64.b64decode(salt_b64), int(iters), 64)
        return secrets.compare_digest(digest, base64.b64decode(hash_b64))
    except (ValueError, TypeError):
        return False


def update_passwd(path: str, user: str, hashed: Optional[str]) -> None:
    """Set (hashed) or remove (None) the line for `user`; other lines are left untouched."""
    lines = []
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as fh:
            lines = [ln.rstrip("\n") for ln in fh if ln.strip()]
    lines = [ln for ln in lines if ln.split(":", 1)[0] != user]
    if hashed is not None:
        lines.append(f"{user}:{hashed}")
    atomic_write(path, "\n".join(lines) + ("\n" if lines else ""))


# ---- output blocks --------------------------------------------------------------------------
CA_PLACEHOLDER = "-----BEGIN CERTIFICATE-----\nPASTE_YOUR_BROKER_CA_CERTIFICATE_HERE\n-----END CERTIFICATE-----\n"
PEM_RE = re.compile(r"-----BEGIN CERTIFICATE-----\n[A-Za-z0-9+/=\n]+-----END CERTIFICATE-----\n")


def read_ca(path: str) -> str:
    """The certificate(s) in a PEM file, nothing else. Refuses a file that holds a private key."""
    with open(path, "r", encoding="ascii", errors="replace") as fh:
        text = fh.read().replace("\r\n", "\n")
    if "PRIVATE KEY" in text:
        raise ProvisionError(f"{path} holds a private key; give the CA certificate (ca.crt), never ca.key")
    certs = PEM_RE.findall(text if text.endswith("\n") else text + "\n")
    if not certs:
        raise ProvisionError(f"{path} holds no PEM certificate")
    return "".join(certs)


def firmware_header(device_id: str, key: bytes, mqtt_password: str, host: str, port: int, ca_pem: str = CA_PLACEHOLDER) -> str:
    """hardware/secrets.h for one board: every setting the sketch reads, under the names it uses
    (tests/test_firmware_settings.py compares the two)."""
    pem = " \\\n".join(f'"{line}\\n"' for line in ca_pem.splitlines())
    return (
        f"// hardware/secrets.h - generated by scripts/provision_device.py for {device_id} on {now_iso()}.\n"
        "// SECRET. Never commit this file (it is in .gitignore). One file per device; do not copy it to another board.\n"
        "#pragma once\n"
        "// Fill in the Wi-Fi of the place the device is used in. Until then it neither samples nor publishes.\n"
        '#define PULSEAI_WIFI_SSID "YOUR_WIFI_SSID"\n'
        '#define PULSEAI_WIFI_PASSWORD "YOUR_WIFI_PASSWORD"\n'
        f'#define PULSEAI_MQTT_HOST "{host}"\n'
        f"#define PULSEAI_MQTT_PORT {port}\n"
        f'#define PULSEAI_MQTT_USER "{device_id}"   // must equal the device id: the broker ACL uses %u\n'
        f'#define PULSEAI_MQTT_PASSWORD "{mqtt_password}"\n'
        f'#define PULSEAI_DEVICE_ID "{device_id}"   // the sketch publishes to pulseai/{device_id}/ecg\n'
        "// HMAC-SHA256 key for frame v2 (same as key_hex in the backend key file).\n"
        f'#define PULSEAI_DEVICE_KEY_HEX "{key.hex()}"\n'
        "// The CA that signed the broker's certificate.\n"
        f"#define PULSEAI_MQTT_CA_CERT \\\n{pem}\n"
    )


def acl_stanza(device_id: str) -> str:
    return (
        f"# {device_id}: deploy/mosquitto/acl.conf already grants this through `pattern write pulseai/%u/ecg`.\n"
        "# Explicit form, for a broker config that does not use the pattern line:\n"
        f"user {device_id}\n"
        f"topic write pulseai/{device_id}/ecg\n"
    )


# ---- commands -------------------------------------------------------------------------------
def _write_secrets_h(path: str, header: str, force: bool) -> None:
    flags = os.O_WRONLY | os.O_CREAT | (os.O_TRUNC if force else os.O_EXCL)
    try:
        fd = os.open(path, flags, 0o600)
    except FileExistsError:
        raise ProvisionError(f"{path} exists; pass --force to overwrite (nothing was changed)") from None
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(header)


def cmd_add(args, rotate: bool) -> int:
    dev = args.device_id
    if not DEVICE_ID_RE.fullmatch(dev) or dev in RESERVED_IDS:
        raise ProvisionError("device id must match [A-Za-z0-9_-]{1,32} and not be a reserved name")
    ca_pem = read_ca(args.ca_file) if args.ca_file else CA_PLACEHOLDER
    mqtt_pw = secrets.token_urlsafe(24)
    wrote_header = False
    with _Lock(args.keys_file):
        raw = load_keys_raw(args.keys_file)
        exists = dev in raw
        if exists and not rotate:
            raise ProvisionError(f"{dev} already exists; use --rotate to replace its key or --revoke to disable it")
        if rotate and not exists:
            raise ProvisionError(f"{dev} does not exist; provision it without --rotate")
        used = {bytes.fromhex(v["key_hex"]) for v in raw.values() if isinstance(v, dict) and "key_hex" in v}
        while True:
            key = secrets.token_bytes(32)
            if key not in used and len(set(key)) >= 8:
                break
        header = firmware_header(dev, key, mqtt_pw, args.mqtt_host, args.mqtt_port, ca_pem)
        try:
            # The secrets file goes first: if it cannot be written (exists, no permission) nothing
            # else changes, so a key is never persisted without the operator ever seeing it.
            if args.secrets_h:
                _write_secrets_h(args.secrets_h, header, args.force)
                wrote_header = True
            entry = dict(raw.get(dev, {})) if rotate else {}
            entry.update({"key_hex": key.hex(), "enabled": True, "note": args.note or entry.get("note", "")})
            entry.setdefault("created", now_iso())
            if rotate:
                entry["rotated"] = now_iso()
                entry.pop("revoked", None)
            raw[dev] = entry
            save_keys(args.keys_file, raw)
            if args.passwd_file:
                with _Lock(args.passwd_file):
                    update_passwd(args.passwd_file, dev, mosquitto_hash(mqtt_pw))
        except BaseException:
            if wrote_header:
                os.unlink(args.secrets_h)
            raise
    verb = "rotated" if rotate else "provisioned"
    print(f"{verb} {dev}: key file {args.keys_file} updated (atomic write)", file=sys.stderr)
    if args.secrets_h:
        print(f"firmware header written to {args.secrets_h} (0600). Do not commit it.", file=sys.stderr)
    else:
        print("--- firmware header (shown once; save as hardware/secrets.h, never commit) ---", file=sys.stderr)
        print(header)
    todo = ["the Wi-Fi name and password"]
    todo += ["the broker's CA certificate (or run again with --ca-file)"] if not args.ca_file else []
    todo += ["the broker's host name (or run again with --mqtt-host)"] if args.mqtt_host.startswith("YOUR_") else []
    print("still to fill in before flashing: " + "; ".join(todo), file=sys.stderr)
    if args.passwd_file:
        print(f"broker passwd line for {dev} written to {args.passwd_file}; SIGHUP or restart mosquitto to load it.", file=sys.stderr)
    else:
        print("--- mosquitto passwd line (append to the broker's password_file) ---", file=sys.stderr)
        print(f"{dev}:{mosquitto_hash(mqtt_pw)}")
    print("--- ACL stanza ---", file=sys.stderr)
    print(acl_stanza(dev), file=sys.stderr)
    return 0


def cmd_backend(args) -> int:
    if not args.passwd_file:
        raise ProvisionError("--backend-user needs --passwd-file")
    pw = secrets.token_urlsafe(32)
    with _Lock(args.passwd_file):
        update_passwd(args.passwd_file, BACKEND_USER, mosquitto_hash(pw))
    print(f"broker user {BACKEND_USER} written to {args.passwd_file} (read-only on pulseai/+/ecg per acl.conf).", file=sys.stderr)
    print("Backend settings (shown once; put them in the backend's secret store, not in git):", file=sys.stderr)
    print(f"PULSEAI_MQTT_USERNAME={BACKEND_USER}")
    print(f"PULSEAI_MQTT_PASSWORD={pw}")
    return 0


def cmd_revoke(args) -> int:
    dev = args.revoke
    with _Lock(args.keys_file):
        raw = load_keys_raw(args.keys_file)
        if dev not in raw:
            raise ProvisionError(f"{dev} is not in {args.keys_file}")
        raw[dev]["enabled"] = False
        raw[dev]["revoked"] = now_iso()
        save_keys(args.keys_file, raw)
    if args.passwd_file:
        with _Lock(args.passwd_file):
            update_passwd(args.passwd_file, dev, None)
    print(f"revoked {dev}: backend refuses its frames within the reload interval (default 2 s, or on SIGHUP).", file=sys.stderr)
    print("Already-connected broker sessions are not necessarily dropped by a passwd reload: restart the broker to be sure.", file=sys.stderr)
    return 0


def cmd_list(args) -> int:
    with open(args.keys_file, "r", encoding="utf-8") as fh:
        keys = parse_key_file_text(fh.read())
    print(f"{'device':<34}{'enabled':<9}{'fingerprint':<13}{'created':<22}note")
    for dev in sorted(keys):
        k: DeviceKey = keys[dev]
        print(f"{dev:<34}{str(k.enabled).lower():<9}{k.fingerprint:<13}{k.created:<22}{k.note}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Provision PULSEAI device identities (key, broker user, ACL).")
    p.add_argument("--keys-file", default=os.environ.get("PULSEAI_DEVICE_KEYS_FILE"),
                   help="backend key file (default: $PULSEAI_DEVICE_KEYS_FILE)")
    p.add_argument("--passwd-file", help="mosquitto password_file to update (optional)")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--device-id", help="provision a new device with this id")
    g.add_argument("--backend-user", action="store_true", help=f"create/replace the read-only broker user {BACKEND_USER}")
    g.add_argument("--revoke", metavar="DEVICE_ID", help="disable a device (and remove its broker user)")
    g.add_argument("--list", action="store_true", help="list devices (never prints keys)")
    p.add_argument("--rotate", action="store_true", help="with --device-id: replace the key of an existing device")
    p.add_argument("--note", default="", help="free-text note stored with the device")
    p.add_argument("--secrets-h", help="write the firmware header here (0600) instead of printing it")
    p.add_argument("--force", action="store_true", help="allow --secrets-h to overwrite")
    p.add_argument("--mqtt-host", default="YOUR_PRIVATE_BROKER_HOST", help="host written into the firmware header")
    p.add_argument("--mqtt-port", type=int, default=8883)
    p.add_argument("--ca-file", help="CA certificate (PEM) of the broker, written into the firmware header "
                                     "(Docker stack: deploy/secrets/ca/ca.crt)")
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if not args.keys_file and not args.backend_user:
        print("error: --keys-file (or PULSEAI_DEVICE_KEYS_FILE) is required", file=sys.stderr)
        return 2
    try:
        if args.backend_user:
            return cmd_backend(args)
        if args.list:
            return cmd_list(args)
        if args.revoke:
            return cmd_revoke(args)
        return cmd_add(args, rotate=args.rotate)
    except (ProvisionError, KeyStoreError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
