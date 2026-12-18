"""Run with python3 scripts/demo/test_offline_runner.py. No Docker required."""
from pathlib import Path
import os
import subprocess
import tempfile
import unittest


class OfflineRunner(unittest.TestCase):
    def run_fixture(self, build="0", fail="", keep="0"):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "scripts/demo/run_demo.sh"
            script.parent.mkdir(parents=True)
            script.write_bytes(Path(__file__).with_name(script.name).read_bytes())
            (root / ".env").write_text("PULSEAI_API_KEY=fixture-only")
            for cmd in ("python-demo", "docker"):
                stub = root / cmd
                stub.write_text("""#!/bin/bash
echo "$0 $*" >> calls
case "$*" in
  *check_recorder.py*) [ "$FAIL" != recorder ] ;;
  *" up "*) [ "$FAIL" != image ] ;;
  *replay_demo.py*) [ "$FAIL" != replay ] ;;
  *) exit 0 ;;
esac
""")
                stub.chmod(0o700)
            env = dict(PATH=tmp + os.pathsep + os.environ["PATH"], BUILD=build,
                       FAIL=fail, KEEP=keep, PYTHON="python-demo")
            res = subprocess.run(["bash", str(script)], cwd=root, env=env,
                                 capture_output=True, timeout=10)
            calls = root / "calls"
            return res.returncode, calls.read_text() if calls.exists() else ""

    def test_no_installs_or_pulls(self):
        code, calls = self.run_fixture()
        self.assertEqual(code, 0)
        self.assertLess(calls.index("check_recorder.py"), calls.index(" up "))
        self.assertIn("--no-build --pull never", calls)
        self.assertNotIn("install", calls)
        self.assertIn("replay_demo.py", calls)
        self.assertIn(" down", calls)

    def test_unavailable_recorder(self):
        code, calls = self.run_fixture(fail="recorder")
        self.assertEqual(code, 2)
        self.assertNotIn("docker", calls)

    def test_missing_image(self):
        code, calls = self.run_fixture(fail="image")
        self.assertNotEqual(code, 0)
        self.assertNotIn("replay_demo.py", calls)

    def test_browser_failure_stops_stack(self):
        code, calls = self.run_fixture(fail="replay")
        self.assertNotEqual(code, 0)
        self.assertIn(" down", calls)

    def test_keep_containers(self):
        code, calls = self.run_fixture(keep="1")
        self.assertEqual(code, 0)
        self.assertNotIn(" down", calls)

    def test_invalid_mode(self):
        for value in ("", "false", "2"):
            self.assertEqual(self.run_fixture(build=value), (2, ""))

    def test_online_setup_still_builds(self):
        code, calls = self.run_fixture(build="1")
        self.assertEqual(code, 0)
        self.assertIn(" up --build", calls)


if __name__ == "__main__":
    unittest.main()
