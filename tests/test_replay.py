"""Offline replay of public recordings (ADR-0002): pack integrity, licence, and the live path."""
import hashlib
import time

import pytest
from fastapi.testclient import TestClient

import main
import replay
import rhythm

PACK = replay.load_pack()


def test_pack_carries_licence_and_attribution():
    assert PACK is not None, "backend/replay_data/cinc2017-replay-pack.json is missing"
    assert "ODC-By" in PACK["licence"]
    assert any("Clifford" in a for a in PACK["attribution"])
    assert any("Goldberger" in a for a in PACK["attribution"])
    assert "not a measure of accuracy" in PACK["caveat"]


def test_pack_follows_the_fixed_selection_rule():
    names = [r["name"] for r in PACK["records"]]
    # every strip is from the held-out half of scripts/rhythm_fit_eval.py
    assert all(hashlib.sha256(n.encode()).digest()[0] % 2 == 1 for n in names)
    assert sorted(r["label"] for r in PACK["records"]) == sorted("NNAAAOO~")
    assert all(r["seconds"] == 30 and len(replay.decode(r)) == 9000 for r in PACK["records"])
    keys = [hashlib.sha256(n.encode()).hexdigest() for n in names]
    assert keys == sorted(keys)


@pytest.mark.parametrize("rec", PACK["records"] if PACK else [], ids=lambda r: r["name"])
def test_live_analysis_of_each_strip_matches_the_recorded_result(rec):
    _, samples = replay.strip(rec["name"])
    assert len(samples) == main.BUFFER_SIZE  # one 30 s recording fills exactly one live strip
    res = main._analyse(samples, "replay-test")
    assert res["category"] == rec["expected"]["category"]
    assert res.get("reason") == rec["expected"]["reason"]
    assert res["requires_clinician_review"] is True


def test_pack_does_not_hide_disagreements():
    # The pack keeps the strips where the screen does not give the dataset's answer.
    agree = {"N": "REGULAR_NO_AF", "A": "POSSIBLE_AF"}
    differ = [r for r in PACK["records"] if agree.get(r["label"]) != r["expected"]["category"]]
    assert differ, "a pack where every strip agrees would overstate the screen"


def test_catalogue_and_bad_requests():
    c = TestClient(main.app)
    body = c.get("/api/replay").json()
    assert len(body["records"]) == 8 and "ODC-By" in body["licence"]
    assert c.post("/api/replay/start", params={"record": "A99999"}).status_code == 404
    assert c.post("/api/replay/start", params={"record": "A01376", "speed": 10}).status_code == 400
    assert c.post("/api/replay/start", params={"record": "A01376", "speed": 0.5}).status_code == 400


def test_replay_streams_one_strip_through_the_live_pipeline():
    rec = next(r for r in PACK["records"] if r["expected"]["category"] == "POSSIBLE_AF")
    with TestClient(main.app) as c:
        with c.websocket_connect("/ws") as ws:
            ws.receive_json()  # snapshot
            started = c.post("/api/replay/start", params={"record": rec["name"], "speed": 4})
            assert started.status_code == 200 and started.json()["label"] == "A"
            assert ws.receive_json()["type"] == "replay"
            prediction = None
            deadline = time.time() + 30
            while time.time() < deadline:
                msg = ws.receive_json()
                if msg["type"] == "prediction":
                    prediction = msg
                if msg["type"] == "replay" and msg["status"] == "finished":
                    break
        health = c.get("/health").json()
    assert prediction is not None, "the live pipeline never analysed the replayed strip"
    assert prediction["replay_record"] == rec["name"]
    assert prediction["category"] == rec["expected"]["category"]
    assert prediction["fhir_report"]["status"] == "preliminary"
    assert health["active_source"] == "REPLAY"
    assert health["replay"]["status"] == "finished" and health["replay"]["result"] == "POSSIBLE_AF"


def test_switching_source_stops_a_replay(monkeypatch):
    from device_config import Bench
    monkeypatch.setattr(main.ingestor, "bench", Bench("COM42", 230400, 500, "", None))
    with TestClient(main.app) as c:
        replay_response = c.post("/api/replay/start", params={"record": "A08144", "speed": 1})
        assert replay_response.status_code == 200
        switched = c.post("/api/source", params={"source": "SERIAL"})
        assert switched.status_code == 200
        health = c.get("/health").json()
        assert health["replay"]["status"] == "stopped"
        assert switched.json()["new_source"] == "SERIAL"
        assert switched.json()["stream_revision"] == health["stream_revision"]
        assert health["stream_revision"] > replay_response.json()["stream_revision"]


def test_rhythm_version_matches_pack():
    # A new algorithm version must rebuild the pack (scripts/build_replay_pack.py) on purpose.
    assert PACK["algorithm_at_build"] == rhythm.ALGORITHM_VERSION


@pytest.mark.parametrize("replacement", ["SERIAL", "REPLAY"])
def test_pending_replay_cannot_override_new_source(monkeypatch, replacement):
    import asyncio
    from device_config import Bench

    monkeypatch.setattr(main, "state", main.State())
    monkeypatch.setattr(main, "manager", main.ConnectionManager())
    monkeypatch.setattr(main.ingestor, "bench", Bench("COM42", 230400, 500, "", None))
    monkeypatch.setattr(main.ingestor, "active_source", "SERIAL")
    monkeypatch.setattr(main, "API_KEY", "")

    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        played = []

        async def notify(message):
            if not entered.is_set():
                entered.set()
                await release.wait()

        async def play(samples, speed):
            played.append(speed)

        monkeypatch.setattr(main.manager, "broadcast", notify)
        monkeypatch.setattr(main, "_play_strip", play)
        first = asyncio.create_task(main.replay_start("A08144", 1))
        await asyncio.wait_for(entered.wait(), 2)
        if replacement == "SERIAL":
            await main.set_source("SERIAL")
        else:
            await main.replay_start("A08144", 2)
        winner = main.state.replay_task
        release.set()
        with pytest.raises(main.HTTPException) as exc:
            await first
        assert exc.value.status_code == 409
        assert main.state.replay_task is winner
        assert main.state.replay["status"] == ("stopped" if replacement == "SERIAL" else "playing")
        if winner is not None:
            await winner
        assert played == ([] if replacement == "SERIAL" else [2])

    asyncio.run(scenario())
