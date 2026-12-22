"""Shared helpers for tests/test_release_*.py: a throw-away copy of the release inputs."""
import shutil
import subprocess
import sys
from pathlib import Path

import release as rel

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "release_manifest.py"
FIXTURES = ROOT / "tests" / "fixtures" / "release"


def copy_tree(dst: Path, with_manifest: bool = True) -> Path:
    """Copy every file the manifest covers (plus the committed manifest) into `dst`,
    keeping the repository layout, so tests can tamper with files safely."""
    for relpath, _role in rel.MANIFEST_FILES:
        target = dst / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relpath, target)
    if with_manifest:
        (dst / "release").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "release" / "manifest.json", dst / "release" / "manifest.json")
    return dst


def run_script(*args, env=None):
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True,
                          timeout=60, env=env)


def regenerate(root: Path) -> None:
    res = run_script("--generate", "--root", root)
    assert res.returncode == 0, res.stderr
