#!/usr/bin/env python3
"""Checks for a running throwaway stack; started by scripts/compose_smoke.sh (standard library only).

Everything goes through the published ports of the frontend and of the HTTPS entrance. The device
part runs `docker run` with the backend image on the broker's network and publishes signed frame-v2
batches over MQTT TLS, the way the firmware does. No secret is printed.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import http.client
import json
import os
import re
import socket
import ssl
import struct
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "backend" / "replay_data" / "cinc2017-replay-pack.json"
AF_RECORD, REGULAR_RECORD = "A01376", "A08144"

# Runs inside the backend image: argv = device id, topic device, fault ("", "bad-mac"), batches (0 = the whole
# strip); stdin = the strip at 300 Hz. 16 batches/s stays under the backend's cap of 20/s (real time is 10/s).
DEVICE = r'''
import json, os, sys, time
import numpy as np
from scipy import signal
import paho.mqtt.client as mqtt
import frames
dev, topic_dev, fault, limit = *sys.argv[1:4], int(sys.argv[4])
key = bytes.fromhex(os.environ["KEY"])
x = np.asarray(json.load(sys.stdin), dtype=float)
x = signal.resample_poly(x, 5, 6)                              # 300 Hz -> 250 Hz, the firmware's rate
adc = [int(v) for v in np.clip(np.round(2048 + 0.6 * x), 0, 4095)]
state = {"rc": None}
c = mqtt.Client(client_id="smoke-" + dev)
c.username_pw_set(dev, os.environ["MQTT_PASS"])
c.tls_set(ca_certs="/ca.crt")
c.on_connect = lambda c, u, f, rc: state.update(rc=rc)
c.connect("broker", 8883, 30)
c.loop_start()
end = time.time() + 10
while state["rc"] is None and time.time() < end: time.sleep(0.05)
if state["rc"] != 0:
    print(json.dumps({"connected": False, "rc": state["rc"]})); sys.exit(0)
boot, n, sent = int.from_bytes(os.urandom(4), "big"), 25, 0
for seq, i in enumerate(range(0, len(adc) - n + 1, n)):
    f = frames.Frame(dev=dev, boot=boot, seq=seq, t0_us=1_000_000 + i * 4000, fs=250, n=n, lo=0, adc=tuple(adc[i:i + n]))
    mac = frames.compute_mac(key if fault != "bad-mac" else b"x" * 32, f)
    if limit and sent >= limit: break
    c.publish(f"pulseai/{topic_dev}/ecg", frames.encode_frame(frames.Frame(**{**f.__dict__, "mac": mac})), qos=1).wait_for_publish(5)
    sent += 1
    time.sleep(1 / 16)
c.disconnect(); c.loop_stop()
print(json.dumps({"connected": True, "sent": sent}))
'''

# The receiver of the alerts: prints each message of Alertmanager on one line.
HOOK = r'''
from http.server import BaseHTTPRequestHandler, HTTPServer
class H(BaseHTTPRequestHandler):
    def do_POST(self):
        print(self.rfile.read(int(self.headers["Content-Length"])).decode())
        self.send_response(200); self.end_headers()
    def log_message(self, *a): pass
HTTPServer(("", 8080), H).serve_forever()
'''

failures = []


def check(name: str, ok: bool, detail: object = "") -> bool:
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail != "" and not ok else ""))
    if not ok:
        failures.append(name)
    return bool(ok)


class Api:
    def __init__(self, url: str):
        u = urllib.parse.urlsplit(url)
        self.host, self.port = u.hostname, u.port

    def call(self, method: str, path: str, body=None, token=None, headers=None):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=60)
        h = {"Accept": "application/json", **(headers or {})}
        data = None
        if body is not None:
            data, h["Content-Type"] = json.dumps(body), "application/json"
        if token:
            h["Authorization"] = "Bearer " + token
        try:
            conn.request(method, path, body=data, headers=h)
            r = conn.getresponse()
            raw = r.read()
        finally:
            conn.close()
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = raw.decode("utf-8", "replace")
        return r.status, parsed, {k.lower(): v for k, v in r.getheaders()}

    def login(self, user: str, password: str, ip: str | None = None) -> str:
        st, body, _ = self.call("POST", "/api/auth/login", {"username": user, "password": password},
                                headers={"X-Forwarded-For": ip} if ip else None)
        if st != 200:
            raise SystemExit(f"sign-in as {user} answered {st}")
        return body["access_token"]


class Ws:
    """Just enough RFC 6455 for this test: text frames, ping, close."""

    def __init__(self, api: Api):
        self.s = socket.create_connection((api.host, api.port), timeout=20)
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall((f"GET /ws HTTP/1.1\r\nHost: {api.host}:{api.port}\r\nUpgrade: websocket\r\n"
                        f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        self.buf = b""
        while b"\r\n\r\n" not in self.buf:
            chunk = self.s.recv(4096)
            if not chunk:
                break
            self.buf += chunk
        head, _, self.buf = self.buf.partition(b"\r\n\r\n")
        want = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        self.ok = head.startswith(b"HTTP/1.1 101") and want.encode() in head
        self.close_code = None

    def _send(self, op: int, data: bytes) -> None:
        mask = os.urandom(4)
        n = len(data)
        ln = bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n)
        self.s.sendall(bytes([0x80 | op]) + ln + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def send(self, obj) -> None:
        self._send(1, json.dumps(obj).encode())

    def _read(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.s.recv(65536)
            if not chunk:
                raise ConnectionError
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def recv(self, timeout: float):
        """Next JSON message, or None when the server closed (close_code) or nothing came in time."""
        end, text = time.monotonic() + timeout, b""
        while True:
            self.s.settimeout(max(0.05, end - time.monotonic()))
            try:
                b0, b1 = self._read(2)
                n = b1 & 127
                if n == 126:
                    n = struct.unpack(">H", self._read(2))[0]
                elif n == 127:
                    n = struct.unpack(">Q", self._read(8))[0]
                data = self._read(n)
            except (TimeoutError, ConnectionError):
                return None
            op = b0 & 15
            if op == 9:
                self._send(10, data)
            elif op == 8:
                self.close_code = struct.unpack(">H", data[:2])[0] if len(data) >= 2 else 1005
                return None
            elif op in (0, 1):
                text += data
                if b0 & 0x80:
                    return json.loads(text)

    def wait(self, want, timeout: float):
        end = time.monotonic() + timeout
        while time.monotonic() < end and self.close_code is None:
            m = self.recv(end - time.monotonic())
            if m is not None and want(m):
                return m
        return None


def sh(*args: str, stdin: str | None = None, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(args, input=stdin, capture_output=True, text=True, timeout=180,
                          env={**os.environ, **(env or {})}, cwd=ROOT)


def record(name: str) -> list:
    rec = next(r for r in json.loads(PACK.read_text())["records"] if r["name"] == name)
    raw = base64.b64decode(rec["samples_b64_int16le"])
    return list(struct.unpack(f"<{len(raw) // 2}h", raw))


class Stack:
    def __init__(self, args):
        self.api, self.name, self.work = Api(args.url), args.name, Path(args.work)
        self.secure_url = args.secure_url
        self.pw = dict(line.split("=", 1) for line in (self.work / "passwords").read_text().split())
        self.state_file = self.work / "state.json"
        self.env = dict(line.split("=", 1) for line in (self.work / ".env").read_text().splitlines()
                        if re.match(r"[A-Z_]+=", line))

    def device(self, dev="smoke-01", topic=None, fault="", batches=0) -> dict:
        # key and broker password come from the firmware header, like on a real board
        header = (self.work / f"{dev}.h").read_text()
        password = re.search(r'PULSEAI_MQTT_PASSWORD "([^"]+)"', header).group(1)
        key = re.search(r'PULSEAI_DEVICE_KEY_HEX "([0-9a-f]{64})"', header).group(1)
        r = sh("docker", "run", "--rm", "-i", "--network", f"{self.name}_devices", "--cap-drop", "ALL", "--read-only",
               "--tmpfs", "/tmp", "-v", f"{self.work}/secrets/ca/ca.crt:/ca.crt:ro",
               "-e", "MQTT_PASS", "-e", "KEY", "-e", "PYTHONPATH=/app", "pulseai-backend:local",
               "python", "-c", DEVICE, dev, topic or dev, fault, str(batches),
               stdin=json.dumps(record(AF_RECORD)), env={"MQTT_PASS": password, "KEY": key})
        if r.returncode != 0:
            return {"error": r.stderr.strip()[-400:]}
        return json.loads(r.stdout.strip().splitlines()[-1])

    def measurement(self, series: str) -> float:
        """One value of the backend's /metrics, read from the Prometheus container with its token."""
        r = sh("docker", "exec", f"{self.name}-prometheus", "sh", "-euc", "wget -q -O - --header "
               "\"Authorization: Bearer $(cat /run/pulseai/metrics_token)\" http://backend:8000/metrics")
        found = [line.rsplit(" ", 1)[1] for line in r.stdout.splitlines() if line.startswith(series + " ")]
        return float(found[0]) if found else float("nan")

    def provision(self, *args: str) -> subprocess.CompletedProcess:
        return sh(sys.executable, "scripts/provision_device.py", "--keys-file", f"{self.work}/secrets/api/device_keys.json",
                  "--passwd-file", f"{self.work}/secrets/broker/passwd", *args)

    def audit_verify(self) -> subprocess.CompletedProcess:
        """scripts/audit_verify.py in a second container, on read-only mounts of the two volumes."""
        return sh("docker", "run", "--rm", "--network", "none", "-v", f"{self.name}-audit:/a:ro", "-v", f"{self.name}-anchor:/r:ro",
                  "-v", f"{ROOT}/scripts/audit_verify.py:/app/scripts/audit_verify.py:ro", "-v", f"{ROOT}/backend:/app/backend:ro",
                  "-e", "PULSEAI_AUDIT_RECEIPT_KEY", "pulseai-backend:local",
                  "python", "/app/scripts/audit_verify.py", "/a", "--receipts", "/r/receipts.jsonl", "--require-receipts",
                  env={"PULSEAI_AUDIT_RECEIPT_KEY": self.env["PULSEAI_AUDIT_RECEIPT_KEY"]})


def phase_main(s: Stack) -> None:
    api = s.api
    st, _, h = api.call("GET", "/")
    check("dashboard page answers 200", st == 200, st)
    for name, want in {"content-security-policy": "frame-ancestors 'none'", "x-content-type-options": "nosniff",
                       "x-frame-options": "DENY", "referrer-policy": "no-referrer"}.items():
        check(f"header {name}", want in h.get(name, ""), h.get(name))
    check("no server version is shown", h.get("server", "nginx") == "nginx", h.get("server"))
    st, body, h = api.call("GET", "/licences.txt")
    check("the licence texts of the dashboard's parts", st == 200 and "SIL OPEN FONT LICENSE" in str(body)
          and h.get("content-type") == "text/plain; charset=utf-8", (st, h.get("content-type"), str(body)[:60]))
    st, body, h = api.call("GET", "/api/health")
    check("health: open, minimal", st == 200 and body["status"] == "ok" and "frames" not in body, body)
    check("API answers carry each security header once", h.get("x-content-type-options") == "nosniff", h)
    for method, path in (("GET", "/api/ecg"), ("GET", "/api/audit/recent"), ("POST", "/api/predict"), ("GET", "/metrics-not")):
        st, body, _ = api.call(method, path, {} if method == "POST" else None)
        want = 200 if path == "/metrics-not" else 401      # unknown paths are the single-page app
        check(f"{method} {path} without sign-in: {want}", st == want, st)
    st, body, _ = api.call("GET", "/docs")
    check("the API's own docs page is not exposed", not (isinstance(body, dict) or "swagger" in str(body).lower()), st)

    operator, admin = api.login("smoke-operator", s.pw["operator"]), api.login("smoke-admin", s.pw["admin"])
    st, _, _ = api.call("GET", "/api/audit/recent", token=operator)
    check("operator cannot read the audit log: 403", st == 403, st)

    # consent and analysis
    strip = {"ecg_window": record(AF_RECORD), "fs": 300, "subject": {"age_years": 60, "implanted_device": "none"}}
    st, _, _ = api.call("POST", "/api/predict", strip, operator)
    check("analysis without consent: 403", st == 403, st)
    notice = api.call("GET", "/api/privacy/notice", token=operator)[1]
    version = notice.get("notice_version") or notice.get("version")
    st, consent, _ = api.call("POST", "/api/consent", {"notice_version": version, "purposes": ["screening"], "accepted": True}, operator)
    check("consent recorded", st in (200, 201) and str(consent.get("consent_id", "")).startswith("c_"), (st, consent))
    cid = consent["consent_id"]
    st, res, _ = api.call("POST", "/api/predict", {**strip, "consent_id": cid}, operator)
    check("public AF recording: POSSIBLE_AF", st == 200 and res.get("category") == "POSSIBLE_AF", (st, res if st != 200 else res.get("category")))
    st, res, _ = api.call("POST", "/api/predict", {**strip, "ecg_window": record(REGULAR_RECORD), "consent_id": cid}, operator)
    check("public normal recording: REGULAR_NO_AF", st == 200 and res.get("category") == "REGULAR_NO_AF", (st, res if st != 200 else res.get("category")))
    st, res, _ = api.call("POST", "/api/predict", {**strip, "consent_id": cid, "subject": {"age_years": 60, "implanted_device": "pacemaker"}}, operator)
    check("person with a pacemaker: refused (422)", st == 422, st)

    # WebSocket and replay
    bad = Ws(api)
    bad.send({"type": "auth", "token": "not-a-token"})
    bad.recv(10)
    check("WebSocket with a bad token: closed 4401", bad.ok and bad.close_code == 4401, bad.close_code)
    ws = Ws(api)
    ws.send({"type": "auth", "token": operator})
    check("WebSocket through nginx: signed in", (ws.recv(10) or {}).get("type") == "auth_ok")
    st, _, _ = api.call("POST", f"/api/replay/start?record={AF_RECORD}&speed=4", token=operator)
    check("replay started", st == 200, st)
    m = ws.wait(lambda m: m.get("type") == "prediction" and m.get("replay_record") == AF_RECORD, 40)
    check("replay result arrives on the WebSocket: POSSIBLE_AF", (m or {}).get("category") == "POSSIBLE_AF", (m or {}).get("category"))

    # a device: signed frames over MQTT TLS
    st, _, _ = api.call("POST", "/api/source?source=MQTT", token=operator)
    check("source switched to MQTT", st == 200, st)
    st, sess, _ = api.call("POST", "/api/patient", {"consent_id": cid, "age_years": 60, "implanted_device": "none", "label": "smoke"}, operator)
    check("patient session registered with the consent", st == 200 and sess.get("consent_verified") is True, (st, sess))
    out = s.device()
    age = s.measurement("seconds_since_last_sample")
    check("device publishes over MQTT TLS", out.get("sent", 0) > 290, out)
    check("the 'no data' clock follows the device", age < 10, age)
    refused = s.measurement('ws_connections_total{outcome="rejected"}')
    check("the WebSocket with a bad token is counted as refused", refused == 1, refused)
    m = ws.wait(lambda m: m.get("type") == "prediction" and "replay_record" not in m and m.get("category"), 20)
    check("device strip analysed: POSSIBLE_AF, timing verified",
          (m or {}).get("category") == "POSSIBLE_AF" and (m or {}).get("timing_verified") is True,
          {k: (m or {}).get(k) for k in ("category", "reason", "timing_verified")})
    frames = lambda: api.call("GET", "/api/health", token=operator)[1]["frames"]  # noqa: E731
    before = frames()
    check("the backend knows the device", before["active_device"] == "smoke-01" and before["stream"]["frames_ok"] >= 290, before)
    out = s.device(fault="bad-mac", batches=30)
    after = frames()
    refused = {k: v - before["rejected"].get(k, 0) for k, v in after["rejected"].items()}
    check("frames with a wrong signature are refused", out.get("sent") == 30 and refused == {"auth:bad_mac": 30}
          and after["stream"]["frames_ok"] == before["stream"]["frames_ok"], (out, refused))

    # a second device must not reach the first one's topic
    r = s.provision("--device-id", "smoke-02", "--secrets-h", str(s.work / "smoke-02.h"))
    sh("docker", "kill", "--signal=HUP", f"{s.name}-broker")
    time.sleep(3)
    check("second device provisioned while running", r.returncode == 0, r.stderr[-200:])
    before = after
    out = s.device("smoke-02", topic="smoke-01", batches=30)
    after = frames()
    check("a device cannot publish to another device's topic", out.get("connected") is True and
          after["rejected"] == before["rejected"] and after["stream"]["frames_ok"] == before["stream"]["frames_ok"], (out, after))

    # revocation without a restart: the backend stops at once, the broker after it re-reads its passwords
    r = s.provision("--revoke", "smoke-02")
    time.sleep(3)
    before = frames()
    out = s.device("smoke-02", batches=30)
    after = frames()
    refused = {k: v - before["rejected"].get(k, 0) for k, v in after["rejected"].items() if v != before["rejected"].get(k, 0)}
    check("revoked device: the backend refuses its frames", r.returncode == 0 and out.get("sent") == 30
          and sum(refused.values()) == 30 and after["stream"]["frames_ok"] == before["stream"]["frames_ok"], (out, refused))
    sh("docker", "kill", "--signal=HUP", f"{s.name}-broker")
    time.sleep(3)
    out = s.device("smoke-02", batches=1)
    check("revoked device: the broker refuses its sign-in", out.get("connected") is False, out)

    # removing a user takes effect in the running container
    leaver = api.login("smoke-leaver", s.pw["leaver"])
    ws2 = Ws(api)
    ws2.send({"type": "auth", "token": leaver})
    ws2.recv(10)
    ok = api.call("GET", "/api/ecg", token=leaver)[0] == 200
    r = sh("deploy/scripts/users.sh", "remove", "smoke-leaver")
    time.sleep(3)
    st = api.call("GET", "/api/ecg", token=leaver)[0]
    check("removed user: the open token stops working", ok and r.returncode == 0 and st == 401, (ok, r.stderr[-200:], st))
    ws2.wait(lambda m: False, 15)
    check("removed user: the open WebSocket is closed", ws2.close_code == 4401, ws2.close_code)

    # sign-in throttle: per client address, not one bucket for everyone behind nginx
    a, b = "198.51.100.7", "198.51.100.8"
    codes = [api.call("POST", "/api/auth/login", {"username": "nobody", "password": "wrong"}, headers={"X-Forwarded-For": a})[0]
             for _ in range(8)]
    check("wrong passwords are throttled: 429", codes[0] == 401 and codes[-1] == 429, codes)
    api.login("smoke-operator", s.pw["operator"], ip=b)
    check("another client can still sign in", True)

    st, audit, _ = api.call("GET", "/api/audit/recent?limit=1000", token=admin)
    events = {r.get("event_type") or r.get("event") or r.get("type") for r in audit.get("records", [])}
    check("audit log has the analysis and the session", {"api_predict_call", "patient_session_started"} <= events, sorted(map(str, events)))
    s.state_file.write_text(json.dumps({"consent_id": cid}))


class Pinned(http.client.HTTPSConnection):
    """HTTPS to this machine under the domain's name: checks the certificate for that name against one authority."""

    def __init__(self, url: str, ca: Path):
        u = urllib.parse.urlsplit(url)
        super().__init__(u.hostname, u.port, timeout=30, context=ssl.create_default_context(cafile=str(ca)))

    def connect(self) -> None:
        self.sock = self._context.wrap_socket(socket.create_connection(("127.0.0.1", self.port), 30), server_hostname=self.host)


def https(s: Stack, method: str, path: str, body: bytes | None = None, headers: dict | None = None):
    conn = Pinned(s.secure_url, s.work / "root.crt")
    try:
        conn.request(method, path, body=body, headers=headers or {})
        r = conn.getresponse()
        r.read()
        return r.status, {k.lower(): v for k, v in r.getheaders()}
    finally:
        conn.close()


def phase_tls(s: Stack) -> None:
    domain = urllib.parse.urlsplit(s.secure_url).hostname
    conn = http.client.HTTPConnection("127.0.0.1", int(os.environ["PULSEAI_HTTP_PUBLISHED_PORT"]), timeout=30)
    conn.request("GET", "/x?y=1", headers={"Host": domain})
    r = conn.getresponse()
    check("plain HTTP is sent to HTTPS", r.status == 308 and r.getheader("location") == f"https://{domain}/x?y=1", (r.status, r.getheader("location")))
    st, h = https(s, "GET", "/")
    check("the dashboard over HTTPS, certificate checked", st == 200, st)
    check("browsers are told to stay on HTTPS", "max-age=31536000" in h.get("strict-transport-security", ""), h.get("strict-transport-security"))
    check("not over plain HTTP", "strict-transport-security" not in s.api.call("GET", "/")[2])
    check("policy headers arrive", "frame-ancestors 'none'" in h.get("content-security-policy", ""), h.get("content-security-policy"))
    check("no server name is shown", "server" not in h, h.get("server"))
    st, _ = https(s, "GET", "/api/health")
    check("the API over HTTPS", st == 200, st)
    st, _ = https(s, "POST", "/api/auth/login", b"x" * 1_200_000, {"Content-Type": "application/json"})
    check("more than 1 MB is refused: 413", st == 413, st)

    # The sign-in limit counts by address: it must be the client's own, not the entrance's and not one the client made up.
    https(s, "GET", "/api/health?smoke-secret", headers={"X-Forwarded-For": "203.0.113.9", "User-Agent": "smoke-address"})
    log = sh("docker", "logs", "--tail", "50", f"{s.name}-frontend").stdout
    seen = [line.split(" ", 1)[0] for line in log.splitlines() if "smoke-address" in line]
    own = sh("docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", f"{s.name}-tls").stdout.strip()
    check("the client's address reaches nginx, a made-up one does not", len(seen) == 1 and seen[0] not in ("203.0.113.9", own), (seen, own))
    r = sh("docker", "exec", f"{s.name}-tls", "nc", "-z", "-w", "3", "backend", "8000")
    check("the entrance cannot reach the API past nginx", r.returncode != 0, r.returncode)

    sh("docker", "stop", f"{s.name}-frontend")
    st, _ = https(s, "GET", "/api/health?smoke-secret=1")
    r = sh("docker", "start", f"{s.name}-frontend")
    log = sh("docker", "logs", f"{s.name}-tls")
    log = log.stdout + log.stderr
    check("dashboard down: 502, logged without the query", st == 502 and "/api/health" in log and "smoke-secret" not in log, st)
    end = time.time() + 60
    while r.returncode == 0 and (st := https(s, "GET", "/api/health")[0]) != 200 and time.time() < end:
        time.sleep(0.5)
    check("dashboard back: 200", st == 200, st)


def prometheus(path: str) -> dict:
    st, body, _ = Api(f"http://127.0.0.1:{os.environ['PULSEAI_PROMETHEUS_PORT']}").call("GET", "/api/v1/" + path)
    return body["data"] if st == 200 else {}


def phase_monitoring(s: Stack) -> None:
    end = time.time() + 60       # two scrapes and two evaluations of the rules
    while time.time() < end:
        targets = {t["labels"]["job"]: (t["health"], t["lastError"]) for t in prometheus("targets").get("activeTargets", [])}
        rules = [r for g in prometheus("rules").get("groups", []) for r in g["rules"]]
        if set(targets.values()) == {("up", "")} and rules and all(r["health"] == "ok" for r in rules):
            break
        time.sleep(1)
    check("Prometheus reads the backend (with its token) and Alertmanager",
          targets == {"pulseai": ("up", ""), "alertmanager": ("up", "")}, targets)
    written = re.findall(r"^ +- alert: (\w+)$", (ROOT / "deploy" / "alerts" / "prometheus-rules.yml").read_text(), re.M)
    check(f"all {len(written)} alert rules are loaded and work", written != [] and sorted(r["name"] for r in rules) == sorted(written)
          and all(r["health"] == "ok" for r in rules), [(r["name"], r["health"], r.get("lastError")) for r in rules])
    check("Prometheus knows its Alertmanager", len(prometheus("alertmanagers").get("activeAlertmanagers", [])) == 1)
    bad = [r["name"] for r in rules if r["state"] == "firing"]
    check("no alert on a stack that works", not bad, bad)
    for port in ("PULSEAI_PROMETHEUS_PORT", "PULSEAI_ALERTMANAGER_PORT"):
        st, body, _ = Api(f"http://127.0.0.1:{os.environ[port]}").call("GET", "/")
        check(f"web page on port {os.environ[port]}", st in (200, 302) and (st == 302 or "<html" in str(body).lower()), st)
    st, _, _ = s.api.call("GET", "/metrics")
    st2, _, _ = s.api.call("GET", "/api/metrics")
    log = sh("docker", "logs", f"{s.name}-prometheus").stderr
    check("the token is in no log of Prometheus", bool(log) and s.env["PULSEAI_METRICS_TOKEN"] not in log)
    check("the dashboard's address does not show the measurements", st2 in (401, 403, 404), (st, st2))


def phase_alert(s: Stack) -> None:
    """PulseaiDataStale: 30 s without a sample, for 2 minutes. Nothing is made up for it: the smoke device has stopped."""
    end, got = time.time() + 240, []
    while time.time() < end and not any(a["labels"]["alertname"] == "PulseaiDataStale" for a in got):
        time.sleep(2)
        got = [a for line in sh("docker", "logs", f"{s.name}-hook").stdout.splitlines() if line.strip()
               for a in json.loads(line)["alerts"]]
    names = sorted({a["labels"]["alertname"] for a in got})
    check("the alert 'no data' arrives at the receiver, and no other one", names == ["PulseaiDataStale"], names)
    check("it says what to do and holds no device or person", all(
        set(a["labels"]) <= {"alertname", "severity", "job", "instance"} and a["annotations"]["runbook"].startswith("docs/ops/runbook.md#")
        for a in got), got)


def phase_after(s: Stack) -> None:
    api = s.api
    cid = json.loads(s.state_file.read_text())["consent_id"]
    admin = api.login("smoke-admin", s.pw["admin"])
    r = s.audit_verify()
    check("audit chain and receipts verify offline", r.returncode == 0, (r.stdout + r.stderr)[-300:])
    st, audit, _ = api.call("GET", "/api/audit/recent?limit=1000", token=admin)
    check("the earlier records are still there", any((x.get("event_type") or x.get("event") or x.get("type")) == "api_predict_call"
                                                     for x in audit.get("records", [])), len(audit.get("records", [])))
    st, res, _ = api.call("POST", "/api/predict", {"ecg_window": record(REGULAR_RECORD), "fs": 300, "consent_id": cid,
                                                   "subject": {"age_years": 60, "implanted_device": "none"}}, admin)
    check("the recorded consent is still valid", st == 200 and res.get("category") == "REGULAR_NO_AF", (st, str(res)[:200]))


def main() -> int:
    if sys.argv[1:] == ["--print-hook"]:
        print(HOOK)
        return 0
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--url", required=True)
    ap.add_argument("--secure-url", required=True, help="the HTTPS entrance, under the name in its certificate")
    ap.add_argument("--name", required=True, help="compose project and PULSEAI_NAME")
    ap.add_argument("--work", required=True, help="directory made by compose_smoke.sh")
    ap.add_argument("phase", choices=("main", "tls", "monitoring", "alert", "after-restart", "after-restore"))
    args = ap.parse_args()
    s = Stack(args)
    {"main": phase_main, "tls": phase_tls, "monitoring": phase_monitoring, "alert": phase_alert}.get(args.phase, phase_after)(s)
    print(f"  {len(failures)} failed" if failures else "  all passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
