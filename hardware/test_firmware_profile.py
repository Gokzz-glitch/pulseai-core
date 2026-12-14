"""Offline regression tests. All profile values and fixtures are synthetic."""
import contextlib
import copy
import io
import json
from pathlib import Path
import ssl
import stat
import os
import tempfile
import unittest
from unittest.mock import patch

import firmware_profile as fw


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.profile = fw.load(fw.HARDWARE / "firmware_profile.example.json")
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.local = Path(self.temp.name) / "local"
        self.local.mkdir()

    def mqtt_profile(self):
        profile = copy.deepcopy(self.profile)
        profile["mqtt"] = {
            "enabled": True, "host": "192.168.50.10", "port": 8883,
            "tls": True, "topic": "bench/synthetic-01/samples",
            "username": "fixture-user", "password": "fixture-password",
            "wifi_ssid": "isolated-fixture", "wifi_password": "fixture-wifi",
            "ca_file": "ca.pem",
        }
        (self.local / "ca.pem").write_text("synthetic-ca-fixture")
        return profile

    def test_example_is_synthetic_usb_only(self):
        ca, path = fw.validate(self.profile, self.local)
        header, env = fw.render(self.profile, ca, path)
        self.assertIn("#define BENCH_SOURCE_SYNTHETIC 1", header)
        self.assertIn("#define BENCH_MQTT_ENABLED 0", header)
        self.assertIn("#define BENCH_BLUETOOTH_ENABLED 0", header)
        self.assertIn('PULSEAI_MQTT_HOST=""', env)
        self.assertIn("PULSEAI_DEVICE_HZ=500", env)
        self.assertIn("PULSEAI_SERIAL_TIMEOUT_MS=1000", env)
        self.assertEqual(len(env.splitlines()), 12)

    def test_validated_timeout_with_legacy_default(self):
        self.profile.pop("serial_timeout_ms")
        for value in [None, 100, 750, 10000]:
            if value is not None:
                self.profile["serial_timeout_ms"] = value
            ca, path = fw.validate(self.profile, self.local)
            _, env = fw.render(self.profile, ca, path)
            self.assertIn(f"PULSEAI_SERIAL_TIMEOUT_MS={value or 1000}\n", env)
        for value in [None, False, "500", 99, 10001]:
            self.profile["serial_timeout_ms"] = value
            with self.assertRaises(fw.ProfileError):
                fw.validate(self.profile, self.local)

    def test_rejects_invalid_profiles(self):
        for field, value in (("sample_hz", 250), ("sample_hz", 500.0),
                             ("sample_hz", True), ("sample_hz", 1000),
                             ("serial_baud", 9600), ("serial_baud", "115200"),
                             ("source", "human"), ("client_id", ""),
                             ("serial_port", "${SECRET}"), ("serial_port", "x\ny"),
                             ("pins", {"output": 32, "lo_plus": 32, "lo_minus": 35}),
                             ("pins", {"output": 25, "lo_plus": 34, "lo_minus": 35}),
                             ("bluetooth", {"enabled": "false", "name": "bench"}),
                             ("mqtt", {"enabled": False, "password": "unused"})):
            with self.subTest(field=field, value=value):
                profile = copy.deepcopy(self.profile)
                profile[field] = value
                with self.assertRaises(fw.ProfileError):
                    fw.validate(profile, self.local)
        for profile in ({}, [], dict(self.profile, extra=True)):
            with self.assertRaises(fw.ProfileError):
                fw.validate(profile, self.local)

    def test_private_tls_settings_match_header_and_environment(self):
        profile = self.mqtt_profile()
        # Mock only certificate parsing for a synthetic positive-path fixture.
        with patch.object(ssl.SSLContext, "load_verify_locations") as loader:
            ca, path = fw.validate(profile, self.local)
        loader.assert_called_once_with(cadata="synthetic-ca-fixture")
        header, env = fw.render(profile, ca, path)
        for value in ("192.168.50.10", "bench/synthetic-01/samples", "fixture-user"):
            self.assertIn(value, header)
            self.assertIn(value, env)
        self.assertIn("PULSEAI_MQTT_TLS=1", env)
        self.assertIn("PULSEAI_MQTT_CA_FILE=" + json.dumps(str((self.local / "ca.pem").resolve())), env)
        self.assertIn('BENCH_CLIENT_ID "synthetic-bench-01"', header)

    def test_rejects_unsafe_mqtt(self):
        for field, value in (("host", "broker.hivemq.com"), ("host", "8.8.8.8"),
                             ("host", "127.0.0.1"), ("host", "::1"),
                             ("host", "mqtt.example"), ("host", "192.168.1.1/path"),
                             ("tls", False), ("tls", 1), ("port", 0),
                             ("port", 65536), ("username", ""), ("password", ""),
                             ("password", "${SECRET}"), ("wifi_ssid", ""),
                             ("wifi_password", ""), ("topic", "bench/#"),
                             ("topic", "bench/+"), ("topic", ""),
                             ("ca_file", "missing.pem")):
            with self.subTest(field=field, value=value):
                profile = self.mqtt_profile()
                profile["mqtt"][field] = value
                with self.assertRaises(fw.ProfileError):
                    fw.validate(profile, self.local)

    def test_invalid_ca_is_rejected_without_mock(self):
        with self.assertRaises(fw.ProfileError):
            fw.validate(self.mqtt_profile(), self.local)

    def test_explicit_bluetooth_and_analog_bench(self):
        self.profile["source"] = "analog_bench"
        self.profile["bluetooth"]["enabled"] = True
        header, _ = fw.render(self.profile, *fw.validate(self.profile, self.local))
        self.assertIn("BENCH_SOURCE_SYNTHETIC 0", header)
        self.assertIn("BENCH_BLUETOOTH_ENABLED 1", header)

    def run_main(self, *args):
        output = io.StringIO()
        with patch.object(fw, "LOCAL", self.local), patch("sys.argv", ["profile", *args]):
            with contextlib.redirect_stdout(output):
                code = fw.main()
        return code, output.getvalue()

    def save_profile(self):
        (self.local / "profile.json").write_text(json.dumps(self.profile))

    def test_port_matches_supported_backend_names(self):
        for name in ("", " COM1", "COM0", "COM2 ", "serial", "/dev/../a", "/dev//a", "/dev/.", "COM*"):
            with self.subTest(port=name), self.assertRaises(fw.ProfileError):
                fw.validate(dict(self.profile, serial_port=name), self.local)
        for name in ("COM23", "/dev/ttyACM4", "/dev/serial/by-id/usb-lab"):
            fw.validate(dict(self.profile, serial_port=name), self.local)

    def test_generation_is_private_and_does_not_print_values(self):
        self.local.rmdir()
        self.assertEqual(self.run_main("--init-private")[0], 0)
        self.assertEqual(self.run_main("--init-private")[0], 1)
        self.assertEqual(fw.load(self.local / "profile.json")["serial_port"], "")
        self.assertEqual(self.run_main()[0], 1)
        self.assertFalse((self.local / "backend.env").exists())
        self.assertFalse((self.local / "firmware_profile.h").exists())
        self.profile["serial_port"] = "COM27"
        with patch.object(fw, "LOCAL", self.local):
            fw.write_local("profile.json", json.dumps(self.profile))
        code, output = self.run_main()
        self.assertEqual(code, 0)
        self.assertNotIn(self.profile["client_id"], output)
        for name in ("profile.json", "firmware_profile.h", "backend.env"):
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE((self.local / name).stat().st_mode), 0o600)
        if os.name == "nt":
            fw.check_local_access(self.local, *(self.local / name for name in
                                  ("profile.json", "firmware_profile.h", "backend.env")))
        else:
            self.assertEqual(stat.S_IMODE(self.local.stat().st_mode), 0o700)
        self.assertEqual(self.run_main()[0], 0)

    def test_reject_hardlinked_profile(self):
        self.save_profile()
        os.link(self.local / "profile.json", Path(self.temp.name) / "alias.json")
        self.assertEqual(self.run_main()[0], 1)
        self.assertFalse((self.local / "backend.env").exists())

    @unittest.skipUnless(os.name == "nt", "Windows ACL check")
    def test_shared_directory_is_rejected(self):
        import subprocess
        tool = Path(os.environ["SystemRoot"]) / "System32/icacls.exe"
        # Non-sensitive, empty temporary fixture only.
        subprocess.run([str(tool), str(self.local), "/grant", "*S-1-5-32-545:(R)"],
                       check=True, capture_output=True)
        with self.assertRaises(fw.ProfileError):
            fw.check_local_access(self.local)

    def test_validate_does_not_generate(self):
        code, _ = self.run_main("--validate", str(fw.HARDWARE / "firmware_profile.example.json"))
        self.assertEqual(code, 0)
        self.assertEqual(list(self.local.iterdir()), [])

    def test_bad_json_and_duplicate_keys_do_not_echo_input(self):
        for content in ('{"password":"fixture-secret",', '{"source":1,"source":2}'):
            (self.local / "profile.json").write_text(content)
            code, output = self.run_main()
            self.assertEqual(code, 1)
            self.assertNotIn("fixture-secret", output)
            self.assertFalse((self.local / "firmware_profile.h").exists())

    def test_symlink_output_cannot_overwrite_another_file(self):
        self.save_profile()
        victim = Path(self.temp.name) / "victim"
        victim.write_text("untouched")
        (self.local / "backend.env").symlink_to(victim)
        self.assertEqual(self.run_main()[0], 1)
        self.assertEqual(victim.read_text(), "untouched")
        self.assertFalse((self.local / "firmware_profile.h").exists())

    def test_symlink_directory_and_profile_are_rejected(self):
        target = Path(self.temp.name) / "elsewhere"
        target.mkdir()
        self.local.rmdir()
        self.local.symlink_to(target, target_is_directory=True)
        self.assertEqual(self.run_main()[0], 1)
        self.local.unlink()
        self.local.mkdir()
        source = target / "profile.json"
        source.write_text(json.dumps(self.profile))
        (self.local / "profile.json").symlink_to(source)
        self.assertEqual(self.run_main()[0], 1)


if __name__ == "__main__":
    unittest.main()
