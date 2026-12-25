"""Static checks of frontend/nginx.conf (the dashboard front door template).

A small stdlib parser renders the envsubst template and walks the directive tree, so
typos, unbalanced braces and policy regressions fail here. It is NOT nginx: if an `nginx`
binary is installed the last test also runs `nginx -t` on the rendered file; otherwise that
check is skipped and the file's syntax has not been proven by nginx itself.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CONF = ROOT / "frontend" / "nginx.conf"
DOCKERFILE = ROOT / "frontend" / "Dockerfile"


# ------------------------------------------------------------------ parser ----

class Directive:
    def __init__(self, name, args, block=None):
        self.name, self.args, self.block = name, args, block

    def __repr__(self):
        return f"Directive({self.name!r}, {self.args!r})"


def tokenize(text: str):
    """Yield ('word', str) | ('quoted', str) | (';'|'{'|'}', None); drops # comments."""
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
        elif c == "#":
            while i < n and text[i] != "\n":
                i += 1
        elif c in ";{}":
            yield (c, None)
            i += 1
        elif c in "\"'":
            j, buf = i + 1, []
            while j < n and text[j] != c:
                if text[j] == "\\" and j + 1 < n:
                    buf.append(text[j + 1])
                    j += 2
                    continue
                buf.append(text[j])
                j += 1
            if j >= n:
                raise ValueError("unterminated quoted string")
            yield ("quoted", "".join(buf))
            i = j + 1
        else:
            j = i
            while j < n and not text[j].isspace() and text[j] not in ";{}":
                j += 1
            yield ("word", text[i:j])
            i = j


def parse(text: str):
    stack: list[list[Directive]] = [[]]
    words: list[str] = []
    for kind, value in tokenize(text):
        if kind in ("word", "quoted"):
            words.append(value)
        elif kind == ";":
            if not words:
                raise ValueError("empty directive")
            stack[-1].append(Directive(words[0], words[1:]))
            words = []
        elif kind == "{":
            if not words:
                raise ValueError("block without a name")
            d = Directive(words[0], words[1:], [])
            stack[-1].append(d)
            stack.append(d.block)
            words = []
        else:  # "}"
            if words:
                raise ValueError(f"missing ';' before '}}' after {words}")
            if len(stack) == 1:
                raise ValueError("unmatched '}'")
            stack.pop()
    if words:
        raise ValueError(f"missing ';' after {words}")
    if len(stack) != 1:
        raise ValueError("unclosed block")
    return stack[0]


def dockerfile_defaults() -> dict[str, str]:
    env: dict[str, str] = {}
    text = DOCKERFILE.read_text(encoding="utf-8").replace("\\\n", " ")
    for line in text.splitlines():
        if line.startswith("ENV "):
            for m in re.finditer(r"(PULSEAI_[A-Z_]+)=(\S*)", line):
                env[m.group(1)] = m.group(2)
    return env


def render(env: dict[str, str] | None = None) -> str:
    """What the image entrypoint does: substitute ${PULSEAI_*} only (NGINX_ENVSUBST_FILTER)."""
    values = dict(dockerfile_defaults())
    values.update(env or {})
    text = CONF.read_text(encoding="utf-8")
    return re.sub(r"\$\{(PULSEAI_[A-Z_]+)\}", lambda m: values[m.group(1)], text)


@pytest.fixture(scope="module")
def tree():
    return parse(render())


def find(directives, name):
    return [d for d in directives if d.name == name]


def server(tree):
    (srv,) = find(tree, "server")
    return srv


def locations(tree):
    return {" ".join(d.args): d for d in find(server(tree).block, "location")}


# ------------------------------------------------------------------- tests ----

def test_template_variables_all_have_image_defaults():
    used = set(re.findall(r"\$\{(PULSEAI_[A-Z_]+)\}", CONF.read_text(encoding="utf-8")))
    assert used == {"PULSEAI_BACKEND_UPSTREAM", "PULSEAI_CSP_CONNECT_EXTRA",
                    "PULSEAI_TRUSTED_PROXY", "PULSEAI_DNS_RESOLVER"}
    assert used <= set(dockerfile_defaults()), "every template variable needs an ENV default in the Dockerfile"


def test_rendered_file_parses_and_has_no_unrendered_variables():
    rendered = render()
    assert "${" not in rendered
    parse(rendered)


def test_parser_rejects_broken_config():
    for bad in ("server { listen 8080 }", "server { listen 8080;", "listen 8080; }", "a b c"):
        with pytest.raises(ValueError):
            parse(bad)


KNOWN = {
    "map", "log_format", "limit_req_zone", "limit_conn_zone", "gzip", "gzip_vary", "gzip_comp_level",
    "gzip_min_length", "gzip_types", "server", "listen", "server_name", "server_tokens", "root", "index",
    "access_log", "set_real_ip_from", "real_ip_header", "real_ip_recursive", "client_max_body_size",
    "client_body_buffer_size", "client_header_buffer_size", "large_client_header_buffers",
    "client_header_timeout", "client_body_timeout", "send_timeout", "keepalive_timeout", "add_header",
    "location", "return", "default_type", "charset", "limit_except", "deny", "try_files", "limit_req",
    "limit_req_status", "limit_conn", "resolver", "set", "proxy_pass", "proxy_http_version",
    "proxy_set_header", "proxy_hide_header", "proxy_connect_timeout", "proxy_send_timeout",
    "proxy_read_timeout", "proxy_buffering",
}


def test_every_directive_is_a_known_nginx_directive(tree):
    def walk(ds, in_map=False):
        for d in ds:
            if in_map:
                continue  # map entries are "pattern value;" pairs, not directives
            assert d.name in KNOWN, f"unknown or unexpected directive {d.name!r}"
            if d.block is not None:
                walk(d.block, in_map=(d.name == "map"))
    walk(tree)


def test_server_basics(tree):
    srv = server(tree).block
    assert [d.args for d in find(srv, "listen")] == [["8080"]], "unprivileged port only"
    assert find(srv, "server_tokens")[0].args == ["off"]
    assert find(srv, "client_max_body_size")[0].args == ["1m"]
    for name in ("client_header_timeout", "client_body_timeout", "send_timeout", "keepalive_timeout",
                 "large_client_header_buffers"):
        assert find(srv, name), name
    assert find(srv, "root")[0].args == ["/usr/share/nginx/html"]


def test_security_headers_are_set_always_at_server_level(tree):
    headers = {d.args[0]: d.args for d in find(server(tree).block, "add_header")}
    assert all(args[-1] == "always" for args in headers.values())
    csp = headers["Content-Security-Policy"][1]
    for needle in ("default-src 'self'", "frame-ancestors 'none'", "object-src 'none'", "base-uri 'self'",
                   "form-action 'self'", "script-src 'self'", "connect-src 'self'"):
        assert needle in csp, needle
    assert "'unsafe-eval'" not in csp and "script-src 'self' 'unsafe-inline'" not in csp
    assert headers["X-Content-Type-Options"][1] == "nosniff"
    assert headers["X-Frame-Options"][1] == "DENY"
    assert headers["Referrer-Policy"][1] == "no-referrer"
    assert "camera=()" in headers["Permissions-Policy"][1] and "microphone=()" in headers["Permissions-Policy"][1]
    assert headers["Cross-Origin-Opener-Policy"][1] == "same-origin"
    assert headers["Cross-Origin-Resource-Policy"][1] == "same-origin"


def test_hsts_is_only_sent_behind_tls(tree):
    srv = server(tree).block
    (hsts,) = [d for d in find(srv, "add_header") if d.args[0] == "Strict-Transport-Security"]
    assert hsts.args[1] == "$pulseai_hsts", "HSTS must come from the X-Forwarded-Proto map, not a literal"
    (m,) = [d for d in find(tree, "map") if d.args[1] == "$pulseai_hsts"]
    assert m.args[0] == "$http_x_forwarded_proto"
    entries = {tuple(e.args) for e in m.block}
    default = next(e for e in m.block if e.name == "default")
    assert default.args == [""], "no HSTS by default (plain HTTP)"
    assert any(e.name == "https" and e.args[0].startswith("max-age=") for e in m.block)
    assert len(entries) == 2


def test_no_add_header_inside_locations_because_they_would_drop_the_security_headers(tree):
    for pattern, loc in locations(tree).items():
        assert not find(loc.block, "add_header"), f"location {pattern}: add_header here discards the server-level headers"


def test_cache_policy_hashed_assets_immutable_everything_else_revalidated(tree):
    (m,) = [d for d in find(tree, "map") if d.args[1] == "$pulseai_cache_control"]
    by_pattern = {e.name: e.args[0] for e in m.block}
    assert by_pattern["default"] == "no-cache"
    assert by_pattern["~^/assets/"] == "public, max-age=31536000, immutable"
    assert by_pattern["~^/(api|ws)(/|$)"] == "no-store"
    keys = [e.name for e in m.block]
    assert keys.index("~^/assets/") < keys.index("~^/(api|ws)(/|$)"), "regex order decides the winner"
    (hdr,) = [d for d in find(server(tree).block, "add_header") if d.args[0] == "Cache-Control"]
    assert hdr.args[1] == "$pulseai_cache_control"
    assets = locations(tree)["/assets/"]
    assert find(assets.block, "try_files")[0].args == ["$uri", "=404"], "a missing hashed file is a 404, not index.html"


def test_spa_fallback_serves_index_html(tree):
    spa = locations(tree)["/"]
    assert find(spa.block, "try_files")[0].args == ["$uri", "/index.html"]
    assert find(spa.block, "limit_except"), "static site: GET and HEAD only"


def test_gzip_on_for_text_but_never_for_json(tree):
    assert find(tree, "gzip")[0].args == ["on"]
    types = " ".join(find(tree, "gzip_types")[0].args)
    assert "text/css" in types and "javascript" in types
    assert "json" not in types, "BREACH: do not compress token-bearing API responses"


def test_api_is_proxied_same_origin_with_dns_re_resolution_and_rate_limit(tree):
    api = locations(tree)["/api/"].block
    (pp,) = find(api, "proxy_pass")
    assert pp.args == ["http://$pulseai_upstream"], "variable upstream: resolved per request, request URI passed unchanged"
    assert find(api, "resolver") and find(api, "set")[0].args == ["$pulseai_upstream", "backend:8000"]
    assert find(api, "limit_req") and find(api, "limit_req_status")[0].args == ["429"]
    set_headers = {d.args[0]: d.args[1] for d in find(api, "proxy_set_header")}
    assert set_headers["X-Forwarded-For"] == "$remote_addr", "overwrite, never append a client-supplied chain"
    assert set_headers["X-Forwarded-Proto"] == "$pulseai_proto"
    hidden = {d.args[0] for d in find(api, "proxy_hide_header")}
    assert {"Cache-Control", "X-Content-Type-Options", "Strict-Transport-Security"} <= hidden


def test_websocket_location_upgrades_and_limits_connections(tree):
    ws = locations(tree)["= /ws"].block
    set_headers = {d.args[0]: d.args[1] for d in find(ws, "proxy_set_header")}
    assert set_headers["Upgrade"] == "$http_upgrade"
    assert set_headers["Connection"] == "$connection_upgrade"
    assert find(ws, "proxy_http_version")[0].args == ["1.1"]
    assert find(ws, "limit_conn")
    assert find(ws, "proxy_buffering")[0].args == ["off"]
    (m,) = [d for d in find(tree, "map") if d.args[1] == "$connection_upgrade"]
    assert {e.name: e.args[0] for e in m.block} == {"default": "upgrade", "": "close"}


def test_real_client_ip_is_trusted_only_from_the_proxy_cidr(tree):
    srv = server(tree).block
    assert find(srv, "set_real_ip_from")[0].args == [dockerfile_defaults()["PULSEAI_TRUSTED_PROXY"]]
    assert find(srv, "set_real_ip_from")[0].args[0] not in ("0.0.0.0/0", "all")
    assert find(srv, "real_ip_header")[0].args == ["X-Forwarded-For"]


def test_dotfiles_are_not_served_and_health_endpoint_needs_no_backend(tree):
    locs = locations(tree)
    assert find(locs["~ /\\."].block, "return")[0].args == ["404"]
    assert find(locs["= /healthz"].block, "return")[0].args[0] == "200"
    assert not find(locs["= /healthz"].block, "proxy_pass")


def test_access_log_format_omits_query_strings():
    (fmt,) = find(parse(render()), "log_format")
    assert "$uri" in fmt.args[1] and "$request_uri" not in fmt.args[1] and "$request\"" not in fmt.args[1]


def test_overridden_variables_render_into_csp_and_upstream():
    tree = parse(render({"PULSEAI_CSP_CONNECT_EXTRA": "wss://pulseai.example.org",
                         "PULSEAI_BACKEND_UPSTREAM": "api.internal:9000"}))
    csp = {d.args[0]: d.args[1] for d in find(server(tree).block, "add_header")}["Content-Security-Policy"]
    assert "connect-src 'self' wss://pulseai.example.org;" in csp
    assert find(locations(tree)["/api/"].block, "set")[0].args[1] == "api.internal:9000"


def test_nginx_t_when_a_binary_is_available(tmp_path):
    nginx = shutil.which("nginx")
    if not nginx:
        pytest.skip("no nginx binary: syntax was checked by the stdlib parser only, not by nginx")
    rendered = render().replace("/var/log/nginx/access.log", str(tmp_path / "access.log"))
    (tmp_path / "default.conf").write_text(rendered)
    main = tmp_path / "nginx.conf"
    main.write_text(
        f"pid {tmp_path}/nginx.pid;\nerror_log {tmp_path}/error.log;\nevents {{}}\n"
        f"http {{\n  client_body_temp_path {tmp_path}/b;\n  proxy_temp_path {tmp_path}/p;\n"
        f"  fastcgi_temp_path {tmp_path}/f;\n  uwsgi_temp_path {tmp_path}/u;\n  scgi_temp_path {tmp_path}/s;\n"
        f"  include {tmp_path}/default.conf;\n}}\n")
    proc = subprocess.run([nginx, "-t", "-c", str(main), "-e", str(tmp_path / "e.log")],
                          capture_output=True, text=True, timeout=30)
    out = proc.stdout + proc.stderr
    if proc.returncode != 0 and re.search(r"invalid option|unknown option|Permission denied", out):
        pytest.skip(f"nginx -t could not run in this environment: {out.strip()[:200]}")
    assert proc.returncode == 0, out
