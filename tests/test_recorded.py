import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
import httpx
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"backend"))
sys.path.insert(0, str(ROOT/"scripts"))
from routing import route
from ml_model import ArrhythmiaEngine
from ventricular_screen import scores, explain
from fhir_generator import generate_fhir_diagnostic_report
from test_report_schema import validator


class Routing(unittest.IsolatedAsyncioTestCase):
    async def test_abstain_before_cloud(self):
        with patch("routing.httpx.AsyncClient") as client:
            local = Mock()
            for sqi in (0, float("nan")):
                result = await route([1.]*1000, "test", sqi, .45, "https://offline", local)
                self.assertEqual(result["inference_tier"], "abstain")
            client.assert_not_called()
            local.assert_not_called()

    def test_generic_binary_label(self):
        engine = ArrhythmiaEngine()
        engine.model = Mock()
        engine.model.predict.return_value = [[.99]]
        r = engine._infer_with_keras(np.arange(1000))
        self.assertEqual(r["classification"], "Other Arrhythmia")
        self.assertEqual(r["probabilities"]["afib"], 0)

    @unittest.skipUnless(os.getenv("PULSEAI_RECORDS"), "Stage pinned recordings first")
    async def test_recorded_drop_recovery(self):
        from recorded_benchmark import prepare, verify
        root = Path(os.environ["PULSEAI_RECORDS"])
        verify(root)
        x, y, _ = prepare(root/"data/221")
        model, gate = [json.loads((ROOT/"research"/f).read_text())
                       for f in ("screen.json", "quality.json")]
        self.assertEqual(y[3], 1)
        self.assertLess(scores(gate, x[3:4])[0], gate["threshold"])
        a = explain(model, x[3])
        self.assertEqual((a["start_ms"], a["end_ms"]), (600, 800))
        validator.validate(generate_fhir_diagnostic_report("test", "Review", a["score"],
                                                           a, "model_output"))
        engine = ArrhythmiaEngine()
        engine.model = None
        reply = Mock()
        reply.json.return_value = dict(classification="Review", confidence=.5,
                                        is_arrhythmia=True, fhir_report="untrusted")
        with patch("routing.httpx.AsyncClient") as client:
            from unittest.mock import AsyncMock
            post = AsyncMock(side_effect=[reply, httpx.ConnectError("offline"),
                                          httpx.ReadTimeout("offline"), reply])
            client.return_value.__aenter__.return_value.post = post
            tiers = []
            for i in range(4):
                def local(window):
                    if i == 2:
                        return engine.predict(window)
                    return dict(confidence_source="model_output", inference_tier="local_logistic",
                                confidence=explain(model, window)["score"])
                result = await route(x[i].tolist(), "test", .7, .45, "https://offline", local)
                self.assertNotIn("fhir_report", result)
                tiers.append(result["inference_tier"])
            self.assertEqual(tiers, ["cloud_unverified", "local_logistic", "heuristic", "cloud_unverified"])


class SerialBlocks(unittest.TestCase):
    def test_repair_expiry_and_omission(self):
        from quiet_serial import Receiver
        rx = Receiver()
        def packet(seq):
            from binascii import crc_hqx
            body = f"ECG,{seq},"+"0801"*20+","+"0800"*20
            return f"{body},{crc_hqx(body.encode(), 0xffff):04x}"
        self.assertTrue(rx.accept(packet(1), 0)[0])
        reset, samples = rx.accept(packet(3), 80)
        self.assertFalse(reset)
        self.assertEqual(samples[:20], [0.]*20)
        self.assertEqual(len(samples), 40)
        self.assertEqual(rx.accept(packet(3), 81), (False, []))
        reset, samples = rx.accept(packet(5), 200)
        self.assertTrue(reset)
        self.assertEqual(len(samples), 20)
        self.assertEqual(rx.accept("OMIT,6,clock", 240), (True, []))
        self.assertTrue(rx.accept(packet(7), 280)[0])
        self.assertEqual(rx.accept(packet(6), 300), (False, []))
        self.assertEqual(rx.accept(packet(8).replace("0801", "0802", 1), 320), (True, []))
        self.assertTrue(rx.accept(packet(2**32-1), 360)[0])
        self.assertFalse(rx.accept(packet(0), 400)[0])
        self.assertEqual(rx.accept(packet(1)[:-5], 440), (True, []))
