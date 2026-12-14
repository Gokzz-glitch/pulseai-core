"""Offline stdlib checks for the reviewed release candidate; see PULSEAI.md.

Read only the explicit source manifest, never local settings, recordings or logs.
Do not import the backend or gateway: their startup can open devices or services.
"""
import ast
import asyncio
import copy
import hashlib
import hmac
import json
from pathlib import Path
import secrets
import socket
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
# SHA-256 over UTF-8 source with universal newlines, not credentials or data.
SOURCES = {
    'backend/main.py': '46aaca9fe7167271071df524489fd4e982ff359d5615a60df39b09737a489d01',
    'backend/audit_log.py': 'dd3aa4163b1d9134f7248032f08355b4dccd42e6e5a7618f32f2fe8739b2ba55',
    'backend/upload_parse.py': 'b535ec245bfc84758f15dab29f9fa2886f6679dcbcc5ee226742b88010dabcad',
    'backend/firebase_service.py': '8bc9596474d646cc0b1fc350a9ee38a2ad8d09d2dd0e5be357bb7ba2db8e671d',
    'hardware/firmware_profile.py': '94b4ea48680f742857a1d6e3317cf0aeb0e0e823ec45a4ad95afc3c11cc9a238',
    'hardware/firmware_profile.example.json': 'fc204f882134a340bcba8f984b6b01bfb6f2313c81754d5f8e0f59bec226d9ce',
    'hardware/AD8232_ESP32_MQTT.ino': '2fa057f9101f65af6918d8966e466003b840386942d60529106e9bf758371180',
    'hardware/check_usb.py': '4bccb89a064b3ec991dbc51c88d58ce65f804af8907d5a43a6c96f1aeb42b6cf',
    'scripts/demo/replay_gateway.py': '1e6b682819fddc32cd5fabad3c826bfd69b49f7c1ff45ac0fb3205cc9b6e640d',
    'compose.research.yaml': 'ecb86fb4e14bf22997021d13fdbb9f0b561ffa94ccacd92cf633ef37be0d62b5',
    'docker-compose.prod.yml': '1b63bc81b07d1cd15014090134cbf378bb9a12c9640a2c35283c32d27fdcf86b',
    '.gitignore': '6485df09683ea7639955b9f691f8e5102147a915cd2828d0dcadf6128b61507f',
    'frontend/src/App.tsx': '15a61e17530dcf07c8c4553b2c5dac539adb435c61f60e610e06d7145c9611c2',
    'frontend/Dockerfile': 'da4750df561bca41c86c2ab62d76bb1c85646130a8a745648ec90952f0c90dd5',
    'frontend/.dockerignore': 'dbfd31903e3eeeb8d02b2ac557539b71af668c5365b2345cb69e014d3005a470',
    'frontend_runtime/src/App.tsx': 'a524320e0bb3e7f00c4599bd1466178273a7eb3640743cd850be3b5401e042b5',
    'frontend_runtime/Dockerfile': '1b7ec012dde835e068ab1637cd128f49f62f8fef5cdbfc89b6329c1f7a1db997',
    'frontend_runtime/.dockerignore': 'fe6f57cd77b71b5fc2419528cef9bb7a902d0a7bc869165ed1829cac3d4ab625',
}
TEXT = {}


def load_sources():
    for name, digest in SOURCES.items():
        path = ROOT
        for part in Path(name).parts:
            path = path / part
            if path.is_symlink():
                raise ValueError("Symlink in reviewed source path")
        content = path.read_text(encoding="utf-8")
        if hashlib.sha256(content.encode()).hexdigest() != digest:
            raise ValueError("Reviewed source changed: " + name)
        TEXT[name] = content


def function(path, name, **namespace):
    """Compile one exact function, with no decorators or application imports."""
    tree = ast.parse(TEXT[path])
    node = copy.deepcopy(next(n for n in ast.walk(tree)
                              if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                              and n.name == name))
    node.decorator_list = []
    module = ast.Module(body=[ast.ImportFrom(module="__future__", names=[
        ast.alias(name="annotations")], level=0), node], type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), path, "exec"), namespace)
    return namespace[name]


class Denied(Exception):
    def __init__(self, status_code=0, detail=None):
        self.status_code = status_code


class ReleaseChecks(unittest.TestCase):
    def test_source_manifest_fails_closed(self):
        for error in (FileNotFoundError, UnicodeError):
            with patch.object(Path, "read_text", side_effect=error), self.assertRaises(error):
                load_sources()
        with patch.object(Path, "read_text", return_value="synthetic changed source"), \
                self.assertRaises(ValueError):
            load_sources()
        with patch.object(Path, "is_symlink", return_value=True), self.assertRaises(ValueError):
            load_sources()

    def backend(self, name, **extra):
        return function("backend/main.py", name, API_KEY="fixture-server-key",
                        HTTPException=Denied, Header=lambda **kw: None,
                        secrets=secrets, **extra)

    def test_private_key_build_isolation(self):
        for directory in ("frontend", "frontend_runtime"):
            self.assertNotIn("API_KEY", TEXT[directory + "/src/App.tsx"])
            self.assertNotIn("api_key", TEXT[directory + "/src/App.tsx"])
            self.assertNotIn("API_KEY", TEXT[directory + "/Dockerfile"])
        # Compose selects frontend; frontend_runtime is excluded pending review.
        ignored = TEXT["frontend/.dockerignore"].splitlines()
        for pattern in (".env", ".env.*", "*.key", "*.pem"):
            self.assertIn(pattern, ignored)
        self.assertIn("context: ./frontend\n", TEXT["docker-compose.prod.yml"])
        self.assertIn("/hardware/local/", TEXT[".gitignore"].splitlines())

    def test_synthetic_usb_defaults_and_rendering(self):
        profile = json.loads(TEXT["hardware/firmware_profile.example.json"])
        self.assertEqual(profile["source"], "synthetic")
        self.assertEqual(profile["mqtt"], {"enabled": False})
        self.assertIs(profile["bluetooth"]["enabled"], False)
        self.assertEqual(profile["sample_hz"], 500)
        render = function("hardware/firmware_profile.py", "render", json=json)
        header, env = render(profile, "", "")
        for setting in ("SOURCE_SYNTHETIC 1", "MQTT_ENABLED 0", "BLUETOOTH_ENABLED 0"):
            self.assertIn("#define BENCH_" + setting, header)
        self.assertIn('PULSEAI_MQTT_HOST=""', env)
        sketch = TEXT["hardware/AD8232_ESP32_MQTT.ino"]
        self.assertIn('#include "local/firmware_profile.h"', sketch)
        self.assertNotIn("setInsecure", sketch)
        self.assertEqual(sketch.count("Serial.println("), 1)

    def test_production_startup_rejects_unsafe_settings(self):
        safe = dict(DEPLOYMENT_ENV="production", ALLOW_PHI_LOGS=False,
                    allow_origins=["https://research.invalid"],
                    ingestor=SimpleNamespace(assert_secure_transport=Mock()))
        self.backend("_startup_safety_checks", **safe)()
        safe["ingestor"].assert_secure_transport.assert_called_once_with()
        for change in ({"ALLOW_PHI_LOGS": True}, {"allow_origins": ["*"]},
                       {"allow_origins": ["http://research.invalid"]}):
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                self.backend("_startup_safety_checks", **dict(safe, **change))()
        check = self.backend("_startup_safety_checks", **safe)
        check.__globals__["API_KEY"] = ""
        with self.assertRaises(RuntimeError):
            check()

    def test_http_authentication(self):
        check = self.backend("_enforce_api_key")
        for key in (None, "", "wrong-fixture"):
            with self.subTest(key=key), self.assertRaises(Denied) as caught:
                check(key)
            self.assertEqual(caught.exception.status_code, 401)
        check("fixture-server-key")

    def test_upload_denied_before_body_read(self):
        # A bare object has no body reader: any access before denial fails this test.
        for enabled, key, supplied, code in (
                (False, "fixture-server-key", "fixture-server-key", 403),
                (True, "", "", 403),
                (True, "fixture-server-key", "wrong-fixture", 401)):
            with self.subTest(enabled=enabled, code=code):
                auth = self.backend("_enforce_api_key")
                auth.__globals__["API_KEY"] = key
                upload = self.backend("upload_recording", UPLOAD_ENABLED=enabled,
                                      _enforce_api_key=auth)
                upload.__globals__["API_KEY"] = key
                with self.assertRaises(Denied) as caught:
                    loop.run_until_complete(upload(object(), object(), supplied))
                self.assertEqual(caught.exception.status_code, code)

    def test_production_upload_opt_in_still_needs_gateway_policy(self):
        # Characterize the gap: production does not override an explicit opt-in.
        auth = self.backend("_enforce_api_key")
        upload = self.backend("upload_recording", UPLOAD_ENABLED=True,
                              DEPLOYMENT_ENV="production", _enforce_api_key=auth)
        response = SimpleNamespace(headers={})
        with self.assertRaises(Denied) as caught:
            loop.run_until_complete(upload(SimpleNamespace(headers={}), response, "fixture-server-key"))
        self.assertEqual(caught.exception.status_code, 400)  # beyond the enable/auth guard
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_research_overlay_and_loopback_ports(self):
        overlay = TEXT["compose.research.yaml"]
        for setting in ('PULSEAI_DEPLOYMENT_ENV: production', 'PULSEAI_ALLOW_UPLOAD: "0"',
                        'PULSEAI_ALLOW_PHI_LOGS: "0"', 'FIREBASE_KEY_PATH: ""',
                        'FIREBASE_DB_URL: ""', '${PULSEAI_API_KEY:?', '${PULSEAI_ID_KEY:?'):
            self.assertIn(setting, overlay)
        compose = TEXT["docker-compose.prod.yml"]
        self.assertIn('"127.0.0.1:${PULSEAI_API_PORT:-8000}:8000"', compose)
        self.assertIn('"127.0.0.1:${PULSEAI_UI_PORT:-8080}:8080"', compose)

    def test_production_websocket_header_boundary(self):
        for headers, query, accepted in (
                ({}, {"api_key": "fixture-server-key"}, False),
                ({"x-api-key": "wrong-fixture"}, {}, False),
                ({"x-api-key": "fixture-server-key"}, {}, True)):
            manager = SimpleNamespace(connect=AsyncMock(), disconnect=Mock())
            ws = SimpleNamespace(headers=headers, query_params=query, close=AsyncMock(),
                                 receive_text=AsyncMock(side_effect=Denied()))
            endpoint = self.backend("websocket_endpoint", DEPLOYMENT_ENV="production",
                                    manager=manager, WebSocketDisconnect=Denied)
            loop.run_until_complete(endpoint(ws))
            self.assertEqual(manager.connect.await_count, int(accepted))
            if not accepted:
                ws.close.assert_awaited_once_with(code=1008)

    def test_redacted_registration_and_keyed_references(self):
        logger, state = Mock(), SimpleNamespace()
        register = self.backend("register_patient", ALLOW_PHI_LOGS=False, logger=logger,
                                state=state, _enforce_api_key=lambda value: None)
        fixture = SimpleNamespace(patient_id="synthetic-reference", name="Synthetic Fixture", age=40)
        loop.run_until_complete(register(fixture, "fixture-server-key"))
        logged = str(logger.mock_calls)
        self.assertNotIn(fixture.name, logged)
        self.assertNotIn(fixture.patient_id, logged)
        reference = function("backend/audit_log.py", "pseudonymous_id",
                             _ID_KEY=b"fixture-id-key", hashlib=hashlib)
        expected = hmac.new(b"fixture-id-key", fixture.patient_id.encode(), hashlib.sha256).hexdigest()[:16]
        self.assertEqual(reference(fixture.patient_id), expected)
        reference.__globals__["_ID_KEY"] = b"other-fixture-key"
        self.assertNotEqual(reference(fixture.patient_id), expected)

    def test_upload_audit_field_allowlist(self):
        tree = ast.parse(TEXT["backend/main.py"])
        upload = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef)
                      and n.name == "upload_recording")
        calls = [n for n in ast.walk(upload) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Attribute) and n.func.attr == "append"]
        self.assertEqual(len(calls), 1)
        self.assertEqual(ast.literal_eval(calls[0].args[0]), "upload_analysed")
        keys = [k.value if k else None for k in calls[0].args[1].keys]
        self.assertEqual(keys, [None, "category", "sha256"])
        summary = next(n.value for n in upload.body if isinstance(n, ast.Assign)
                       and any(isinstance(t, ast.Name) and t.id == "summary" for t in n.targets))
        self.assertEqual([k.value for k in summary.keys], ["format", "fs", "seconds"])
        self.assertIn('hashlib.sha256(data).hexdigest()[:12]', TEXT["backend/main.py"])

    def test_gateway_exact_origins(self):
        origin = function("scripts/demo/replay_gateway.py", "origin", urlsplit=urlsplit)
        self.assertEqual(origin("http://127.0.0.1:8123"), "http://127.0.0.1:8123")
        for value in ("http://example.invalid:8123", "http://localhost:8123/",
                      "http://user@localhost:8123", "http://localhost:8123?key=fixture",
                      "http://localhost", "https://localhost:8123"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                origin(value)

    def test_gateway_denies_unauthenticated_and_write_routes(self):
        web = SimpleNamespace(HTTPUnauthorized=lambda: Denied(401),
                              HTTPForbidden=lambda: Denied(403), HTTPBadRequest=lambda: Denied(400))
        client = Mock()
        client.return_value.__aenter__ = AsyncMock(return_value=Mock())
        client.return_value.__aexit__ = AsyncMock(return_value=False)
        dispatch = function("scripts/demo/replay_gateway.py", "dispatch", web=web,
                            urlsplit=urlsplit, secrets=secrets, front="http://127.0.0.1:8123",
                            ticket="fixture-cookie", ClientSession=client,
                            READS=frozenset(("/api/ecg", "/api/health", "/api/diagnostic", "/api/replay")))
        for path, method, host, cookie, origin, code in (
                ("/api/ecg", "GET", "127.0.0.1:8123", "", None, 401),
                ("/ws", "GET", "other.invalid", "fixture-cookie", None, 401),
                ("/api/ecg", "GET", "127.0.0.1:8123", "fixture-cookie", "https://other.invalid", 403),
                ("/api/upload", "POST", "127.0.0.1:8123", "fixture-cookie", None, 403),
                ("/api/source", "POST", "127.0.0.1:8123", "fixture-cookie", None, 403),
                ("/api/replay/start", "POST", "127.0.0.1:8123", "fixture-cookie", None, 403),
                ("/api/audit/recent", "GET", "127.0.0.1:8123", "fixture-cookie", None, 403)):
            request = SimpleNamespace(path=path, method=method, host=host, query_string="",
                                      headers={} if origin is None else {"Origin": origin},
                                      cookies={"private-replay": cookie})
            with self.subTest(path=path, code=code), self.assertRaises(Denied) as caught:
                loop.run_until_complete(dispatch(request))
            self.assertEqual(caught.exception.status_code, code)
        gateway = TEXT["scripts/demo/replay_gateway.py"]
        for boundary in ("headers=key_headers", "url, headers = ui + r.path, {}",
                         "allow_redirects=False", "trust_env=False", "access_log=None",
                         "web.TCPSite(runner, '127.0.0.1'"):
            self.assertIn(boundary, gateway)


if __name__ == "__main__":
    try:
        load_sources()
    except (OSError, ValueError, UnicodeError):
        raise SystemExit("FAIL: reviewed source missing, changed or unsafe; re-review required (values withheld).")
    # Windows creates a private wakeup socket pair during loop initialization.
    # Construct that pair before forbidding network operations in every test.
    loop = asyncio.new_event_loop()
    try:
        with patch.object(socket.socket, "connect", side_effect=AssertionError("Network forbidden")), \
                patch.object(socket.socket, "bind", side_effect=AssertionError("Listeners forbidden")):
            unittest.main(verbosity=2)
    finally:
        loop.close()
