import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("PULSEAI_AUDIT_LOG_PATH", str(Path(os.environ.get("TMPDIR", "/tmp")) / "pulseai-test-audit.log"))
