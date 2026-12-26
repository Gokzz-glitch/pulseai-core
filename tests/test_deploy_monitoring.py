"""Static checks for the monitoring part of the Docker stack: deploy/compose.monitoring.yml and deploy/monitoring/.

That the images build, the rules load and an alert arrives is checked with Docker by scripts/compose_smoke.sh.
"""
import re
import subprocess

import pytest

yaml = pytest.importorskip("yaml")
import test_deploy_static as base  # noqa: E402  the same rules hold for every service

ROOT = base.ROOT
FILE = ROOT / "deploy" / "compose.monitoring.yml"
MONITORING = ROOT / "deploy" / "monitoring"


@pytest.fixture(scope="module")
def compose():
    return base.load(FILE)


def mounts(service):
    return {v["target"]: v for v in service["volumes"] if isinstance(v, dict)}


def test_it_only_adds_the_two_monitoring_services(compose):
    assert set(compose["services"]) == {"prometheus", "alertmanager"}, "the stack itself stays as it is"
    base.test_every_service_has_the_hardening_keys(compose)
    users = [s["user"] for s in compose["services"].values()]
    others = [s.get("user") for s in base.load(base.COMPOSE)["services"].values()]
    assert len(set(users)) == 2 and not set(users) & set(others), "each container has a user of its own"
    dockerfile = (MONITORING / "Dockerfile").read_text()
    for user in users:
        assert user != "0:0" and f"chown {user} /" in dockerfile, "the volume must belong to that user"


def test_the_two_pages_without_a_sign_in_never_leave_the_machine(compose):
    for name, service in compose["services"].items():
        assert len(service["ports"]) == 1
        port = service["ports"][0]
        assert port.startswith("127.0.0.1:"), f"{name}: a literal address, so that no setting can open it"
        assert re.fullmatch(r"127\.0\.0\.1:\$\{PULSEAI_[A-Z]+_PORT:-(\d+)\}:\1", port)


def test_only_prometheus_can_reach_the_backend(compose):
    """Alertmanager talks to the outside (Telegram, mail), so it is not on the backend's internal network."""
    services = compose["services"]
    assert set(services["prometheus"]["networks"]) == {"app", "monitoring"}
    assert set(services["alertmanager"]["networks"]) == {"monitoring"}
    assert base.load(base.COMPOSE)["networks"]["app"]["internal"] is True


def test_nobody_can_change_or_stop_them_over_the_network(compose):
    commands = {name: " ".join(s["command"]) for name, s in compose["services"].items()}
    for flag in ("--web.enable-lifecycle", "--web.enable-admin-api", "--web.enable-remote-write-receiver"):
        assert flag not in commands["prometheus"], flag
    assert "--cluster.listen-address=" in compose["services"]["alertmanager"]["command"], "no cluster port"
    assert "--storage.tsdb.retention.size=" in commands["prometheus"], "it must not fill the disk of the audit log"


def test_each_container_sees_only_its_own_secrets(compose):
    prometheus, alertmanager = (mounts(compose["services"][n]) for n in ("prometheus", "alertmanager"))
    assert prometheus["/run/pulseai"]["source"].endswith("}/prometheus")
    assert alertmanager["/run/pulseai"]["source"].endswith("}/alertmanager")
    assert set(prometheus) == {"/run/pulseai", "/etc/prometheus/alerts"} and set(alertmanager) == {"/run/pulseai"}
    for mount in [*prometheus.values(), *alertmanager.values()]:
        assert mount["read_only"] is True
        assert mount["bind"]["create_host_path"] is False, "a missing folder is an error, not an empty folder of root"


def test_prometheus_reads_the_backend_with_the_token_and_the_rules_we_test(compose):
    config = base.load(MONITORING / "prometheus.yml")
    jobs = {j["job_name"]: j for j in config["scrape_configs"]}
    assert jobs["pulseai"]["authorization"] == {"credentials_file": "/run/pulseai/metrics_token"}
    assert "authorization" not in jobs["alertmanager"], "the token goes to the backend only"
    folder = mounts(compose["services"]["prometheus"])["/etc/prometheus/alerts"]["source"]
    for path in config["rule_files"]:
        assert (ROOT / folder / path.removeprefix("/etc/prometheus/alerts/")).is_file(), path
    # The rules name the jobs; with another name each of them would stay silent.
    used = set(re.findall(r'job="([^"]+)"', (ROOT / "deploy/alerts/prometheus-rules.yml").read_text()))
    assert used and used <= set(jobs), used


def test_the_web_pages_belong_to_the_programs():
    """build.sh stops when they do not, but only after minutes of a Docker build."""
    pages = (MONITORING / "program" / "web-pages.sha256").read_text()
    module = {n: (MONITORING / "program" / n / "go.mod").read_text() for n in ("prometheus", "alertmanager")}
    found = {n: re.search(rf"github\.com/prometheus/{n} v(\S+)", text).group(1) for n, text in module.items()}
    major, minor, patch = found["prometheus"].split(".")
    release = {"prometheus": f"3.{int(minor) - 300}.{patch}", "alertmanager": found["alertmanager"]}
    assert major == "0"
    for name, version in release.items():
        assert re.search(rf"^[0-9a-f]{{64}}  {name}-web-ui-{re.escape(version)}\.tar\.gz$", pages, re.M), (name, version)


def test_the_example_tells_nobody_and_reads_passwords_from_files():
    text = (MONITORING / "alertmanager.example.yml").read_text()
    config = yaml.safe_load(text)
    assert config["route"]["receiver"] == "nobody" and config["receivers"] == [{"name": "nobody"}]
    assert "bot_token_file:" in text and "auth_password_file:" in text
    assert not re.search(r"\b(bot_token|auth_password|api_url):", text), "no example that puts a secret into the file"


@pytest.mark.parametrize("args", [["latest"], ["3.13.7"], ["v3.13.7", "0.35.1"], ["3.13.7", "0.35.1", "x"], ["3.13.7", "0.35.1; id"]])
def test_update_script_refuses_what_is_not_two_versions(args):
    r = subprocess.run(["bash", "scripts/deps/update_monitoring.sh", *args], cwd=ROOT, capture_output=True, text=True, timeout=10)
    assert r.returncode == 2 and "update_monitoring.sh 3.13.7 0.35.1" in r.stdout
