"""HTTP and WebSocket behaviour of the auth layer, through the real FastAPI app (main.app)."""
import json

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import auth
import main
import observability as obs
from auth_helpers import API_KEY, PASSWORDS, ROLE_OF, Clock, bearer, make_service
from ecg_synth import strip


@pytest.fixture
def events():
    return []


@pytest.fixture
def svc(monkeypatch, events):
    """Auth ON for main.app with fast hashes and controllable clocks; restored after the test."""
    service = make_service()
    service.audit = lambda event, payload: events.append((event, payload))
    monkeypatch.setitem(main.app.state._state, "auth", service)
    return service


@pytest.fixture
def client():
    return TestClient(main.app)


def login(client, user, password=None):
    return client.post("/api/auth/login", json={"username": user, "password": password or PASSWORDS[user]})


# ------------------------------------------------------------------ role matrix
# Written out by hand from CONTRACTS C1, deliberately NOT derived from auth.ROUTE_POLICY.
EXPECTED = {
    ("GET", "/health"): "public",
    ("GET", "/api/health"): "public",
    ("GET", "/ready"): "public",
    ("GET", "/metrics"): "public",
    ("GET", "/api/patient"): "viewer",
    ("DELETE", "/api/patient"): "operator",
    ("GET", "/api/privacy/notice"): "viewer",
    ("POST", "/api/consent"): "operator",
    ("GET", "/api/consent/{consent_id}"): "operator",
    ("DELETE", "/api/consent/{consent_id}"): "operator",
    ("POST", "/api/privacy/erase"): "admin",
    ("POST", "/api/auth/login"): "public",
    ("GET", "/api/auth/me"): "viewer",
    ("POST", "/api/auth/refresh"): "viewer",
    ("POST", "/api/auth/logout"): "viewer",
    ("GET", "/api/ecg"): "viewer",
    ("GET", "/api/diagnostic"): "viewer",
    ("POST", "/api/predict"): "operator",
    ("POST", "/api/patient"): "operator",
    ("POST", "/api/source"): "operator",
    ("POST", "/api/simulation/mode"): "operator",
    ("POST", "/api/ingest"): "operator",
    ("GET", "/api/replay"): "operator",
    ("POST", "/api/replay/start"): "operator",
    ("POST", "/api/config/wireless"): "operator",
    ("GET", "/api/config/filters"): "operator",
    ("POST", "/api/config/filters"): "operator",
    ("GET", "/api/audit/recent"): "admin",
    ("POST", "/api/firebase/publish-benchmark"): "admin",
}
RANK = {"public": -1, "viewer": 0, "operator": 1, "admin": 2}
# public at the auth layer, then gated by the route itself (A12: loopback, PULSEAI_METRICS_TOKEN, or an admin role)
SELF_GATED = {("GET", "/metrics")}


def _iter_api_routes(routes, prefix=""):
    """Every APIRoute, including those of included routers (newer FastAPI wraps them in an _IncludedRouter)."""
    for route in routes:
        if isinstance(route, APIRoute):
            yield prefix, route
            continue
        inner = getattr(route, "original_router", None) or route
        sub = getattr(inner, "routes", None)
        if sub:
            ctx = getattr(route, "include_context", None)
            yield from _iter_api_routes(sub, prefix + (getattr(ctx, "prefix", "") or ""))


def _http_routes():
    for prefix, route in _iter_api_routes(main.app.routes):
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
            yield method, prefix + route.path


def test_every_route_in_the_app_has_an_expected_level():
    """A new route must be added to EXPECTED (and so to auth.ROUTE_POLICY) or this test fails."""
    unlisted = {(m, p) for m, p in _http_routes()} - set(EXPECTED)
    assert not unlisted, f"routes without a role decision: {sorted(unlisted)}"
    stale = set(EXPECTED) - {(m, p) for m, p in _http_routes()}
    assert not stale, f"EXPECTED lists routes that no longer exist: {sorted(stale)}"


def test_policy_table_agrees_with_the_hand_written_matrix():
    for (method, path), level in EXPECTED.items():
        assert auth.policy_level(method, path) == level, (method, path)


def test_unknown_routes_fail_closed_to_admin():
    assert auth.policy_level("GET", "/api/some/new/thing") == "admin"
    assert auth.policy_level("DELETE", "/api/ecg") == "admin"  # method not in the table: not silently viewer


def test_privacy_and_consent_routes_have_levels_even_before_they_exist():
    assert auth.policy_level("POST", "/api/consent") == "operator"
    assert auth.policy_level("DELETE", "/api/consent/{consent_id}") == "operator"
    assert auth.policy_level("GET", "/api/privacy/notice") == "viewer"
    assert auth.policy_level("POST", "/api/privacy/erase") == "admin"


CALLERS = ["none", "garbage", "viewer", "operator", "admin", "apikey"]


def _headers(svc, caller):
    if caller == "none":
        return {}
    if caller == "garbage":
        return {"Authorization": "Bearer not.a.token"}
    if caller == "apikey":
        return {"X-API-Key": API_KEY}
    return bearer(svc, {"viewer": "vera", "operator": "oscar", "admin": "alice"}[caller])


def _caller_rank(caller):
    return {"none": -1, "garbage": -1, "viewer": 0, "operator": 1, "admin": 2, "apikey": 1}[caller]


@pytest.mark.parametrize("method,path", sorted(EXPECTED))
@pytest.mark.parametrize("caller", CALLERS)
def test_role_matrix(svc, client, method, path, caller):
    level = EXPECTED[(method, path)]
    r = client.request(method, path, headers=_headers(svc, caller))
    if (method, path) in SELF_GATED:
        assert r.status_code != 401  # the auth layer lets it through; the route applies its own gate
    elif level == "public":
        assert r.status_code not in (401, 403), r.text
    elif _caller_rank(caller) < 0:
        assert r.status_code == 401
        assert r.headers["www-authenticate"] == "Bearer"
    elif _caller_rank(caller) < RANK[level]:
        assert r.status_code == 403
        assert r.json() == {"detail": "Forbidden"}
    else:
        # Allowed: the handler (or request validation) answers, never the auth layer.
        assert r.status_code not in (401, 403), (r.status_code, r.text)


def test_x_api_key_cannot_reach_admin_routes(svc, client):
    assert client.get("/api/audit/recent", headers={"X-API-Key": API_KEY}).status_code == 403
    assert client.post("/api/firebase/publish-benchmark", json={}, headers={"X-API-Key": API_KEY}).status_code == 403


def test_machine_key_still_reaches_predict_and_ingest(svc, client):
    r = client.post("/api/predict", json={"ecg_window": [float(v) for v in strip(hr=72)]}, headers={"X-API-Key": API_KEY})
    assert r.status_code == 200 and r.json()["category"] == "REGULAR_NO_AF"


# ------------------------------------------------------------------- no secrets in URLs

def test_no_route_takes_a_credential_as_a_query_parameter():
    banned = {"api_key", "apikey", "token", "access_token", "password", "secret", "key", "authorization"}
    for _, route in _iter_api_routes(main.app.routes):
        names = {p.name.lower() for p in route.dependant.query_params}
        assert not names & banned, (route.path, names & banned)


def test_credentials_in_the_url_are_ignored(svc, client):
    tok = svc.issue_token("alice", "admin")[0]
    assert client.get(f"/api/ecg?api_key={API_KEY}").status_code == 401
    assert client.get(f"/api/ecg?token={tok}&access_token={tok}").status_code == 401


# --------------------------------------------------------------------------- login

def test_login_success_shape(svc, client, events):
    r = login(client, "oscar")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"access_token", "token_type", "role", "expires_in"}
    assert body["token_type"] == "bearer" and body["role"] == "operator" and body["expires_in"] == 900
    me = client.get("/api/auth/me", headers={"Authorization": "Bearer " + body["access_token"]})
    assert me.json() == {"username": "oscar", "role": "operator", "expires_in": 900}
    assert [e for e, _ in events] == ["auth_login_ok"]


def test_unknown_user_and_bad_password_are_indistinguishable(svc, client):
    a = login(client, "oscar", "wrong password here")
    b = login(client, "nobody", "wrong password here")
    c = login(client, "nobody", PASSWORDS["oscar"])
    assert (a.status_code, a.json()) == (b.status_code, b.json()) == (c.status_code, c.json()) == (401, {"detail": "invalid credentials"})
    assert a.headers.get("www-authenticate") == b.headers.get("www-authenticate")


def test_login_runs_a_hash_for_unknown_users_too(svc, client, monkeypatch):
    calls = []
    real = auth.verify_password
    monkeypatch.setattr(auth, "verify_password", lambda pw, stored: calls.append(stored) or real(pw, stored))
    login(client, "nobody", "whatever password")
    login(client, "oscar", "whatever password")
    assert len(calls) == 2 and all(c.startswith("scrypt$1024$") for c in calls)   # dummy uses the users' own cost


def test_login_audit_never_holds_passwords_tokens_or_unknown_names(svc, client, events):
    login(client, "oscar", "wrong password here")
    login(client, "pasted-my-password-by-mistake", "x")
    tok = login(client, "oscar").json()["access_token"]
    dump = json.dumps(events)
    assert "wrong password here" not in dump and PASSWORDS["oscar"] not in dump and tok not in dump
    assert "pasted-my-password-by-mistake" not in dump
    failed = [p for e, p in events if e == "auth_login_failed"]
    assert failed[0]["user"] == "oscar" and "user_ref" in failed[1] and "user" not in failed[1]


def test_login_throttle_per_username_and_ip(svc, client):
    mono = svc.login_failures._clock
    for _ in range(5):
        assert login(client, "oscar", "wrong password here").status_code == 401
    r = login(client, "oscar", PASSWORDS["oscar"])          # even the right password is refused while blocked
    assert r.status_code == 429
    assert int(r.headers["retry-after"]) >= 1
    assert login(client, "vera").status_code == 200          # another username from the same IP is unaffected
    assert login(client, "OSCAR", PASSWORDS["oscar"]).status_code == 429    # case does not dodge the key
    mono.advance(61)
    assert login(client, "oscar").status_code == 200
    assert login(client, "oscar", "wrong password here").status_code == 401   # success reset the counter: count restarts at 1


def test_throttled_attempts_do_not_extend_the_block(svc, client):
    mono = svc.login_failures._clock
    for _ in range(5):
        login(client, "oscar", "wrong password here")
    for _ in range(20):
        assert login(client, "oscar", "wrong password here").status_code == 429
    mono.advance(61)
    assert login(client, "oscar").status_code == 200


def test_login_ip_bucket(monkeypatch, client):
    service = make_service(rate_limit=True, login_ip_burst=3, login_ip_per_minute=60)
    monkeypatch.setitem(main.app.state._state, "auth", service)
    codes = [login(client, "nobody", "x").status_code for _ in range(5)]
    assert codes == [401, 401, 401, 429, 429]
    assert login(client, "nobody", "x").headers["retry-after"] == "1"
    service.login_ip_bucket._clock.advance(5)
    assert login(client, "nobody", "x").status_code == 401


def test_login_when_auth_is_off_is_404(monkeypatch, client):
    monkeypatch.setitem(main.app.state._state, "auth", make_service(enabled=False, api_key=""))
    assert login(client, "oscar").status_code == 404


def test_login_rejects_oversized_fields_and_bad_bodies(svc, client):
    assert client.post("/api/auth/login", json={"username": "u" * 65, "password": "x"}).status_code == 422
    assert client.post("/api/auth/login", json={"username": "u", "password": "x" * 257}).status_code == 422
    assert client.post("/api/auth/login", json={"username": "u"}).status_code == 422
    assert client.post("/api/auth/login", content=b"not json").status_code == 422


def test_login_with_api_key_only_deployment_is_a_plain_401(monkeypatch, client):
    monkeypatch.setitem(main.app.state._state, "auth", auth.AuthService(auth.AuthConfig(enabled=True, api_key=API_KEY, token_secret=b"s" * 32)))
    r = login(client, "oscar")
    assert (r.status_code, r.json()) == (401, {"detail": "invalid credentials"})


# ------------------------------------------------ refresh / logout / revocation / expiry

def test_refresh_issues_a_new_token_and_retires_the_old_one(svc, client):
    old = login(client, "oscar").json()["access_token"]
    r = client.post("/api/auth/refresh", headers={"Authorization": f"Bearer {old}"})
    assert r.status_code == 200
    new = r.json()
    assert new["access_token"] != old and new["role"] == "operator" and new["expires_in"] == 900
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {old}"}).status_code == 401
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {new['access_token']}"}).status_code == 200


def test_logout_revokes_the_token(svc, client):
    tok = login(client, "vera").json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    assert client.get("/api/ecg", headers=h).status_code == 200
    assert client.post("/api/auth/logout", headers=h).json() == {"status": "logged_out"}
    assert client.get("/api/ecg", headers=h).status_code == 401
    assert client.post("/api/auth/logout", headers=h).status_code == 401   # already revoked


def test_expired_token_is_401_and_refresh_cannot_revive_it(svc, client):
    tok = login(client, "oscar").json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    svc._clock.advance(899)
    assert client.get("/api/ecg", headers=h).status_code == 200
    svc._clock.advance(1)
    assert client.get("/api/ecg", headers=h).status_code == 401
    assert client.post("/api/auth/refresh", headers=h).status_code == 401


def test_tampered_token_over_http(svc, client):
    tok = login(client, "vera").json()["access_token"]
    body, sig = tok.split(".")
    forged = auth._b64u(json.dumps({"sub": "vera", "role": "admin", "exp": 2_000_000_000, "jti": "x"}, separators=(",", ":")).encode()) + "." + sig
    assert client.get("/api/audit/recent", headers={"Authorization": f"Bearer {forged}"}).status_code == 401
    assert client.get("/api/ecg", headers={"Authorization": f"Bearer {body}.{sig[:-2]}AA"}).status_code == 401


def test_api_key_cannot_refresh_or_hold_a_session(svc, client):
    assert client.post("/api/auth/refresh", headers={"X-API-Key": API_KEY}).status_code == 400
    assert client.post("/api/auth/logout", headers={"X-API-Key": API_KEY}).json() == {"status": "no_session"}
    assert client.get("/api/auth/me", headers={"X-API-Key": API_KEY}).json()["role"] == "operator"


def test_removed_user_loses_access_immediately(tmp_path, monkeypatch, client):
    path = tmp_path / "users.json"
    mapping = {u: {"pw_hash": auth.hash_password(PASSWORDS[u], n=2 ** 10), "role": ROLE_OF[u]} for u in PASSWORDS}
    path.write_text(json.dumps(mapping))
    mono = Clock(50.0)
    service = make_service(users=auth.UserStore(str(path), clock=mono), mono=mono)
    monkeypatch.setitem(main.app.state._state, "auth", service)
    tok = login(client, "oscar").json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    assert client.get("/api/ecg", headers=h).status_code == 200
    del mapping["oscar"]
    path.write_text(json.dumps(mapping))
    mono.advance(2)
    assert client.get("/api/ecg", headers=h).status_code == 401
    assert login(client, "oscar").status_code == 401


def test_forbidden_is_audited_with_role_and_route_but_no_token(svc, client, events):
    h = bearer(svc, "vera")
    client.post("/api/predict", json={}, headers=h)
    name, payload = events[-1]
    assert name == "auth_forbidden" and payload["user"] == "vera" and payload["required"] == "operator"
    assert h["Authorization"].split()[1] not in json.dumps(events)


# ---------------------------------------------------------------- limits on /api/predict

def test_predict_token_bucket_per_principal(monkeypatch, client):
    service = make_service(rate_limit=True, predict_burst=2, predict_per_minute=60)
    monkeypatch.setitem(main.app.state._state, "auth", service)
    body = {"ecg_window": [float(v) for v in strip(seconds=3)]}
    op = bearer(service, "oscar")
    assert [client.post("/api/predict", json=body, headers=op).status_code for _ in range(2)] == [200, 200]
    r = client.post("/api/predict", json=body, headers=op)
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
    assert client.post("/api/predict", json=body, headers={"X-API-Key": API_KEY}).status_code == 200   # other principal
    service.predict_bucket._clock.advance(2)
    assert client.post("/api/predict", json=body, headers=op).status_code == 200


def test_unauthenticated_calls_do_not_consume_the_predict_bucket(monkeypatch, client):
    service = make_service(rate_limit=True, predict_burst=1, predict_per_minute=1)
    monkeypatch.setitem(main.app.state._state, "auth", service)
    for _ in range(5):
        assert client.post("/api/predict", json={}).status_code == 401
    assert client.post("/api/predict", json={}, headers=bearer(service, "oscar")).status_code == 400   # bucket intact


def test_predict_sample_cap_and_fs_bounds(monkeypatch, client):
    service = make_service(max_predict_samples=1000)
    monkeypatch.setitem(main.app.state._state, "auth", service)
    h = bearer(service, "oscar")
    assert client.post("/api/predict", json={"ecg_window": [0.0] * 1001}, headers=h).status_code == 413
    assert client.post("/api/predict", json={"ecg_window": [0.0] * 500, "fs": 99}, headers=h).status_code == 400
    assert client.post("/api/predict", json={"ecg_window": [0.0] * 500, "fs": 2001}, headers=h).status_code == 400
    assert client.post("/api/predict", json={"ecg_window": [0.0] * 500, "fs": "nan"}, headers=h).status_code == 400


# ---------------------------------------------------------------- body cap, headers

def test_body_cap_by_content_length(monkeypatch, client):
    service = make_service(max_body_bytes=2048)
    monkeypatch.setitem(main.app.state._state, "auth", service)
    h = bearer(service, "oscar")
    big = json.dumps({"ecg_window": [0.123456] * 1000})
    assert len(big) > 2048
    r = client.post("/api/predict", content=big, headers={**h, "Content-Type": "application/json"})
    assert r.status_code == 413 and r.json() == {"detail": "request body too large"}
    small = client.post("/api/predict", json={"ecg_window": [0.0] * 50}, headers=h)
    assert small.status_code != 413


def test_body_cap_applies_to_chunked_uploads_without_content_length(monkeypatch, client):
    service = make_service(max_body_bytes=2048)
    monkeypatch.setitem(main.app.state._state, "auth", service)
    h = {**bearer(service, "oscar"), "Content-Type": "application/json"}

    def chunks(total):
        sent = 0
        while sent < total:
            yield b" " * 500
            sent += 500

    assert client.post("/api/predict", content=chunks(10_000), headers=h).status_code == 413
    ok = client.post("/api/predict", content=chunks(1000), headers=h)
    assert ok.status_code != 413   # not a size problem (it is invalid JSON)


def test_auth_endpoints_have_a_much_smaller_body_cap(svc, client):
    r = client.post("/api/auth/login", json={"username": "u", "password": "p", "pad": "x" * 9000})
    assert r.status_code == 413


async def _drive(middleware, scope, body=b""):
    sent = []

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(msg):
        sent.append(msg)

    await middleware(scope, receive, send)
    return sent


def test_invalid_content_length_is_400_and_oversized_is_413_at_the_asgi_layer():
    import asyncio
    import http_limits

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    mw = http_limits.HttpLimitsMiddleware(app)

    def scope(cl):
        return {"type": "http", "method": "POST", "path": "/api/predict", "headers": [(b"content-length", cl)],
                "app": type("A", (), {"state": type("S", (), {"auth": make_service(max_body_bytes=1024)})()})()}

    assert asyncio.run(_drive(mw, scope(b"abc")))[0]["status"] == 400
    assert asyncio.run(_drive(mw, scope(b"-5")))[0]["status"] == 400
    assert asyncio.run(_drive(mw, scope(b"1025")))[0]["status"] == 413
    assert asyncio.run(_drive(mw, scope(b"1024")))[0]["status"] == 200


def test_security_headers_on_api_responses(svc, client):
    for path, h in [("/api/ecg", bearer(svc, "vera")), ("/api/ecg", {}), ("/health", {}), ("/api/health", {})]:
        r = client.get(path, headers=h)
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["x-frame-options"] == "DENY"
        assert r.headers["referrer-policy"] == "no-referrer"
        assert r.headers["cache-control"] == "no-store"
        assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
        assert "strict-transport-security" not in r.headers      # development: no HSTS


def test_error_responses_from_the_limits_layer_also_carry_headers(monkeypatch, client):
    monkeypatch.setitem(main.app.state._state, "auth", make_service(max_body_bytes=1024))
    r = client.post("/api/predict", content=b"x" * 2000, headers={"Content-Type": "application/json"})
    assert r.status_code == 413 and r.headers["x-content-type-options"] == "nosniff"


def test_hsts_only_in_production(monkeypatch, client):
    monkeypatch.setitem(main.app.state._state, "auth", make_service(production=True))
    assert "max-age" in client.get("/health").headers["strict-transport-security"]


def test_docs_page_is_not_given_the_api_csp(svc, client):
    r = client.get("/docs")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "content-security-policy" not in r.headers and "cache-control" not in r.headers


def test_cors_headers_survive_the_limits_layer(monkeypatch, client):
    monkeypatch.setitem(main.app.state._state, "auth", make_service(max_body_bytes=1024))
    r = client.post("/api/predict", content=b"x" * 2000, headers={"Origin": "http://localhost:5173", "Content-Type": "application/json"})
    assert r.status_code == 413 and "access-control-allow-origin" in r.headers


# -------------------------------------------------------------------- health

def test_health_is_open_and_minimal_for_anonymous_callers(svc, client):
    anon = client.get("/api/health").json()
    assert anon["auth_required"] is True
    assert set(anon) == {"status", "version", "algorithm", "regulatory_status", "auth_required"}
    assert client.get("/health").json() == anon


def test_health_is_full_for_signed_in_callers(svc, client):
    full = client.get("/api/health", headers=bearer(svc, "vera")).json()
    assert full["auth_required"] is True and "active_patient" in full and "filter_config" in full
    assert client.get("/health", headers=bearer(svc, "vera")).json().keys() == full.keys()


def test_health_with_a_stale_token_is_the_anonymous_view_not_an_error(svc, client):
    r = client.get("/api/health", headers={"Authorization": "Bearer expired.token"})
    assert r.status_code == 200 and r.json()["auth_required"] is True and "active_patient" not in r.json()


# -------------------------------------------------------------- development mode stays open

def test_dev_mode_without_auth_config_is_open_exactly_as_before(monkeypatch, client):
    monkeypatch.setitem(main.app.state._state, "auth", auth.AuthService(auth.AuthConfig.from_env({})))
    assert client.get("/api/ecg").status_code == 200
    assert client.get("/api/diagnostic").status_code == 200
    assert client.get("/api/audit/recent").status_code == 200
    r = client.post("/api/predict", json={"ecg_window": [float(v) for v in strip(hr=72)]})
    assert r.status_code == 200 and r.json()["category"] == "REGULAR_NO_AF"
    health = client.get("/api/health").json()
    assert health["auth_required"] is False and "active_patient" in health
    assert client.get("/api/auth/me").json()["role"] == "admin"


def test_dev_mode_has_no_rate_limit_by_default(monkeypatch, client):
    monkeypatch.setitem(main.app.state._state, "auth", auth.AuthService(auth.AuthConfig.from_env({})))
    body = {"ecg_window": [float(v) for v in strip(seconds=3)]}
    assert all(client.post("/api/predict", json=body).status_code == 200 for _ in range(15))


def test_the_default_app_in_this_test_process_is_open(client):
    # The 59 pre-existing tests rely on this: no PULSEAI_* auth variables are set for the suite.
    assert main.app.state.auth.config.enabled is False


# ---------------------------------------------------------------------- WebSocket

def _auth_msg(token):
    return json.dumps({"type": "auth", "token": token})


def _expect_close(ws, code=4401):
    with pytest.raises(WebSocketDisconnect) as exc:
        ws.receive_text()
    assert exc.value.code == code


def test_ws_ok_then_snapshot(svc, client):
    tok = svc.issue_token("vera", "viewer")[0]
    with client.websocket_connect("/ws") as ws:
        ws.send_text(_auth_msg(tok))
        assert ws.receive_json() == {"type": "auth_ok", "role": "viewer"}
        assert ws.receive_json()["type"] == "snapshot"


def test_ws_no_first_message_times_out_with_4401(svc, client):
    with client.websocket_connect("/ws") as ws:
        _expect_close(ws)


@pytest.mark.parametrize("first", [
    "not json", "[]", "{}", '{"type":"hello"}', '{"type":"auth"}', '{"type":"auth","token":123}',
    '{"type":"auth","token":"garbage"}', "x" * 5000,
])
def test_ws_bad_first_message_is_4401(svc, client, first):
    with client.websocket_connect("/ws") as ws:
        ws.send_text(first)
        _expect_close(ws)


def _ws_counts():
    return tuple(obs.WS_CONNECTIONS.value(outcome=o) for o in ("accepted", "rejected"))


def test_ws_refusals_count_as_refused_and_viewers_as_accepted(svc, client, monkeypatch):
    """The socket is accepted before the token is read, only so that the client sees the close code.
    Counting that as `accepted` hid every wrong token from PulseaiWebSocketStorm."""
    acc, rej = _ws_counts()
    with client.websocket_connect("/ws") as ws:
        ws.send_text(_auth_msg("garbage"))
        _expect_close(ws)
    assert _ws_counts() == (acc, rej + 1)

    tok = svc.issue_token("vera", "viewer")[0]
    monkeypatch.setattr(main.manager, "max_clients", 1)
    with client.websocket_connect("/ws") as first:
        first.send_text(_auth_msg(tok))
        assert first.receive_json()["type"] == "auth_ok" and first.receive_json()["type"] == "snapshot"
        with client.websocket_connect("/ws") as second:  # signed in, but every place is taken
            second.send_text(_auth_msg(tok))
            assert second.receive_json()["type"] == "auth_ok"
            _expect_close(second, 1013)
        assert _ws_counts() == (acc + 1, rej + 2)


def test_ws_expired_and_revoked_and_tampered_tokens_are_4401(svc, client):
    expired = svc.issue_token("vera", "viewer")[0]
    svc._clock.advance(901)
    with client.websocket_connect("/ws") as ws:
        ws.send_text(_auth_msg(expired))
        _expect_close(ws)
    svc._clock.advance(-901)
    revoked = svc.issue_token("vera", "viewer")[0]
    p = svc.verify_token(revoked)
    svc.revoke(p.jti, p.exp)
    with client.websocket_connect("/ws") as ws:
        ws.send_text(_auth_msg(revoked))
        _expect_close(ws)
    good = svc.issue_token("vera", "viewer")[0]
    with client.websocket_connect("/ws") as ws:
        ws.send_text(_auth_msg(good[:-3] + "AAA"))
        _expect_close(ws)


def test_ws_credentials_in_the_url_do_not_authenticate(svc, client):
    tok = svc.issue_token("alice", "admin")[0]
    for query in (f"?api_key={API_KEY}", f"?token={tok}", f"?access_token={tok}"):
        with client.websocket_connect("/ws" + query) as ws:
            _expect_close(ws)


def test_ws_api_key_is_not_a_ws_credential(svc, client):
    with client.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "auth", "token": API_KEY}))
        _expect_close(ws)


def test_ws_in_dev_mode_needs_no_auth_message(monkeypatch, client):
    monkeypatch.setitem(main.app.state._state, "auth", auth.AuthService(auth.AuthConfig.from_env({})))
    with client.websocket_connect("/ws") as ws:
        assert ws.receive_json()["type"] == "snapshot"


def test_ws_reauth_extends_the_session_for_the_same_user_only(svc, client):
    with client.websocket_connect("/ws") as ws:
        ws.send_text(_auth_msg(svc.issue_token("vera", "viewer")[0]))
        ws.receive_json(); ws.receive_json()
        ws.send_text(_auth_msg(svc.issue_token("vera", "viewer")[0]))
        assert ws.receive_json() == {"type": "auth_ok", "role": "viewer"}
        ws.send_text(_auth_msg(svc.issue_token("alice", "admin")[0]))   # a different user: not a renewal
        _expect_close(ws)


def test_ws_closes_when_the_token_expires(monkeypatch, client):
    service = make_service(token_ttl_seconds=1)   # re-check interval is min(5 s, time left): <= 1 s here
    monkeypatch.setitem(main.app.state._state, "auth", service)
    with client.websocket_connect("/ws") as ws:
        ws.send_text(_auth_msg(service.issue_token("vera", "viewer")[0]))
        ws.receive_json(); ws.receive_json()
        service._clock.advance(2)
        _expect_close(ws)


def test_ws_closes_when_the_token_is_revoked_by_logout(monkeypatch, client):
    service = make_service(token_ttl_seconds=1)
    monkeypatch.setitem(main.app.state._state, "auth", service)
    tok = service.issue_token("vera", "viewer")[0]
    with client.websocket_connect("/ws") as ws:
        ws.send_text(_auth_msg(tok))
        ws.receive_json(); ws.receive_json()
        assert client.post("/api/auth/logout", headers={"Authorization": f"Bearer {tok}"}).status_code == 200
        _expect_close(ws)


# ---------------------------------------------------------------- startup checks in main

def test_main_startup_refuses_unsafe_production_config(monkeypatch):
    monkeypatch.setattr(main, "DEPLOYMENT_ENV", "production")
    bad = auth.AuthService(auth.AuthConfig(enabled=True, production=True, token_secret=b"short", token_secret_generated=True))
    monkeypatch.setitem(main.app.state._state, "auth", bad)
    with pytest.raises(RuntimeError, match="PULSEAI_TOKEN_SECRET"):
        main._startup_safety_checks()
    monkeypatch.setattr(main.ingestor, "assert_secure_transport", lambda: None)
    good = make_service(production=True, token_secret=b"p" * 40, api_key="m" * 24)
    monkeypatch.setitem(main.app.state._state, "auth", good)
    monkeypatch.setattr(main, "allow_origins", ["https://dash.example"])
    main._startup_safety_checks()
    monkeypatch.setattr(main, "allow_origins", ["*"])
    with pytest.raises(RuntimeError, match="CORS"):
        main._startup_safety_checks()


def test_legacy_enforce_api_key_shim_is_inert():
    assert main._enforce_api_key(None) is None and main._enforce_api_key("anything") is None


def test_metrics_is_gated_by_its_own_check_not_by_the_role_table(svc, client, monkeypatch, caplog):
    monkeypatch.delenv("PULSEAI_METRICS_PUBLIC", raising=False)
    monkeypatch.delenv("PULSEAI_METRICS_TOKEN", raising=False)
    assert client.get("/metrics").status_code == 403                                   # anonymous, not loopback
    assert client.get("/metrics", headers=_headers(svc, "viewer")).status_code == 403
    assert client.get("/metrics", headers=_headers(svc, "operator")).status_code == 403
    assert client.get("/metrics", headers=_headers(svc, "admin")).status_code == 200
    monkeypatch.setenv("PULSEAI_METRICS_TOKEN", "scrape-token-for-the-test-0123456789")
    caplog.set_level("INFO", logger="pulseai.auth")
    assert client.get("/metrics", headers={"Authorization": "Bearer scrape-token-for-the-test-0123456789"}).status_code == 200
    assert "refused" not in caplog.text, "Prometheus comes every 15 s: a line per visit buries the real refusals"
    assert client.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 403
    assert "bearer token refused" in caplog.text
