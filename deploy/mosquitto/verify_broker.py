#!/usr/bin/env python3
"""Start a REAL Mosquitto 2.x with deploy/mosquitto/mosquitto.conf + acl.conf and check what the broker enforces.

  python deploy/mosquitto/verify_broker.py            # needs: mosquitto, openssl, paho-mqtt (backend dependency)

Everything happens in a temp directory on 127.0.0.1 with a throw-away CA and throw-away device credentials.
The production config is used unchanged except: the file paths, the listener port/bind address, and (only when run
as root) `user root`. Exit code 0 only if every check passes; prints one PASS/FAIL line per check.
Stops only the broker process this script started.
"""
import argparse, os, re, shutil, socket, subprocess, sys, tempfile, threading, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""), flush=True)


def sh(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def provision(tmp, *args):
    r = sh([sys.executable, str(ROOT / "scripts/provision_device.py"), "--keys-file", str(tmp / "keys.json"),
            "--passwd-file", str(tmp / "secrets/passwd"), *args])
    if r.returncode:
        raise SystemExit(f"provision_device.py failed: {r.stderr[-300:]}")
    return r.stdout + r.stderr


def connect(mqtt, port, ca, user, pw, cid):
    ev, res = threading.Event(), {}
    c = mqtt.Client(client_id=cid, protocol=mqtt.MQTTv311)
    c.tls_set(ca_certs=str(ca))
    if user is not None:
        c.username_pw_set(user, pw)

    def on_connect(cl, ud, flags, rc):
        res["rc"] = rc
        ev.set()
    c.on_connect = on_connect
    try:
        c.connect("localhost", port, keepalive=30)
    except Exception as e:  # noqa: BLE001 - report, do not crash the whole run
        return f"error:{type(e).__name__}", c
    c.loop_start()
    ev.wait(5)
    return res.get("rc"), c


def subscribe(c, topic):
    ev, out = threading.Event(), {}

    def on_sub(cl, ud, mid, granted):
        out["q"] = list(granted)
        ev.set()
    c.on_subscribe = on_sub
    c.subscribe(topic, qos=1)
    ev.wait(5)
    return out.get("q")


def tls_handshake(port, ca, flag):
    r = sh(["openssl", "s_client", flag, "-connect", f"localhost:{port}", "-CAfile", str(ca), "-verify_return_error"],
           input="", timeout=15)
    out = r.stdout + r.stderr
    if "unknown option" in out or "Unknown option" in out or "unrecognized option" in out:
        return None
    m = re.search(r"New, (TLSv[\d.]+), Cipher is (\S+)", out)
    return bool(m and m.group(2) != "(NONE)")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--keep", action="store_true", help="keep the temp directory (it holds throw-away secrets)")
    args = ap.parse_args()
    mosq = shutil.which("mosquitto")
    if not mosq or not shutil.which("openssl"):
        print("SKIP  mosquitto and/or openssl not installed (apt install mosquitto openssl)")
        return 0
    try:
        import paho.mqtt.client as mqtt
    except ImportError:
        print("SKIP  paho-mqtt not installed")
        return 0
    tmp = Path(tempfile.mkdtemp(prefix="pulseai-broker-"))
    (tmp / "config").mkdir()
    proc = None
    try:
        r = sh(["bash", str(HERE / "gen_certs.sh"), "-o", str(tmp / "secrets"), "-n", "localhost", "-i", "127.0.0.1"])
        check("gen_certs.sh creates CA + server certificate", r.returncode == 0 and (tmp / "secrets/server.crt").exists(),
              r.stderr[-120:] if r.returncode else "")
        be = provision(tmp, "--backend-user")
        be_pw = re.search(r"PULSEAI_MQTT_PASSWORD=(\S+)", be).group(1)
        dev_pw = {}
        for dev in ("device-01", "device-02"):
            provision(tmp, "--device-id", dev, "--secrets-h", str(tmp / f"{dev}.h"), "--mqtt-host", "localhost")
            dev_pw[dev] = re.search(r'PULSEAI_MQTT_PASSWORD "([^"]+)"', (tmp / f"{dev}.h").read_text()).group(1)
        shutil.copy(HERE / "acl.conf", tmp / "config/acl.conf")
        port = free_port()
        conf = (HERE / "mosquitto.conf").read_text()
        conf = conf.replace("/mosquitto/config/", f"{tmp}/config/").replace("/mosquitto/secrets/", f"{tmp}/secrets/")
        conf, n = re.subn(r"(?m)^listener 8883$", f"listener {port} 127.0.0.1", conf)
        assert n == 1, "mosquitto.conf must contain exactly the line 'listener 8883'"
        if os.geteuid() == 0:
            conf += "\nuser root\n"
        (tmp / "mosquitto.conf").write_text(conf)
        log = open(tmp / "broker.log", "w")
        proc = subprocess.Popen([mosq, "-c", str(tmp / "mosquitto.conf")], stdout=log, stderr=subprocess.STDOUT)
        up = False
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                up = True
                break
            except OSError:
                time.sleep(0.1)
        check("mosquitto starts with the production config", up and proc.poll() is None,
              (tmp / "broker.log").read_text()[-200:] if not up else "")
        if not up:
            return 1
        ca = tmp / "secrets/ca.crt"

        # --- authentication -------------------------------------------------------------------
        rc, c = connect(mqtt, port, ca, None, None, "anon-1")
        check("anonymous connection is rejected", rc == 5, f"CONNACK rc={rc}")
        c.loop_stop()
        rc, c = connect(mqtt, port, ca, "device-01", "wrong-password", "bad-1")
        check("wrong password is rejected", rc == 5, f"CONNACK rc={rc}")
        c.loop_stop()
        s = socket.create_connection(("127.0.0.1", port), timeout=3)
        s.sendall(bytes.fromhex("10100004" "4d515454" "0402" "003c" "0004" "616e6f6e"))
        s.settimeout(3)
        try:
            first = s.recv(1)
        except OSError:
            first = b""
        s.close()
        check("plaintext MQTT on the TLS port gets no CONNACK", first != b"\x20", f"first byte={first!r}")
        for flag, label, want in (("-tls1_1", "TLS 1.1", False), ("-tls1_2", "TLS 1.2", True), ("-tls1_3", "TLS 1.3", True)):
            got = tls_handshake(port, ca, flag)
            if got is None:
                print(f"SKIP  {label} probe: this openssl has no {flag} option")
            else:
                check(f"{label} handshake {'accepted' if want else 'refused'}", got == want)

        # --- authorisation (ACL) --------------------------------------------------------------
        rc_b, back = connect(mqtt, port, ca, "pulseai-backend", be_pw, "backend-1")
        rc_1, d1 = connect(mqtt, port, ca, "device-01", dev_pw["device-01"], "device-01")
        rc_2, d2 = connect(mqtt, port, ca, "device-02", dev_pw["device-02"], "device-02")
        check("backend and both devices connect with their own credentials", (rc_b, rc_1, rc_2) == (0, 0, 0), str((rc_b, rc_1, rc_2)))
        got = []
        back.on_message = lambda cl, ud, m: got.append((m.topic, len(m.payload)))
        check("backend may subscribe to pulseai/+/ecg", subscribe(back, "pulseai/+/ecg") == [1])
        # Mosquitto's acl_file does not deny SUBSCRIBE itself, it filters DELIVERY (checked below), so the SUBACK is not asserted.
        spy = []
        d1.on_message = lambda cl, ud, m: spy.append(m.topic)
        d1_suback = subscribe(d1, "pulseai/+/ecg")
        frame = b'{"v":2,"dev":"device-01","boot":4294967295,"seq":4294967295,"t0_us":99999999999999,"fs":1000,"n":200,"lo":0,"adc":[' \
                + b",".join([b"4095"] * 200) + b'],"mac":"' + b"0" * 32 + b'"}'
        d1.publish("pulseai/device-01/ecg", frame, qos=0)
        time.sleep(1)
        check("device publishes to its own topic; worst-case 200-sample frame is delivered", ("pulseai/device-01/ecg", len(frame)) in got,
              f"frame={len(frame)} bytes")
        n0 = len(got)
        d1.publish("pulseai/device-02/ecg", b"{}", qos=0)
        time.sleep(1)
        check("device publishing to ANOTHER device's topic is dropped", len(got) == n0)
        d2.publish("pulseai/device-02/other", b"{}", qos=0)
        d2.publish("pulseai/device-02/ecg/extra", b"{}", qos=0)
        time.sleep(1)
        check("device publishing to a non-ECG topic under its own id is dropped", len(got) == n0)
        back.publish("pulseai/device-01/ecg", b"{}", qos=0)
        time.sleep(1)
        check("backend user is read-only (its publish is dropped)", len(got) == n0)
        d2.publish("pulseai/device-02/ecg", b"{}", qos=0)
        time.sleep(1)
        check("positive control: backend receives device-02's frame", len(got) == n0 + 1)
        check(f"a device that subscribed to pulseai/+/ecg (SUBACK {d1_suback}) is delivered no ECG at all", spy == [], str(spy))
        n0 = len(got)
        d2.publish("pulseai/device-02/ecg", b"x" * 3000, qos=0)
        time.sleep(1)
        check("oversize packet (3000 B > max_packet_size) is not delivered", len(got) == n0)
        for cl in (back, d1, d2):
            cl.loop_stop()
            cl.disconnect()
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()
        if args.keep:
            print(f"kept {tmp} (contains throw-away secrets)")
        else:
            shutil.rmtree(tmp, ignore_errors=True)
    bad = [n for n, ok in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(bad)}/{len(RESULTS)} checks passed" + (f"; FAILED: {bad}" if bad else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
