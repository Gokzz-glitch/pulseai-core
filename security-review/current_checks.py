"""Offline source-bound checks for the private USB timing candidate. Run as a script."""
import asyncio
import ast
import hashlib
import json
import os
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

HERE = Path(__file__).resolve().parent


def pinned(name, expected):
    path = HERE / name
    if path.is_symlink():
        raise ValueError("Unexpected link")
    text = path.read_text(encoding="utf-8")
    if hashlib.sha256(text.encode()).hexdigest() != expected:
        raise ValueError("Unreviewed input")
    return text


def load_review():
    previous = pinned("pulse_checks.py", "9a9cd50abe45972d4175c792c2de3b0675b4fc1cdd842e93f2382ffb341aed52")
    manifest = pinned("current_sources.json", "cce862c308dc34d9f02ad4416ce3c2668cdf5d5db8a95224bb3384c3f38651d7")
    review = ModuleType("historical_checks")
    review.__file__ = str(HERE / "pulse_checks.py")
    exec(compile(previous, review.__file__, "exec"), review.__dict__)
    sources = json.loads(manifest)
    if set(sources) != set(review.SOURCES) | {
        "backend/response_headers.py", "tests/test_response_headers.py",
        "backend/ingestion.py", "tests/test_shared_view.py", "hardware/test_usb.py",
        "frontend_runtime/tests/viewer.cjs", "frontend_runtime/index.html",
        "frontend_runtime/src/index.css", "frontend_runtime/nginx.conf",
        "frontend_runtime/src/frame.ts", "frontend_runtime/tests/frame.test.mjs",
        "frontend/src/uploadForm.ts", "frontend/tests/uploadForm.test.mjs"
    }:
        raise ValueError("Source set changed")
    review.SOURCES = sources
    review.load_sources()
    return review


try:
    legacy = load_review()
except (OSError, ValueError, UnicodeError):
    raise SystemExit("Source verification failed. Review required. No values displayed.")


class CurrentChecks(legacy.ReleaseChecks):
    def test_snapshot_helper_has_no_api_key(self):
        self.assertNotIn("api_key", legacy.TEXT["frontend_runtime/src/frame.ts"].lower())

    def test_mqtt_production_transport(self):
        path = "backend/ingestion.py"
        tree = ast.parse(legacy.TEXT[path])
        brokers = ast.literal_eval(next(n.value for n in tree.body if isinstance(n, ast.Assign)
                                       and any(isinstance(t, ast.Name) and t.id == "PUBLIC_MQTT_BROKERS"
                                               for t in n.targets)))
        self.assertTrue(brokers)
        validate = legacy.function(path, "mqtt_transport_problems", PUBLIC_MQTT_BROKERS=brokers)
        base = dict(mqtt_broker="internal.invalid", mqtt_tls=True, production=True,
                    mqtt_topic="synthetic", mqtt_username="fixture", mqtt_password="fixture")
        self.assertEqual(validate(SimpleNamespace(**base)), [])
        for change in (dict(mqtt_tls=False), dict(mqtt_username=""), dict(mqtt_password=""),
                       *(dict(mqtt_broker=host.upper()) for host in brokers)):
            self.assertTrue(validate(SimpleNamespace(**{**base, **change})))

    def test_rendered_compose_defaults(self):
        # Compose config only. No daemon, host profile or real keys are required.
        env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "WINDIR", "TMP", "TEMP", "HOME",
                                        "USERPROFILE", "PROGRAMFILES") if k in os.environ}
        env.update(PULSEAI_API_KEY="a"*32, PULSEAI_ID_KEY="b"*32,
                   PULSEAI_GATEWAY_ORIGIN="https://review.invalid",
                   PULSEAI_API_PORT="18120", PULSEAI_UI_PORT="18121")
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name in ("docker-compose.prod.yml", "compose.research.yaml"):
                (folder/name).write_text(legacy.TEXT[name], encoding="utf-8")
            (folder/".env").write_text("PULSEAI_ALLOW_UPLOAD=1\nPULSEAI_ALLOW_PHI_LOGS=1\n"
                                       "FIREBASE_DB_URL=https://disabled.invalid\n", encoding="utf-8")
            for overlay in ([], ["-f", "compose.research.yaml"]):
                result = subprocess.run(["docker", "compose", "-p", "offline-check",
                                         "-f", "docker-compose.prod.yml", *overlay, "config", "--format", "json"],
                                        cwd=folder, env=env, timeout=30, capture_output=True)
                self.assertEqual(result.returncode, 0, "Cannot render configuration with Docker Compose")
                services = json.loads(result.stdout)["services"]
                self.assertEqual(set(services), {"backend", "frontend"})
                for name, port in (("backend", "18120"), ("frontend", "18121")):
                    ports = services[name]["ports"]
                    self.assertEqual(len(ports), 1)
                    self.assertEqual((ports[0]["host_ip"], str(ports[0]["published"])), ("127.0.0.1", port))
                    self.assertFalse(services[name].get("privileged", False))
                    self.assertNotEqual(services[name].get("network_mode"), "host")
                backend = services["backend"]["environment"]
                for name, wanted in dict(PULSEAI_DEPLOYMENT_ENV="production", PULSEAI_ALLOW_UPLOAD="0",
                                         PULSEAI_ALLOW_PHI_LOGS="0", PULSEAI_REALTIME_ONLY="1",
                                         FIREBASE_DB_URL="", FIREBASE_KEY_PATH="",
                                         CORS_ALLOW_ORIGINS=env["PULSEAI_GATEWAY_ORIGIN"]).items():
                    self.assertEqual(backend[name], wanted)
                for k in ("PULSEAI_ID_KEY", "PULSEAI_API_KEY"):
                    self.assertEqual(backend[k], env[k])
                    self.assertNotIn(env[k], json.dumps(services["frontend"]))

    def backend(self, name, **extra):
        if name == "upload_recording":
            extra.setdefault("DEPLOYMENT_ENV", "development")
            extra["_uploads_allowed"] = legacy.function("backend/main.py", "_uploads_allowed")
        if name == "register_patient":
            extra.setdefault("ingestor", SimpleNamespace(active_source="HTTP"))
            extra.setdefault("reset_window", Mock())
        return super().backend(name, **extra)

    def test_production_upload_opt_in_still_needs_gateway_policy(self):
        # Replace the historical opt-in characterization with a pre-body denial.
        for environment in ("production", "unknown"):
            upload = self.backend("upload_recording", DEPLOYMENT_ENV=environment,
                                  UPLOAD_ENABLED=True, _enforce_api_key=self.backend("_enforce_api_key"))
            with self.subTest(environment=environment), self.assertRaises(legacy.Denied) as caught:
                legacy.loop.run_until_complete(upload(object(), object(), "fixture-server-key"))
            self.assertEqual(caught.exception.status_code, 403)

    def test_research_upload_requires_authentication_and_opt_in(self):
        allowed = self.backend("_uploads_allowed")
        for environment in ("production", "unknown", "development"):
            for enabled in (True, False):
                for key in ("", "fixture-server-key"):
                    expected = environment == "development" and enabled and bool(key)
                    self.assertIs(allowed(environment, enabled, key), expected)

    def test_production_startup_rejects_unsafe_settings(self):
        def startup(key="a"*32, identity="b"*32, **changes):
            env = {"PULSEAI_ID_KEY": identity}
            settings = dict(DEPLOYMENT_ENV="production", ALLOW_PHI_LOGS=False,
                            allow_origins=["https://research.invalid"],
                            os=SimpleNamespace(getenv=env.get),
                            _https_origin=self.backend("_https_origin"),
                            ingestor=SimpleNamespace(assert_secure_transport=Mock()))
            settings.update(changes)
            check = self.backend("_startup_safety_checks", **settings)
            check.__globals__["API_KEY"] = key
            check()
            settings["ingestor"].assert_secure_transport.assert_called_once_with()

        startup()
        for change in (dict(ALLOW_PHI_LOGS=True), dict(key=""), dict(key="a"*31),
                       dict(identity=""), dict(identity="a"*32), dict(identity="b"*31),
                       dict(DEPLOYMENT_ENV="unknown"), dict(allow_origins=[])):
            with self.subTest(setting=next(iter(change))), self.assertRaises(RuntimeError):
                startup(**change)
        for origin in ("*", "http://research.invalid", "https://user@research.invalid",
                       "https://research.invalid/path", "https://research.invalid:0"):
            with self.subTest(origin=origin), self.assertRaises(RuntimeError):
                startup(allow_origins=[origin])

    def test_registration_clears_window_and_rotates_reference(self):
        state = SimpleNamespace(stream_revision=3, ecg_buffer=[0.0], latest_prediction={},
                                latest_diagnostic={}, replay={}, _eval_counter=10)
        manager = Mock()
        reset = self.backend("reset_window", manager=manager, state=state, json=json)
        register = self.backend("register_patient", ALLOW_PHI_LOGS=False, logger=Mock(),
                                state=state, reset_window=reset,
                                _enforce_api_key=self.backend("_enforce_api_key"))
        patient = SimpleNamespace(patient_id="fixture-reference", age=40, name="Synthetic")
        refs = set()
        for revision in (4, 5):
            legacy.loop.run_until_complete(register(patient, "fixture-server-key"))
            self.assertEqual(state.stream_revision, revision)
            self.assertEqual(state.ecg_buffer, [])
            self.assertEqual(state._eval_counter, 0)
            self.assertIsNone(state.replay)
            self.assertIsNone(state.latest_diagnostic)
            self.assertIsNone(state.latest_prediction)
            self.assertRegex(state.shared_reference, r"^session-[0-9a-f]{32}$")
            refs.add(state.shared_reference)
            event = json.loads(manager.broadcast_from_thread.call_args.args[0])
            self.assertEqual(event, {"type": "window_reset", "stream_revision": revision})
        self.assertEqual(len(refs), 2)

    def test_revision_change_between_viewers(self):
        state = SimpleNamespace(stream_revision=1)
        send = self.backend("broadcast", state=state, json=json)
        for advance in (False, True):
            state.stream_revision = 1
            async def first_send(_):
                if advance:
                    state.stream_revision += 1
            first = SimpleNamespace(send_text=AsyncMock(side_effect=first_send))
            second = SimpleNamespace(send_text=AsyncMock())
            manager = SimpleNamespace(active_connections=[first, second])
            legacy.loop.run_until_complete(send(manager, '{"stream_revision":1}'))
            first.send_text.assert_awaited_once()
            self.assertEqual(second.send_text.await_count, 0 if advance else 1)


if __name__ == "__main__":
    legacy.loop = asyncio.new_event_loop()
    try:
        with patch.object(socket.socket, "connect", side_effect=AssertionError("Network forbidden")), \
                patch.object(socket.socket, "bind", side_effect=AssertionError("Listeners forbidden")):
            unittest.main(verbosity=2)
    finally:
        legacy.loop.close()
