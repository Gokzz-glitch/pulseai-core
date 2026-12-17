import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from audit_log import AuditLogger


class AuditContinuity(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.log = self.root / "audit"
        self.pin = self.root / "pin"
        self.next = self.root / "next"
        self.writer = AuditLogger(str(self.log))
        for i in range(3):
            self.writer.append("synthetic", {"secret_test_value": i})
        self.run_cli("--initialize", "--out", self.pin)
        self.old = self.pin.read_bytes()

    def run_cli(self, *args, ok=True):
        result = subprocess.run([sys.executable, "-I", "-B", str(ROOT / "scripts/audit_checkpoint.py"),
                                 str(self.log), *args], capture_output=True)
        self.assertEqual(result.returncode, 0 if ok else 1, result.stderr)
        self.assertNotIn(b"secret_test_value", result.stdout + result.stderr)

    def reject(self):
        self.run_cli("--previous", self.pin, "--out", self.next, ok=False)
        self.assertFalse(self.next.exists())

    def test_append_and_rotate(self):
        self.assertEqual(set(json.loads(self.old)), {"format", "sha256", "records"})
        self.run_cli("--previous", self.pin)
        self.writer.append("synthetic", {"new": True})
        self.run_cli("--previous", self.pin, "--out", self.next)
        self.run_cli("--previous", self.next)
        self.assertEqual(json.loads(self.next.read_bytes())["records"], 4)
        self.assertEqual(self.old, self.pin.read_bytes())

    def test_valid_shorter_history_after_restart(self):
        self.log.write_bytes(b"".join(self.log.read_bytes().splitlines(True)[:2]))
        self.assertTrue(AuditLogger(str(self.log)).verify()["ok"])
        self.reject()

    def test_valid_replacement_with_same_count(self):
        other = self.root / "replacement"
        writer = AuditLogger(str(other))
        for i in range(3):
            writer.append("different", {"value": i})
        self.log.write_bytes(other.read_bytes())
        self.reject()

    def test_invalid_suffix(self):
        for suffix in (b"{", b"{}\n", b"\xff\n"):
            raw = self.log.read_bytes()
            self.log.write_bytes(raw + suffix)
            self.reject()
            self.log.write_bytes(raw)

    def test_no_overwrite(self):
        self.run_cli("--initialize", "--out", self.pin, ok=False)
        self.assertEqual(self.old, self.pin.read_bytes())

    def test_invalid_receipts(self):
        for invalid in (b"null", b"{}", b'{"records":1,"records":2}', b"\xff"):
            self.pin.write_bytes(invalid)
            self.reject()

    def test_missing_or_empty(self):
        self.log.write_bytes(b"")
        self.reject()
        self.log.unlink()
        self.reject()
        self.assertFalse(self.log.exists())

    def test_startup_with_valid_extension(self):
        self.writer.append("synthetic", {"new": True})
        log = AuditLogger(str(self.log), checkpoint=str(self.pin))
        log.append("synthetic", {})
        self.assertEqual(log.verify(), {"ok": True, "records": 5})

    def test_startup_rejects_clean_truncation(self):
        self.log.write_bytes(b"".join(self.log.read_bytes().splitlines(True)[:2]))
        before = self.log.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "audit"):
            AuditLogger(str(self.log), checkpoint=str(self.pin))
        self.assertEqual(self.log.read_bytes(), before)

    def test_startup_rejects_untrusted_receipt(self):
        for invalid in (b"", b"null", b"{}",
                        b'{"records":1,"records":2}', b"x" * 1025,
                        self.old.replace(b'"records": 3', b'"records": true'),
                        self.old.replace(b'"records": 3', b'"records": 4')):
            self.pin.write_bytes(invalid)
            with self.assertRaisesRegex(RuntimeError, "audit"):
                AuditLogger(str(self.log), checkpoint=str(self.pin))

    def test_startup_rejects_substituted_chain(self):
        other = self.root / "other"
        writer = AuditLogger(str(other))
        for i in range(4):
            writer.append("alternate", {"sample": i})
        with self.assertRaisesRegex(RuntimeError, "audit"):
            AuditLogger(str(other), checkpoint=str(self.pin))

    def test_configured_missing_paths_cannot_bootstrap(self):
        from unittest.mock import patch
        import os
        with patch.dict(os.environ, {"PULSEAI_AUDIT_LOG_PATH": str(self.next),
                                     "PULSEAI_AUDIT_CHECKPOINT": str(self.pin)}):
            with self.assertRaisesRegex(RuntimeError, "audit"):
                AuditLogger.from_environment()
            self.assertFalse(self.next.exists())
            os.environ["PULSEAI_AUDIT_LOG_PATH"] = str(self.log)
            self.assertTrue(AuditLogger.from_environment().verify()["ok"])
            for invalid in ("", "relative.json", str(self.next)):
                os.environ["PULSEAI_AUDIT_CHECKPOINT"] = invalid
                with self.assertRaisesRegex(RuntimeError, "audit"):
                    AuditLogger.from_environment()
