"""Every environment variable the backend reads must be documented in .env.example."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# ml_model.py is the retired CNN wrapper (ADR-0001); it is not on the API path.
LEGACY = {"PULSEAI_ARRHYTHMIA_MIN_CONF", "PULSEAI_BINARY_THRESHOLD", "PULSEAI_ENABLE_HEURISTIC_SAFETY",
          "PULSEAI_HIGH_UNCERTAINTY_THRESHOLD", "PULSEAI_MAX_NORMAL_PROB_FOR_ARR", "PULSEAI_NO_GUESS_UNCERTAINTY_THRESHOLD",
          "PULSEAI_REQUIRE_GOOD_QUALITY", "PULSEAI_REVIEW_UNCERTAINTY_THRESHOLD", "PULSEAI_STRONG_ML_OVERRIDE_CONF"}
PATTERN = re.compile(r"\b(PULSEAI_[A-Z0-9_]+|FIREBASE_KEY_PATH|FIREBASE_DB_URL|WEB_CONCURRENCY)\b")


def _names(text: str) -> set:
    return set(PATTERN.findall(text))


def test_every_backend_variable_is_documented():
    used = set()
    for path in (ROOT / "backend").glob("*.py"):
        used |= _names(path.read_text(encoding="utf-8"))
    documented = _names((ROOT / ".env.example").read_text(encoding="utf-8"))
    missing = sorted(used - documented - LEGACY)
    assert not missing, f"read by backend/*.py but missing from .env.example: {missing}"


def test_removed_or_unsafe_variables_are_not_advertised():
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "PULSEAI_ALLOW_PHI_LOGS" not in text      # removed: logs never carry identifiers
    assert "VITE_PULSEAI_API_KEY" not in text        # the bundle must not embed a key


def test_no_comment_on_an_assignment_line():
    """Docker's env files keep `NAME=   # text` as the value `# text`: every blank secret would become a public string."""
    bad = [ln for ln in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
           if re.match(r"[A-Za-z_][A-Za-z0-9_]*=.*\s#", ln) or re.match(r"[A-Za-z_][A-Za-z0-9_]*=\s*#", ln)]
    assert not bad, bad
