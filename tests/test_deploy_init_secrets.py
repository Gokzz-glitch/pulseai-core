"""deploy/scripts/init-secrets.sh: layout, modes, a usable .env, safe to run again. Needs openssl."""
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

import auth

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "deploy" / "scripts" / "init-secrets.sh"
pytestmark = pytest.mark.skipif(os.name != "posix" or not shutil.which("openssl"), reason="needs POSIX and openssl")


def run(tmp_path, *args):
    return subprocess.run(["bash", str(SCRIPT), "-d", str(tmp_path / "secrets"), "-e", str(tmp_path / ".env"), *args],
                          capture_output=True, text=True, timeout=120)


def read_env(tmp_path):
    lines = (tmp_path / ".env").read_text().splitlines()
    pairs = [ln.split("=", 1) for ln in lines if re.match(r"[A-Z_]+=", ln)]
    assert len({k for k, _ in pairs}) == len(pairs), "each name once"
    return dict(pairs)


def files(tmp_path):
    base = tmp_path / "secrets"
    return {str(p.relative_to(base)): p.read_bytes() for p in base.rglob("*") if p.is_file()}


def test_first_run_without_a_broker(tmp_path):
    r = run(tmp_path)
    assert r.returncode == 0, r.stderr
    env = read_env(tmp_path)
    secrets = [env[k] for k in ("PULSEAI_TOKEN_SECRET", "PULSEAI_ID_KEY", "PULSEAI_AUDIT_RECEIPT_KEY",
                                "PULSEAI_METRICS_TOKEN")]
    assert len(set(secrets)) == 4 and min(map(len, secrets)) >= 40
    assert not any(s in r.stdout + r.stderr for s in secrets), "no secret is printed"
    assert env["PULSEAI_DEPLOYMENT_ENV"] == "production"
    assert env["PULSEAI_API_KEY"] == "", "no shared key"
    assert stat.S_IMODE((tmp_path / ".env").stat().st_mode) == 0o600
    base = tmp_path / "secrets"
    for d in ("api", "broker", "prometheus", "alertmanager"):
        assert stat.S_IMODE((base / d).stat().st_mode) == 0o750
    for f in ("api/users.json", "api/device_keys.json", "broker/passwd", "prometheus/metrics_token",
              "alertmanager/alertmanager.yml"):
        st = (base / f).stat()
        assert stat.S_IMODE(st.st_mode) == 0o640 and str(st.st_gid) == env["PULSEAI_SECRETS_GID"] != "0"
    assert (base / "prometheus/metrics_token").read_text() == env["PULSEAI_METRICS_TOKEN"]
    # nobody can sign in yet, and production says so instead of starting open
    cfg = auth.AuthConfig.from_env({**env, "PULSEAI_USERS_FILE": str(base / "api" / "users.json")})
    assert any("no valid users" in p for p in
               auth.production_problems(cfg, auth.UserStore(cfg.users_file), ["https://dash.example"], env))


def test_broker_run_then_again(tmp_path):
    r = run(tmp_path, "-n", "broker.example.org", "-i", "192.0.2.10")
    assert r.returncode == 0, r.stderr
    env, before = read_env(tmp_path), files(tmp_path)
    assert (env["PULSEAI_MQTT_HOST"], env["PULSEAI_MQTT_PORT"], env["PULSEAI_MQTT_TLS"]) == ("broker", "8883", "1")
    assert env["PULSEAI_MQTT_USERNAME"] == "pulseai-backend" and len(env["PULSEAI_MQTT_PASSWORD"]) >= 20
    assert env["PULSEAI_MQTT_PASSWORD"] not in r.stdout + r.stderr
    # the CA key reaches neither container directory; the server key only the broker's
    assert [f for f in before if f.endswith("ca.key")] == ["ca/ca.key"]
    assert [f for f in before if f.endswith("server.key")] == ["broker/server.key"]
    san = subprocess.run(["openssl", "x509", "-in", str(tmp_path / "secrets/broker/server.crt"), "-noout", "-ext", "subjectAltName"],
                         capture_output=True, text=True).stdout
    for name in ("DNS:broker.example.org", "DNS:broker", "IP Address:192.0.2.10"):
        assert name in san.replace("\n", ", ").split(", ") or name in san, name
    r = run(tmp_path, "-n", "broker.example.org")
    assert r.returncode == 0, r.stderr
    assert read_env(tmp_path) == env and files(tmp_path) == before, "a second run changes nothing"


def test_a_stack_from_before_monitoring_gets_its_token_and_loses_nothing(tmp_path):
    assert run(tmp_path).returncode == 0
    shutil.rmtree(tmp_path / "secrets/prometheus")
    shutil.rmtree(tmp_path / "secrets/alertmanager")
    old = re.sub(r"(?m)^PULSEAI_METRICS_TOKEN=.*$", "PULSEAI_METRICS_TOKEN=", (tmp_path / ".env").read_text())
    (tmp_path / ".env").write_text(old)
    r = run(tmp_path)
    assert r.returncode == 0, r.stderr
    env = read_env(tmp_path)
    assert len(env["PULSEAI_METRICS_TOKEN"]) >= 40 and env["PULSEAI_METRICS_TOKEN"] not in r.stdout + r.stderr
    assert "up -d backend" in r.stdout, "a running backend does not know the token yet"
    assert {**env, "PULSEAI_METRICS_TOKEN": ""} == dict(
        ln.split("=", 1) for ln in old.splitlines() if re.match(r"[A-Z_]+=", ln)), "nothing else changed"
    assert files(tmp_path)["prometheus/metrics_token"].decode() == env["PULSEAI_METRICS_TOKEN"]


def test_a_changed_token_reaches_prometheus_and_the_receiver_stays(tmp_path):
    assert run(tmp_path).returncode == 0
    (tmp_path / "secrets/alertmanager/alertmanager.yml").write_text("mine\n")
    text = (tmp_path / ".env").read_text()
    (tmp_path / ".env").write_text(re.sub(r"(?m)^PULSEAI_METRICS_TOKEN=.*$", "PULSEAI_METRICS_TOKEN=a-new-one", text))
    assert run(tmp_path).returncode == 0
    after = files(tmp_path)
    assert after["prometheus/metrics_token"] == b"a-new-one" and after["alertmanager/alertmanager.yml"] == b"mine\n"
    assert len([f for f in after if f.startswith("prometheus/")]) == 1, "no temporary file is left behind"


def test_ip_without_a_name_is_refused(tmp_path):
    assert run(tmp_path, "-i", "192.0.2.10").returncode == 2
    assert not (tmp_path / ".env").exists()
