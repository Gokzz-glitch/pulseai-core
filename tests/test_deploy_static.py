"""Static checks for the deployment files: compose, Dockerfiles, .dockerignore, Caddy.

No Docker daemon is needed or used. These checks catch regressions in the hardening
choices (REQ-067..REQ-069); they do not prove an image builds or a container starts.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml", reason="PyYAML is needed for the compose checks (add to requirements-ci.txt)")

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "docker-compose.prod.yml"
OVERRIDE = ROOT / "deploy" / "compose.egress.yml"
BACKEND_DOCKERFILE = ROOT / "backend" / "Dockerfile"
FRONTEND_DOCKERFILE = ROOT / "frontend" / "Dockerfile"

_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?:(:-|:\?|-|\?)([^}]*))?\}")


def interpolate(text: str) -> str:
    """Resolve compose ${VAR:-default} with the default; required ${VAR:?msg} becomes REQUIRED."""
    def sub(m):
        op, arg = m.group(2), m.group(3)
        if op in (":-", "-"):
            return arg
        if op in (":?", "?"):
            return "REQUIRED"
        return ""
    return _VAR.sub(sub, text)


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def compose() -> dict:
    return load(COMPOSE)


def services(compose):
    return compose["services"]


# ---------------------------------------------------------------- compose ----

def test_compose_parses_with_expected_services(compose):
    assert set(services(compose)) == {"backend", "frontend", "tls", "broker"}
    assert services(compose)["broker"]["profiles"] == ["with-broker"]
    assert services(compose)["tls"]["profiles"] == ["with-tls"]
    for name in ("backend", "frontend"):
        assert "profiles" not in services(compose)[name]


def test_every_service_has_the_hardening_keys(compose):
    for name, svc in services(compose).items():
        assert svc.get("read_only") is True, f"{name}: read_only rootfs"
        assert svc.get("cap_drop") == ["ALL"], f"{name}: cap_drop ALL"
        assert "no-new-privileges:true" in svc.get("security_opt", []), f"{name}: no-new-privileges"
        assert "cap_add" not in svc, f"{name}: no capabilities added back"
        assert svc.get("privileged") is not True, f"{name}: not privileged"
        assert svc.get("mem_limit"), f"{name}: memory limit"
        assert svc.get("cpus"), f"{name}: cpu limit"
        assert svc.get("pids_limit"), f"{name}: pids limit"
        assert svc.get("restart") == "unless-stopped", f"{name}: restart policy"
        log = svc.get("logging", {})
        assert log.get("driver") == "json-file" and "max-size" in log["options"] and "max-file" in log["options"], \
            f"{name}: log rotation"
        assert any(t.split(":")[0] == "/tmp" for t in svc.get("tmpfs", [])), f"{name}: /tmp tmpfs for the read-only rootfs"
        assert svc.get("healthcheck"), f"{name}: healthcheck"


def test_healthchecks_do_not_use_curl(compose):
    for name, svc in services(compose).items():
        assert "curl" not in " ".join(svc["healthcheck"]["test"]), name


def test_images_are_tagged_and_never_latest(compose):
    for name, svc in services(compose).items():
        image = interpolate(svc["image"])
        repo, _, tag = image.rpartition(":")
        assert repo and tag and tag != "latest", f"{name}: image {image!r} needs an explicit non-latest tag"
        assert "@" not in tag


def test_required_secrets_fail_fast_when_unset():
    text = COMPOSE.read_text(encoding="utf-8")
    for var in ("PULSEAI_TOKEN_SECRET", "PULSEAI_ID_KEY", "PULSEAI_AUDIT_RECEIPT_KEY", "PULSEAI_SECRETS_GID"):
        assert "${%s:?" % var in text, f"{var} must use ${{VAR:?message}}"


def test_no_secret_literals_in_compose(compose):
    secretish = re.compile(r"(SECRET|PASSWORD|PASSWD|TOKEN|API_KEY|PRIVATE|ID_KEY)", re.I)
    for name, svc in services(compose).items():
        env = svc.get("environment", {})
        assert isinstance(env, dict), "use the mapping form so this check can read it"
        for key, value in env.items():
            if secretish.search(key):
                v = str(value)
                assert v.startswith("${") or v.endswith(".crt") or v == "", \
                    f"{name}.{key} looks like a literal secret"
        for arg, value in (svc.get("build", {}) or {}).get("args", {}).items():
            assert not secretish.search(arg), f"{name}: build arg {arg} must not carry a secret"


def test_networks_isolate_the_backend_and_broker(compose):
    nets = compose["networks"]
    assert nets["app"].get("internal") is True
    assert nets["mq"].get("internal") is True
    backend_nets = set(services(compose)["backend"]["networks"])
    assert backend_nets == {"app", "mq"}, "backend must have no network with a route out by default"
    assert set(services(compose)["frontend"]["networks"]) == {"front", "app"}
    assert set(services(compose)["tls"]["networks"]) == {"front"}, "the HTTPS entrance reaches the dashboard only"
    assert set(services(compose)["broker"]["networks"]) == {"mq", "devices"}
    for name in backend_nets:
        assert nets[name].get("internal") is True


def test_only_the_https_entrance_is_open_to_other_machines_by_default(compose):
    assert "ports" not in services(compose)["backend"], "the API is reachable only through the front door"
    for name in ("frontend", "broker"):
        for mapping in services(compose)[name]["ports"]:
            assert interpolate(mapping).startswith("127.0.0.1:"), f"{name}: {mapping} must default to loopback"
    # The container-side port of the dashboard is unprivileged (8080), not 80.
    assert services(compose)["frontend"]["ports"][0].endswith(":8080")
    # Turning on the profile with-tls is the decision to let other machines in.
    assert [interpolate(m) for m in services(compose)["tls"]["ports"]] == ["0.0.0.0:80:8080", "0.0.0.0:443:8443"]


def test_state_lives_on_three_separate_named_volumes(compose):
    mounts = [m for m in services(compose)["backend"]["volumes"] if isinstance(m, str)]
    named = dict(m.split(":", 1) for m in mounts)
    assert set(named) == {"pulseai-audit", "pulseai-consent", "pulseai-anchor"}
    assert len(set(named.values())) == 3
    for vol in named:
        assert vol in compose["volumes"]
        assert "name" in compose["volumes"][vol], "explicit names keep the backup scripts stable"
    # The audit path must point into the audit volume only.
    env = services(compose)["backend"]["environment"]
    assert env["PULSEAI_AUDIT_LOG_PATH"].startswith(named["pulseai-audit"].split(":")[0])


SECRETS = "${PULSEAI_SECRETS_DIR:-./deploy/secrets}"


def test_secret_files_are_directory_mounts(compose):
    """The tools replace a file by an atomic rename. A single-file mount (also what a compose
    `secrets: file:` is) keeps the old inode, so removing a user or a device would do nothing."""
    assert "secrets" not in compose
    want = {"backend": (f"{SECRETS}/api", "/run/pulseai"), "broker": (f"{SECRETS}/broker", "/mosquitto/secrets")}
    for name, svc in services(compose).items():
        assert "secrets" not in svc, name
        binds = [m for m in svc.get("volumes", []) if isinstance(m, dict) and SECRETS in m["source"]]
        assert [(m["source"], m["target"]) for m in binds] == ([want[name]] if name in want else []), name
        for m in binds:
            assert m["type"] == "bind" and m["read_only"] is True
            assert m["bind"]["create_host_path"] is False, "a missing directory must stop the deploy"
            assert svc["group_add"] == ["${PULSEAI_SECRETS_GID:?" + svc["group_add"][0].split(":?", 1)[1]], name
    text = COMPOSE.read_text(encoding="utf-8")
    assert "secrets/ca" not in "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#")), \
        "the CA private key is mounted nowhere"


def test_backend_reads_its_secret_files_from_that_mount(compose):
    env = services(compose)["backend"]["environment"]
    assert {k: env[k] for k in ("PULSEAI_USERS_FILE", "PULSEAI_DEVICE_KEYS_FILE", "PULSEAI_MQTT_CA_FILE")} == {
        "PULSEAI_USERS_FILE": "/run/pulseai/users.json",
        "PULSEAI_DEVICE_KEYS_FILE": "/run/pulseai/device_keys.json",
        "PULSEAI_MQTT_CA_FILE": "/run/pulseai/mqtt-ca.crt"}


def test_backend_takes_the_client_address_from_its_own_nginx(compose):
    """With 0 hops all users would share nginx's address, and with it one sign-in throttle."""
    assert services(compose)["backend"]["environment"]["PULSEAI_TRUSTED_PROXY_HOPS"] == "1"
    nginx = (ROOT / "frontend" / "nginx.conf").read_text(encoding="utf-8")
    assert set(re.findall(r"X-Forwarded-For (\S+);", nginx)) == {"$remote_addr"}, "nginx must send exactly one address"


def test_broker_config_is_mounted_read_only(compose):
    binds = [m for m in services(compose)["broker"]["volumes"] if isinstance(m, dict)]
    targets = {m["target"] for m in binds}
    assert {"/mosquitto/config/mosquitto.conf", "/mosquitto/config/acl.conf",
            "/mosquitto/secrets"} == targets
    for m in binds:
        assert m["type"] == "bind" and m["read_only"] is True
        assert m["source"].startswith(("./deploy/mosquitto/", SECRETS + "/broker"))
        assert m["bind"]["create_host_path"] is False, "a missing file must stop the deploy, not become a directory"
    assert services(compose)["broker"]["build"]["context"] == "./deploy/mosquitto"
    dockerfile = "\n".join(logical_lines(ROOT / "deploy" / "mosquitto" / "Dockerfile"))
    assert re.search(r"^FROM eclipse-mosquitto:2\.", dockerfile, re.M) and "apk upgrade" in dockerfile
    assert dockerfile.endswith("USER 1883:1883")
    assert services(compose)["broker"]["user"] == "1883:1883", "its root entrypoint cannot work with cap_drop ALL"
    conf = (ROOT / "deploy" / "mosquitto" / "mosquitto.conf").read_text(encoding="utf-8")
    paths = re.findall(r"^(?:password_file|cafile|certfile|keyfile) (\S+)", conf, re.M)
    assert len(paths) == 4 and all(p.startswith("/mosquitto/secrets/") for p in paths)


def test_nothing_from_env_is_baked_into_the_dashboard(compose):
    """No key, and no address: .env.example used to set VITE_BACKEND_URL=http://localhost:8000, and every
    dashboard built from it said "Backend not reachable" to every user."""
    args = services(compose)["frontend"]["build"]["args"]
    assert not [a for a in args if a.startswith("VITE_")]
    assert "VITE_" not in (ROOT / ".env.example").read_text(encoding="utf-8")


def test_nginx_conf_dir_is_writable_tmpfs_for_the_template_render(compose):
    tmpfs = services(compose)["frontend"]["tmpfs"]
    assert any(t.startswith("/etc/nginx/conf.d:") and "uid=101" in t for t in tmpfs)


def test_egress_override_only_adds_the_egress_network():
    data = load(OVERRIDE)
    assert set(data) == {"services"}
    assert data["services"] == {"backend": {"networks": ["egress"]}}


def _docker_compose_available() -> bool:
    if not shutil.which("docker"):
        return False
    try:
        return subprocess.run(["docker", "compose", "version"], capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@pytest.mark.skipif(not _docker_compose_available(), reason="docker compose CLI not installed")
def test_docker_compose_config_accepts_the_file_and_enforces_required_vars(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    (project / ".env").write_text("")
    base_env = {k: v for k, v in os.environ.items() if not k.startswith(("PULSEAI_", "COMPOSE_", "DOCKER_HOST"))}
    cmd = ["docker", "compose", "--project-directory", str(project), "-f", str(COMPOSE), "config", "-q"]

    ok = subprocess.run(cmd, capture_output=True, text=True, timeout=60, env={
        **base_env, "PULSEAI_TOKEN_SECRET": "x", "PULSEAI_ID_KEY": "y", "PULSEAI_AUDIT_RECEIPT_KEY": "z", "PULSEAI_SECRETS_GID": "1000"})
    assert ok.returncode == 0, ok.stderr

    missing = subprocess.run(cmd, capture_output=True, text=True, timeout=60, env=base_env)
    assert missing.returncode != 0
    assert "PULSEAI_TOKEN_SECRET" in missing.stderr


# ------------------------------------------------------------ Dockerfiles ----

def logical_lines(path: Path) -> list[str]:
    """Dockerfile instructions with line continuations joined and comments dropped."""
    out, cur = [], ""
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not cur and (not line or line.startswith("#")):
            continue
        if line.startswith("#"):
            continue
        cur += line.rstrip("\\").strip() + " "
        if not raw.rstrip().endswith("\\"):
            out.append(cur.strip())
            cur = ""
    return out


def stages(path: Path) -> list[list[str]]:
    result: list[list[str]] = []
    for line in logical_lines(path):
        if line.upper().startswith("FROM "):
            result.append([line])
        elif result:
            result[-1].append(line)
    return result


DOCKERFILES = [BACKEND_DOCKERFILE, FRONTEND_DOCKERFILE]


@pytest.mark.parametrize("path", DOCKERFILES, ids=lambda p: p.parent.name)
def test_dockerfile_bases_are_pinned_and_not_latest(path):
    for stage in stages(path):
        ref = re.split(r"\s+", stage[0])[1]
        assert ":" in ref and not ref.endswith(":latest"), f"{path.name}: {ref} needs an explicit non-latest tag"


@pytest.mark.parametrize("path", DOCKERFILES, ids=lambda p: p.parent.name)
def test_dockerfile_runs_as_a_non_root_user(path):
    users = [l.split(None, 1)[1] for l in logical_lines(path) if l.upper().startswith("USER ")]
    assert users, "USER instruction required"
    last = users[-1].split(":")[0]
    assert last.isdigit() and int(last) > 0, f"final USER must be a numeric non-root id, got {users[-1]!r}"
    final_stage = stages(path)[-1]
    assert any(l.upper().startswith("USER ") for l in final_stage), "USER must be set in the final stage"


@pytest.mark.parametrize("path", DOCKERFILES, ids=lambda p: p.parent.name)
def test_dockerfile_has_no_pipe_to_shell_url_add_or_root_tricks(path):
    text = "\n".join(logical_lines(path))
    assert not re.search(r"(curl|wget)[^|]*\|\s*(sudo\s+)?(ba|z)?sh", text), "no curl|sh"
    assert not re.search(r"^ADD\s+https?://", text, re.M | re.I), "no ADD from a URL"
    assert not re.search(r"^ADD\s", text, re.M | re.I), "use COPY, not ADD"
    assert "chmod 777" not in text and "chmod -R 777" not in text
    assert "sudo " not in text
    for line in logical_lines(path):
        if "apt-get install" in line:
            assert "--no-install-recommends" in line, line


@pytest.mark.parametrize("path", DOCKERFILES, ids=lambda p: p.parent.name)
def test_dockerfile_healthcheck_exists_and_avoids_curl(path):
    checks = [l for l in logical_lines(path) if l.upper().startswith("HEALTHCHECK")]
    assert len(checks) == 1
    assert "curl" not in checks[0]


@pytest.mark.parametrize("path", DOCKERFILES, ids=lambda p: p.parent.name)
def test_dockerfile_has_oci_labels_from_build_args_and_no_secret_args(path):
    text = "\n".join(logical_lines(path))
    for arg in ("VERSION", "REVISION", "BUILD_DATE"):
        assert re.search(rf"^ARG {arg}=", text, re.M)
    for label in ("source", "revision", "version", "created"):
        assert f"org.opencontainers.image.{label}" in text
    for line in logical_lines(path):
        if line.upper().startswith(("ARG ", "ENV ")):
            assert not re.search(r"(SECRET|PASSWORD|TOKEN|API_KEY)", line, re.I), f"secret-like build/env value: {line}"


def test_backend_runtime_has_no_build_tools_and_keeps_tini():
    runtime = "\n".join(stages(BACKEND_DOCKERFILE)[-1])
    assert len(stages(BACKEND_DOCKERFILE)) >= 2, "multi-stage: the build stage must not be the runtime"
    for tool in ("build-essential", "gcc", "g++", "make", "git", "curl", "wget"):
        assert not re.search(rf"\b{re.escape(tool)}\b", re.sub(r"#.*", "", runtime.split("HEALTHCHECK")[0])), \
            f"{tool} must not be in the runtime stage"
    assert "tini" in runtime and 'ENTRYPOINT ["/usr/bin/tini", "--"]' in runtime
    assert "PYTHONHASHSEED=random" in runtime and "PYTHONDONTWRITEBYTECODE=1" in runtime
    assert "--workers" in runtime and '"1"' in runtime, "single worker: state is in process memory"
    assert re.search(r"useradd[^\n]*--uid 10001", runtime) and "USER 10001:10001" in runtime
    assert "urllib.request" in runtime, "healthcheck uses python urllib"
    assert "--from=builder" in runtime, "dependencies come from the build stage"


def test_backend_image_keeps_its_records_where_its_user_can_write():
    """The image must work without the compose file's settings, for example on Cloud Run.

    The code's own default for the consent ledger is a folder beside /app, which uid 10001 cannot create. Every
    consent then got a 503 while /health stayed green (seen on Cloud Run, 24 Dec 2026).
    """
    runtime = stages(BACKEND_DOCKERFILE)[-1]
    env = dict(re.findall(r"(\w+)=(\S+)", " ".join(l[4:] for l in runtime if l.upper().startswith("ENV "))))
    owned = re.search(r"chown 10001:10001 ([^&]+)", "\n".join(runtime))[1].split()
    in_compose = load(COMPOSE)["services"]["backend"]["environment"]
    for name in ("PULSEAI_AUDIT_LOG_PATH", "PULSEAI_CONSENT_LEDGER_PATH"):
        assert name in env, f"the image sets no {name}"
        assert env[name].rsplit("/", 1)[0] in owned, f"{name}={env[name]} is not in a folder the image's user owns"
        assert env[name] == in_compose[name], f"{name} differs between the image and the compose file"


def test_frontend_runtime_is_unprivileged_nginx_without_baked_secrets():
    text = "\n".join(logical_lines(FRONTEND_DOCKERFILE))
    runtime = "\n".join(stages(FRONTEND_DOCKERFILE)[-1])
    # The official image starts as root. Everything that needs it has to go, or a read-only container without
    # capabilities does not start: the `user` line, and the pid file and buffers outside /tmp.
    assert re.search(r"^FROM nginx:\S+-alpine@sha256:", runtime, re.M)
    assert "/^user /d" in runtime and "pid /tmp/nginx.pid" in runtime and "client_body_temp_path /tmp/" in runtime
    assert re.findall(r"^USER (\S+)", runtime, re.M) == ["101"], "and never back to root"
    assert runtime.index("USER 101") < runtime.index("nginx -t"), "the test of the configuration runs as that user"
    assert "EXPOSE 8080" in text and "EXPOSE 80 " not in text + " "
    assert "VITE_PULSEAI_API_KEY" not in text
    assert "ARG VITE_BACKEND_URL=" in text
    assert "default.conf.template" in text and "NGINX_ENVSUBST_FILTER=^PULSEAI_" in text


@pytest.mark.parametrize("path", [ROOT / "backend" / ".dockerignore", ROOT / "frontend" / ".dockerignore"],
                         ids=lambda p: p.parent.name)
def test_dockerignore_keeps_env_files_and_git_out(path):
    lines = {l.strip() for l in path.read_text().splitlines()}
    assert ".env" in lines and ".env.*" in lines and ".git/" in lines


# ----------------------------------------------------- HTTPS entrance (Caddy) ----

CADDY = ROOT / "deploy" / "caddy"


def test_caddyfile_proxies_one_upstream_and_never_skips_verification():
    text = re.sub(r"(?m)^\s*#.*$", "", (CADDY / "Caddyfile").read_text(encoding="utf-8"))
    assert "reverse_proxy {$PULSEAI_UPSTREAM:127.0.0.1:8080}" in text
    assert "tls {$PULSEAI_TLS}" in text and "admin off" in text and "max_size 1MB" in text
    assert re.search(r"request>uri regexp \\\?\.\*\$", text), "an error entry must not repeat the query string"
    for bad in ("skip_verify", "insecure", "http://", "trusted_proxies", "on_demand"):
        assert bad not in text


def test_https_entrance_runs_without_root_or_file_capabilities(compose):
    dockerfile = "\n".join(logical_lines(CADDY / "Dockerfile"))
    build, shipped = re.split(r"^FROM (?=alpine:\S+@sha256:\w{64}$)", dockerfile, maxsplit=1, flags=re.M)
    assert re.match(r"FROM golang:\S+@sha256:\w{64} AS build$", build, re.M) and "-mod=readonly" in build
    assert "apk upgrade" in shipped
    assert "setcap" not in dockerfile, "with cap_drop ALL the kernel refuses a file that wants a capability"
    assert re.findall(r"^USER (\S+)", dockerfile, re.M) == ["10002:10002"]
    assert services(compose)["tls"]["volumes"] == ["pulseai-tls:/data"]
    assert compose["volumes"]["pulseai-tls"]["name"], "an update must find the certificate authority again"


@pytest.mark.parametrize("domain,tls,says", [
    ("", "internal", "set PULSEAI_DOMAIN"), ("https://pulseai.example.org", "internal", "a name only"),
    ("pulseai.example.org", "", "set PULSEAI_TLS"), ("pulseai.example.org", "lan", "set PULSEAI_TLS"),
    ("pulseai.example.org", "a@b.org c@d.org", "one e-mail address"),
    ("pulseai.lan", "internal", None), ("pulseai.example.org", "it+pulse@example.org", None)])
def test_https_entrance_says_which_setting_is_wrong(tmp_path, domain, tls, says):
    (tmp_path / "caddy").write_text("#!/bin/sh\necho started \"$@\"\n")
    (tmp_path / "caddy").chmod(0o755)
    r = subprocess.run(["sh", str(CADDY / "start.sh")], capture_output=True, text=True,
                       env={"PATH": f"{tmp_path}:{os.environ['PATH']}", "PULSEAI_DOMAIN": domain, "PULSEAI_TLS": tls})
    if says is None:
        assert (r.returncode, r.stdout) == (0, "started run --config /etc/caddy/Caddyfile --adapter caddyfile\n")
    else:
        assert r.returncode == 1 and says in r.stderr and not r.stdout


def test_browser_check_uses_the_playwright_of_its_image():
    """Another version looks for browsers that the image does not have."""
    smoke = (ROOT / "scripts" / "compose_smoke.sh").read_text(encoding="utf-8")
    image = re.search(r"mcr\.microsoft\.com/playwright/python:v([\d.]+)-\w+@sha256:", smoke)[1]
    for name in ("requirements-browser.txt", "requirements-browser.lock"):
        text = (ROOT / "scripts" / "demo" / name).read_text(encoding="utf-8")
        assert re.findall(r"^playwright==([\d.]+)", text, re.M) == [image], name


def test_deploy_files_contain_no_secret_material():
    pem = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
    token = re.compile(r"(AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{30,}|sk-[A-Za-z0-9]{30,})")
    files = [COMPOSE, OVERRIDE, BACKEND_DOCKERFILE, FRONTEND_DOCKERFILE, ROOT / "frontend" / "nginx.conf"]
    for sub in ("caddy", "scripts"):
        files += [p for p in (ROOT / "deploy" / sub).rglob("*") if p.is_file()]
    for f in files:
        body = f.read_text(encoding="utf-8")
        assert not pem.search(body) and not token.search(body), f
