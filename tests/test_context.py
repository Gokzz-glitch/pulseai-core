import json
import os
import sys
import unittest
from types import SimpleNamespace
from pathlib import Path
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"backend"))
sys.path.insert(0, str(ROOT/"scripts"))
from context_screen import context_features, predict_scores, review_actions
from stream_guard import StreamGuard


class ContextTests(unittest.TestCase):
    def test_bad_inputs(self):
        for x in [np.ones(20), np.full(720, np.nan), np.zeros((2, 720))]:
            with self.assertRaises(ValueError):
                context_features(x)
        with self.assertRaises(ValueError):
            predict_scores({}, np.zeros((1, 30)))
        with self.assertRaises(ValueError):
            review_actions([True], [False], [0])

    def test_review_precedence(self):
        actions = review_actions([True, False, True, False, True],
                                 [True, True, False, False, True],
                                 [False, False, False, False, True])
        self.assertEqual(actions.tolist(), ["both_flag", "review", "review",
                                            "neither_flags", "reacquire"])

    def test_out_of_order_and_reset(self):
        state = SimpleNamespace(ecg_buffer=[1], prediction_history=[2],
                                latest_prediction=3, latest_diagnostic=4, _eval_counter=5)
        guard = StreamGuard()
        early, late = guard.begin(), guard.begin()
        self.assertTrue(guard.accept(late))
        self.assertFalse(guard.accept(early))
        pending = guard.begin()
        guard.reset(state)
        self.assertFalse(guard.accept(pending))
        self.assertTrue(guard.accept(guard.begin()))
        self.assertFalse(any(vars(state).values()))

    @unittest.skipUnless(os.getenv("PULSEAI_RECORDS"), "Requires recorded ECG")
    def test_replication_record(self):
        from context_benchmark import validate, rows, report
        root = Path(os.environ["PULSEAI_RECORDS"])
        validate(root)
        f, y, _, _ = rows(root/"data/116", True)
        model = json.loads((ROOT/"research/context_model.json").read_text())
        metrics = report(y, predict_scores(model, f), model["threshold"])
        self.assertEqual((metrics["tp"], metrics["fn"], metrics["fp"]), (105, 2, 4))


class TransportTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from unittest.mock import patch, MagicMock
        modules = {k: MagicMock() for k in ("serial", "serial.tools", "serial.tools.list_ports",
                                           "paho", "paho.mqtt")}
        with patch.dict(sys.modules, modules):
            import ingestion
        self.module = ingestion
        self.values, self.status = [], []
        self.ingestor = ingestion.DataIngestor(self.values.append, self.status.append)
        self.ingestor.is_running = True

    async def test_wireless_block(self):
        from unittest.mock import patch, AsyncMock, MagicMock
        from binascii import crc_hqx
        import asyncio
        body = "ECG,0," + "0800"*20 + ",-"
        buf = f"{body},{crc_hqx(body.encode(), 65535):04x}\n".encode()
        self.ingestor.active_source = "WIRELESS"
        reader, writer = asyncio.StreamReader(), MagicMock()
        reader.feed_data(buf)
        reader.feed_eof()
        writer.wait_closed = AsyncMock()
        writer.close.side_effect = lambda: setattr(self.ingestor, "is_running", False)
        with patch("asyncio.open_connection", return_value=(reader, writer)):
            await asyncio.wait_for(self.ingestor._run_socket(), timeout=1)
        self.assertEqual(self.values, [0.]*20)
        self.assertEqual(self.status, [False, True, False])

    async def test_mqtt_thread(self):
        import asyncio
        self.ingestor.active_source = "MQTT"
        await self.ingestor._run_mqtt()
        callback = self.module.mqtt.Client.return_value.on_message
        for payload in (b"bad", b"nan", b"1.5", b"LEADS_OFF"):
            await asyncio.to_thread(callback, None, None, SimpleNamespace(payload=payload))
        await asyncio.sleep(0)
        self.assertEqual(self.values, [1.5])
        self.assertEqual(self.status, [True, False])
