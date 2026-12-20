import asyncio
import importlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock, AsyncMock
import httpx
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"backend"))
from monitoring import Episodes, CloudRetry, LatestWorker
from routing import route
from rolling_screen import RollingScreen
from signal_processing import detector_agreement, normalize_request


class StreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_backpressure(self):
        worker = LatestWorker()
        gate = asyncio.Event()
        calls = []

        async def slow(n):
            calls.append(n)
            await gate.wait()

        worker.submit(slow, 0)
        await asyncio.sleep(0)
        for i in range(1, 1001):
            worker.submit(slow, i)
        gate.set()
        await worker.task
        self.assertEqual(calls, [0, 1000])
        self.assertEqual(worker.coalesced, 999)
        await worker.stop()

    async def test_cloud_timeout_cooldown_and_recovery(self):
        now = [0]
        retry = CloudRetry(lambda: now[0])
        local = Mock(side_effect=lambda _: {"confidence_source": "rule"})
        response = Mock()
        response.json.return_value = dict(classification="Review", confidence=.7, is_arrhythmia=True)
        with patch("routing.httpx.AsyncClient") as client:
            post = AsyncMock(side_effect=[httpx.ReadTimeout("down"), response])
            client.return_value.__aenter__.return_value.post = post
            for tick in [0, .5, 1, 2]:
                now[0] = tick
                result = await route([.2]*1000, "p", .9, .45, "https://offline", local, retry)
                self.assertEqual(result["inference_tier"], "heuristic" if tick < 2 else "cloud_unverified")
            self.assertEqual((post.await_count, retry.skipped, retry.failures), (2, 2, 0))

    def test_episode_boundaries(self):
        episodes = Episodes()
        for epoch, seq, label, expected in [(1,1,"A",1),(1,2,"A",2),(1,3,"B",1),
                                             (1,5,"B",1),(2,6,"B",1)]:
            result = {"is_arrhythmia": True, "classification": label}
            episodes.annotate(result, epoch, seq, seq)
            self.assertEqual(result["episode"]["window_count"], expected)
            self.assertTrue(result["is_arrhythmia"])

    def test_rates_and_detectors(self):
        for rate in (125, 250, 257, 300, 360, 500, 1000):
            x = np.zeros(2*rate)
            x[rate//2::rate] = 1
            samples = normalize_request(x.tolist(), rate)
            self.assertEqual(len(samples), 1000)
            self.assertEqual(detector_agreement(samples)["matched"], 2)
        for bad in ([0.]*999, [0.]*5001, [True]*1000, [float("nan")]*1000):
            with self.assertRaises(ValueError):
                normalize_request(bad)
        self.assertIsNone(detector_agreement([1.]*1000))

    def test_bounded_context_and_reset(self):
        screen = RollingScreen()
        x = np.sin(np.arange(1000)*.04)
        for _ in range(6):
            f = screen.push(x)
        self.assertEqual(len(screen.blocks), 4)
        self.assertEqual(len(f), 31)
        with self.assertRaises(ValueError):
            screen.push(np.zeros(1000))
        self.assertFalse(screen.blocks)


class BackendTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with patch.dict(os.environ, {"PULSEAI_DEFAULT_SOURCE":"HTTP", "PULSEAI_API_KEY":"",
                "PULSEAI_AUDIT_LOG_PATH":str(Path(tmp.name)/"test.log"),
                "COLAB_INFERENCE_URL":"", "FIREBASE_KEY_PATH":""}):
            self.api = importlib.import_module("main")
            self.api.state = self.api.State()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.api.app),
                                       base_url="http://inprocess")
        self.addAsyncCleanup(self.client.aclose)

    async def test_api_bounds(self):
        for payload in [{"ecg_window":[0]*999}, {"ecg_window":[0]*1000,"sample_rate_hz":0},
                        {"ecg_window":[0]*1000,"patient_id":"../x"}]:
            self.assertEqual((await self.client.post("/api/predict",json=payload)).status_code,422)
        response = await self.client.post("/api/predict",json={"ecg_window":[0]*720,"sample_rate_hz":360})
        self.assertEqual(response.json()["inference_tier"], "abstain")
        self.assertIn("stream", (await self.client.get("/health")).json())

    async def test_startup_local_only(self):
        with patch.object(self.api.ingestor, "_run_mqtt") as mqtt:
            await self.api.startup_event()
            try:
                for value in np.sin(np.arange(1000)*.04):
                    self.api.on_raw_sample(float(value))
                await self.api.worker.task
                self.assertIn("episode" if self.api.state.latest_prediction.get("is_arrhythmia")
                              else "beat_agreement", self.api.state.latest_prediction)
                mqtt.assert_not_called()
            finally:
                await self.api.shutdown_event()

    @unittest.skipUnless(os.getenv("PULSEAI_RECORDS"), "Requires staged ECG")
    async def test_real_360hz_request(self):
        sys.path.insert(0,str(ROOT/"scripts"))
        from recorded_benchmark import read_signal
        raw = read_signal(Path(os.environ["PULSEAI_RECORDS"])/"data/116")
        response = await self.client.post("/api/predict", json={
            "ecg_window":raw[:720].tolist(), "sample_rate_hz":360, "filter_config":{"mains_hz":60}})
        self.assertEqual(response.status_code,200)
        result = response.json()
        self.assertEqual(result["input_rate_hz"],360)
        self.assertEqual(result["sample_rate_hz"],500)
        self.assertIsNotNone(result["beat_agreement"])

    async def test_busy_api_fails_fast(self):
        with patch.object(self.api, "api_slots", asyncio.Semaphore(0)):
            result = await self.client.post("/api/predict", json={"ecg_window":[0.]*1000})
            self.assertEqual(result.status_code, 429)
            self.assertEqual(result.headers["retry-after"], "1")

    async def test_flat_tail_does_not_reuse_old_beats(self):
        x = np.sin(np.arange(1500)*.04).tolist()+[0.]*1000
        result = await self.client.post("/api/predict", json={"ecg_window": x})
        self.assertEqual(result.json()["inference_tier"], "abstain")

    async def test_unavailable_source_does_not_switch(self):
        with patch("ingestion.mqtt", None):
            response = await self.client.post("/api/source?source=MQTT")
            self.assertEqual(response.status_code, 422)
            self.assertEqual(self.api.ingestor.active_source, "HTTP")
