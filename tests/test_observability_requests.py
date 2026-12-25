"""A12: request-id round trip, access log, route-template labels, websocket outcomes."""
import json
import logging

import pytest
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient

import observability as obs
from obs_helpers import capture_logs, parse_prom, value_of


def make_app():
    app = FastAPI()
    log = logging.getLogger("test.a12.route")

    @app.get("/items/{item_id}")
    def item(item_id: str):
        log.info("inside handler")  # must carry the request id of this request
        return {"id": item_id}

    @app.post("/echo")
    async def echo(payload: dict):
        return {"n": len(payload)}

    @app.get("/boom")
    def boom():
        raise RuntimeError("exploded with Bearer LEAKYBEARER12345 inside")

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.websocket("/ws-ok")
    async def ws_ok(ws: WebSocket):
        await ws.accept()
        await ws.close()

    @app.websocket("/ws-no")
    async def ws_no(ws: WebSocket):
        await ws.close(code=1008)

    app.add_middleware(obs.ObservabilityMiddleware)
    return app


@pytest.fixture(autouse=True)
def quiet_test_client_logging():
    """httpx (the TestClient transport) logs the full URL, query included. That is the client side."""
    lg = logging.getLogger("httpx")
    old = lg.level
    lg.setLevel(logging.WARNING)
    yield
    lg.setLevel(old)


@pytest.fixture
def client():
    return TestClient(make_app(), raise_server_exceptions=False)


def access_rows(stream):
    rows = [json.loads(line) for line in stream.getvalue().splitlines()]
    return [r for r in rows if r["logger"] == "pulseai.access"]


def test_sane_inbound_request_id_is_kept_and_echoed(client):
    r = client.get("/items/1", headers={"X-Request-ID": "client-req.0123:abc"})
    assert r.headers["x-request-id"] == "client-req.0123:abc"


@pytest.mark.parametrize("bad", ["short", "x" * 65, "has space in it 123", "semi;colon;12345", "caf\u00e9-12345678",
                                 "a" * 10 + "\r\nX-Evil: 1"])
def test_hostile_inbound_request_id_is_replaced(client, bad):
    try:
        r = client.get("/items/1", headers={"X-Request-ID": bad})
    except Exception:  # the HTTP client itself may refuse to send CR/LF: that is also safe
        return
    rid = r.headers["x-request-id"]
    assert rid != bad and len(rid) == 32 and int(rid, 16) >= 0 and "x-evil" not in r.headers


def test_generated_ids_are_unique_and_header_not_duplicated(client):
    ids = {client.get("/items/1").headers["x-request-id"] for _ in range(20)}
    assert len(ids) == 20
    assert len(client.get("/items/1").headers.get_list("x-request-id")) == 1


def test_request_id_is_in_logs_emitted_while_handling_the_request(client):
    with capture_logs() as stream:
        rid = client.get("/items/42", headers={"X-Request-ID": "trace-abcdef123456"}).headers["x-request-id"]
        other = client.get("/items/43").headers["x-request-id"]
    rows = [json.loads(line) for line in stream.getvalue().splitlines()]
    inside = [r for r in rows if r["msg"] == "inside handler"]
    assert [r["request_id"] for r in inside] == [rid, other]
    assert rid == "trace-abcdef123456"
    assert obs.request_id_var.get() == "-"  # the context is reset after the request


def test_access_log_has_template_not_path_values_query_or_body(client):
    with capture_logs() as stream:
        client.get("/items/PATIENT-SECRET-77?token=QUERYSECRET&api_key=KEY99")
        client.post("/echo", json={"ecg": [1, 2, 3], "name": "BODYSECRET"})
    out = stream.getvalue()
    for secret in ("PATIENT-SECRET-77", "QUERYSECRET", "KEY99", "BODYSECRET"):
        assert secret not in out
    rows = access_rows(stream)
    assert [r["route"] for r in rows] == ["/items/{item_id}", "/echo"]
    first = rows[0]
    assert first["method"] == "GET" and first["status"] == 200 and first["bytes"] > 0
    assert first["duration_ms"] >= 0 and first["request_id"]
    assert set(first) == {"ts", "level", "logger", "msg", "request_id", "method", "route", "status",
                          "duration_ms", "bytes"}  # nothing else (no client address, no user agent)


def test_unhandled_error_is_a_500_in_log_and_metric_without_leaking_the_message(client):
    before = obs.HTTP_REQUESTS.value(route="/boom", method="GET", status="500")
    with capture_logs() as stream:
        r = client.get("/boom")
    assert r.status_code == 500
    assert obs.HTTP_REQUESTS.value(route="/boom", method="GET", status="500") == before + 1
    assert "LEAKYBEARER12345" not in stream.getvalue()
    rows = access_rows(stream)
    assert rows[0]["status"] == 500 and rows[0]["level"] == "ERROR"


def test_probes_are_quiet_at_info_but_failures_are_not(client):
    with capture_logs(level=logging.INFO) as stream:
        client.get("/health")
    assert access_rows(stream) == []
    with capture_logs(level=logging.DEBUG) as stream:
        client.get("/health")
    assert len(access_rows(stream)) == 1


def test_404_flood_and_odd_methods_do_not_create_new_series(client):
    before = len(obs.HTTP_REQUESTS._series)
    for i in range(300):
        client.get(f"/nope/{i}/path-{i}")
    client.request("FOO", "/items/1")
    client.request("PURGE", "/zzz")
    routes = {k[0] for k in obs.HTTP_REQUESTS._series}
    assert "unmatched" in routes and not any(r.startswith("/nope") for r in routes)
    assert len(obs.HTTP_REQUESTS._series) <= before + 6
    assert {k[1] for k in obs.HTTP_REQUESTS._series} <= {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "OTHER"}


def test_series_cap_folds_extra_label_values_into_overflow():
    c = obs.Counter("t_cap_total", "x", ("who",))
    for i in range(obs.MAX_SERIES_PER_METRIC + 300):
        c.inc(who=f"user-{i}")
    assert len(c._series) == obs.MAX_SERIES_PER_METRIC + 1
    assert c.value(who=obs.OVERFLOW) == 300 and sum(c._series.values()) == obs.MAX_SERIES_PER_METRIC + 300


def test_a_websocket_refused_before_it_opens_is_counted(client):
    """An open socket is counted by main.websocket_endpoint, after sign-in and the client cap."""
    acc, rej = (obs.WS_CONNECTIONS.value(outcome=o) for o in ("accepted", "rejected"))
    with client.websocket_connect("/ws-ok"):
        pass
    with pytest.raises(Exception):
        with client.websocket_connect("/ws-no"):
            pass
    assert obs.WS_CONNECTIONS.value(outcome="accepted") == acc
    assert obs.WS_CONNECTIONS.value(outcome="rejected") == rej + 1


def test_in_flight_gauge_returns_to_zero(client):
    base = obs.HTTP_IN_FLIGHT._series.get((), 0)
    for _ in range(5):
        client.get("/items/1")
    client.get("/boom")
    assert obs.HTTP_IN_FLIGHT._series.get((), 0) == base
