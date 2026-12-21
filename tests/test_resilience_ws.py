"""WebSocket guards (A20): client cap, per-send timeout, eviction of slow/dead clients, inbound
size and rate limits, cleanup on every exit path. Fake sockets: no network."""
import asyncio
import json
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import main


class FakeWS:
    """Just enough of starlette.websockets.WebSocket for ConnectionManager."""
    _port = 40000

    def __init__(self, mode="ok", inbound=None):
        FakeWS._port += 1
        self.client = SimpleNamespace(host="10.1.1.1", port=FakeWS._port)
        self.headers = {"user-agent": "pytest"}
        self.state = SimpleNamespace()
        self.query_params = {}
        self.mode = mode
        self.sent = []
        self.closed_code = None
        self.accepted = False
        self.inbound = list(inbound or [])

    async def accept(self):
        self.accepted = True

    async def send_text(self, msg):
        if self.mode == "slow":
            await asyncio.sleep(30)            # a client whose TCP window is full
        if self.mode == "dead":
            raise RuntimeError("socket closed")
        self.sent.append(msg)

    async def close(self, code=1000):
        self.closed_code = code

    async def receive(self):
        if self.mode == "recv_error":
            raise ValueError("protocol violation")
        if self.inbound:
            return self.inbound.pop(0)
        return {"type": "websocket.disconnect", "code": 1000}


def text(s):
    return {"type": "websocket.receive", "text": s}


@pytest.fixture
def mgr():
    m = main.ConnectionManager()
    m.send_timeout_s = 0.1
    yield m
    for ws in list(m.active_connections):
        m.disconnect(ws)
    main.state.active_viewers.clear()


def run(coro):
    return asyncio.run(coro)


def test_cap_refuses_extra_clients_with_1013_and_counts_them(mgr):
    mgr.max_clients = 3
    async def go():
        socks = [FakeWS() for _ in range(5)]
        results = [await mgr.connect(s) for s in socks]
        return socks, results
    socks, results = run(go())
    assert results == [True, True, True, False, False]
    assert len(mgr.active_connections) == 3
    assert [s.closed_code for s in socks] == [None, None, None, 1013, 1013]
    assert all(len(s.sent) == 1 and json.loads(s.sent[0])["type"] == "snapshot" for s in socks[:3])
    assert socks[3].sent == []                      # a refused client gets no data
    assert mgr.stats()["rejected_over_cap"] == 2 and mgr.stats()["clients"] == 3


def test_a_freed_slot_can_be_used_again(mgr):
    mgr.max_clients = 1
    async def go():
        a, b = FakeWS(), FakeWS()
        assert await mgr.connect(a) is True
        assert await mgr.connect(b) is False
        mgr.disconnect(a)
        c = FakeWS()
        assert await mgr.connect(c) is True
    run(go())


def test_default_cap_is_20():
    assert main.ConnectionManager().max_clients == 20


def test_slow_client_is_evicted_and_does_not_delay_the_others(mgr):
    async def go():
        good1, slow, good2 = FakeWS(), FakeWS(), FakeWS()
        for s in (good1, slow, good2):
            await mgr.connect(s)
        slow.mode = "slow"                           # becomes slow after connecting
        t0 = time.monotonic()
        await mgr.broadcast('{"type":"prediction"}')
        return time.monotonic() - t0, good1, slow, good2
    took, good1, slow, good2 = run(go())
    assert took < 0.5                                # one send timeout (0.1 s), not 30 s and not one per client
    assert slow not in mgr.active_connections and slow.closed_code == 1013
    assert good1.sent[-1] == good2.sent[-1] == '{"type":"prediction"}'
    assert mgr.stats()["evicted_slow"] == 1 and mgr.stats()["clients"] == 2


def test_dead_client_is_evicted_and_viewer_state_cleaned(mgr):
    async def go():
        ok, dead = FakeWS(), FakeWS()
        await mgr.connect(ok)
        await mgr.connect(dead)
        dead.mode = "dead"
        before = len(main.state.active_viewers)
        await mgr.broadcast("x")
        return ok, dead, before
    ok, dead, before = run(go())
    assert mgr.active_connections == [ok]
    assert mgr.stats()["evicted_error"] == 1
    assert len(main.state.active_viewers) == before - 1


def test_a_client_that_dies_during_the_snapshot_is_refused(mgr):
    async def go():
        ws = FakeWS(mode="dead")
        return ws, await mgr.connect(ws)
    ws, ok = run(go())
    assert ok is False and mgr.active_connections == [] and mgr.stats()["evicted_error"] == 1


def test_disconnect_is_idempotent(mgr):
    from audit_log import stable_client_id

    async def go():
        ws = FakeWS()
        await mgr.connect(ws)
        vid = stable_client_id(f"{ws.client.host}:{ws.client.port}", "pytest")
        def count():
            return sum(1 for r in main.state.audit_logger.recent(1000)
                       if r["event_type"] == "viewer_disconnected" and r["payload"].get("viewer_id") == vid)
        base = count()                        # the audit file outlives test runs
        mgr.disconnect(ws)
        once = count() - base
        mgr.disconnect(ws)                    # e.g. an eviction followed by the endpoint's own cleanup
        return ws, once, count() - base
    ws, once, twice = run(go())
    assert ws not in mgr.active_connections
    assert once == 1 and twice == 1           # one audit record, not two


def test_oversize_inbound_message_closes_with_1009(mgr):
    mgr.max_message_bytes = 64
    async def go():
        ws = FakeWS(inbound=[text("ok"), text("x" * 65), text("never read")])
        await mgr.connect(ws)
        await mgr.serve(ws)
        return ws
    ws = run(go())
    assert ws.closed_code == 1009 and ws not in mgr.active_connections
    assert ws.inbound == [text("never read")]
    assert mgr.stats()["inbound_oversize"] == 1


def test_multibyte_text_is_measured_in_bytes(mgr):
    mgr.max_message_bytes = 10
    async def go():
        ws = FakeWS(inbound=[text("\u20ac" * 4)])        # 4 characters, 12 bytes
        await mgr.connect(ws)
        await mgr.serve(ws)
        return ws
    assert run(go()).closed_code == 1009


def test_inbound_flood_closes_with_1008(mgr):
    async def go():
        ws = FakeWS(inbound=[text("ping")] * 200)
        await mgr.connect(ws)
        await mgr.serve(ws)
        return ws
    ws = run(go())
    assert ws.closed_code == 1008 and len(ws.inbound) > 150      # stopped after the 20-message burst
    assert mgr.stats()["inbound_flood"] == 1


def test_unexpected_receive_error_still_cleans_up(mgr):
    async def go():
        ws = FakeWS(mode="recv_error")
        await mgr.connect(ws)
        assert ws in mgr.active_connections
        await mgr.serve(ws)                                        # must not raise
        return ws
    ws = run(go())
    assert ws not in mgr.active_connections


def test_normal_disconnect_cleans_up(mgr):
    async def go():
        ws = FakeWS(inbound=[text("hi")])
        await mgr.connect(ws)
        await mgr.serve(ws)
        return ws
    ws = run(go())
    assert ws not in mgr.active_connections and ws.closed_code is None


def test_many_broadcasts_with_a_dead_client_stay_bounded(mgr):
    async def go():
        socks = [FakeWS() for _ in range(10)]
        for s in socks:
            await mgr.connect(s)
        socks[0].mode = "dead"
        for i in range(50):
            await mgr.broadcast(str(i))
        return socks
    socks = run(go())
    assert len(mgr.active_connections) == 9 and len(socks[1].sent) == 51      # snapshot + 50 broadcasts


def test_real_endpoint_refuses_the_client_over_the_cap(monkeypatch):
    from starlette.websockets import WebSocketDisconnect
    monkeypatch.setattr(main.manager, "max_clients", 1)
    client = TestClient(main.app)
    with client.websocket_connect("/ws") as first:
        assert first.receive_json()["type"] == "snapshot"
        with client.websocket_connect("/ws") as second:
            with pytest.raises(WebSocketDisconnect) as exc:
                second.receive_json()
            assert exc.value.code == 1013
    assert len(main.manager.active_connections) == 0
