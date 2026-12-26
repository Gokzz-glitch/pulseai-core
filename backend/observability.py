"""A12 observability: structured logs with redaction, request IDs, Prometheus metrics, readiness.

Standard library only (plus the FastAPI/Starlette types the app already uses).

What this module is for
  * every log line is JSON (or redacted text), carries a request id, and passes through a
    redaction filter that removes ECG arrays, tokens, API keys, Authorization headers,
    query strings with secrets, patient labels and ages;
  * every HTTP request gets an X-Request-ID, one bounded access-log line (method, route
    TEMPLATE, status, duration, size: no path values, no query string, no bodies) and
    metrics with cardinality-safe labels;
  * GET /metrics (Prometheus text format, hand-rolled) and GET /ready (readiness, distinct
    from the /health liveness answer).

What it is NOT: a PHI scanner. The filter is a safety net for log text. The primary control is
not to log PHI in the first place; a free-text patient name in a message cannot be recognised.

Wiring in backend/main.py is a handful of `# --- A12 ---` blocks (see docs/ops/observability.md).
"""
import asyncio
import functools
import hmac
import itertools
import json
import logging
import math
import os
import re
import shutil
import sys
import threading
import time
import uuid
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

# --------------------------------------------------------------------------------------
# Redaction
# --------------------------------------------------------------------------------------

REDACTED = "[REDACTED]"
MAX_MESSAGE_CHARS = 2000
MAX_TRACE_CHARS = 4000

# Structured (extra=...) field names whose values are never logged.
_SENSITIVE_KEY_EXACT = frozenset({
    "authorization", "proxy_authorization", "x_api_key", "api_key", "apikey", "cookie", "set_cookie",
    "token", "access_token", "refresh_token", "id_token", "password", "passwd", "secret", "pw_hash",
    "signature", "mac", "jti", "device_key", "key",
    # signal data
    "adc", "ecg", "ecg_window", "ecg_snapshot", "samples", "sample", "signal", "strip", "waveform",
    "data", "payload", "body",
    # identity / health data
    "name", "patient_name", "full_name", "label", "patient_label", "age", "age_years", "dob",
    "date_of_birth", "phone", "email", "address", "patient_id", "implanted_device", "consent_id",
    "subject", "query", "query_string", "headers",
})
_SENSITIVE_KEY_PARTS = ("token", "secret", "password", "passwd", "api_key", "apikey", "authorization")


def _norm_key(key: Any) -> str:
    return str(key).strip().lower().replace("-", "_")


def is_sensitive_key(key: Any) -> bool:
    k = _norm_key(key)
    return k in _SENSITIVE_KEY_EXACT or any(p in k for p in _SENSITIVE_KEY_PARTS)


_SECRET_KEYS = (r"authorization|proxy[_-]authorization|x[_-]api[_-]key|api[_-]?key|access[_-]?token|"
                r"refresh[_-]?token|id[_-]?token|token|secret|password|passwd|pwd|pw[_-]hash|cookie|"
                r"set[_-]cookie|credential|signature|device[_-]key|jti|mac")
_PHI_KEYS = (r"age|age[_-]years|patient[_-]?(?:id|name|label)|full[_-]?name|name|label|dob|date[_-]of[_-]birth|"
             r"phone|email|address|consent[_-]id|implanted[_-]device")

def _token_repl(chunk: str) -> str:
    """Replace `a.b` / `a.b.c` chunks whose parts look like base64url (>=16 chars, a digit or capital in each)."""
    parts = chunk.split(".")
    if len(parts) in (2, 3) and len(parts[0]) >= 20 and all(
            len(p) >= 16 and any(c.isdigit() or c.isupper() for c in p) for p in parts):
        return "[REDACTED_TOKEN]"
    return chunk


_RULES: List[Tuple["re.Pattern[str]", Any]] = [
    # "Authorization: Bearer abc", "X-API-Key: abc"  (key, optional scheme, value)
    (re.compile(r"(?i)\b(authorization|proxy-authorization|x-api-key|cookie|set-cookie)\b(\s*[:=]\s*)"
                r"(?:(?:bearer|basic)\s+)?[^\s,;'\"}]+"), r"\1\2" + REDACTED),
    # a bare "Bearer <token>"
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 " + REDACTED),
    # key=value / key: value / "key": "value" for secrets and for patient fields
    (re.compile(r"(?i)([\"']?)\b(" + _SECRET_KEYS + r"|" + _PHI_KEYS + r")\b\1(\s*[:=]\s*)"
                r"(?!\[REDACTED)(\"[^\"]*\"|'[^']*'|[^\s&,;}\]\"']+)"), r"\1\2\1\3" + REDACTED),
    # the one existing free-text line that announces a patient: drop everything after the colon
    (re.compile(r"(?i)(patient registered:).*"), r"\1 " + REDACTED),
    # "aged 54", "age 54", "54 year old", "54-yo"
    (re.compile(r"(?i)\bage[ds]?\s+\d{1,3}\b"), "age " + REDACTED),
    (re.compile(r"(?i)\b\d{1,3}[- ]?(?:years?|yrs?)[- ]?old\b"), REDACTED + " old"),
    (re.compile(r"(?i)\b\d{1,3}[- ]?y/?o\b"), REDACTED),
    # bracketed numeric arrays of 8+ values (ECG strips, ADC batches)
    (re.compile(r"[\[(]\s*-?\d+(?:\.\d+)?(?:\s*,\s*-?\d+(?:\.\d+)?){7,}\s*,?\s*[\])]"), "[REDACTED_ARRAY]"),
    # bare comma lists of 16+ numbers (the frame MAC string "v2|dev|...|2048,2051,...")
    (re.compile(r"(?<![\d.])(?:-?\d+(?:\.\d+)?\s*,\s*){15,}-?\d+(?:\.\d+)?"), "[REDACTED_NUMLIST]"),
    # access-token shape base64url.base64url (C1); checked per chunk, linear time (see _token_repl)
    (re.compile(r"[A-Za-z0-9_.-]{37,}"), lambda m: _token_repl(m.group(0))),
    # long opaque blobs (hex keys, base64) of 64+ characters
    (re.compile(r"\b[A-Za-z0-9_-]{64,}\b"), "[REDACTED_BLOB]"),
]


def scrub_text(text: Any, limit: int = MAX_MESSAGE_CHARS) -> str:
    """Return `text` with secrets, signal arrays and patient fields replaced. Idempotent and bounded."""
    s = text if isinstance(text, str) else str(text)
    if len(s) > limit * 4:  # do not run regexes over megabytes
        s = s[: limit * 4] + "...[truncated]"
    for pattern, repl in _RULES:
        s = pattern.sub(repl, s)
    if len(s) > limit:
        s = s[:limit] + "...[truncated]"
    return s


def scrub_value(key: Any, value: Any, depth: int = 0) -> Any:
    """Redact one structured log field. Unknown object types are logged as their type name only."""
    if is_sensitive_key(key):
        return REDACTED
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, str):
        return scrub_text(value, 500)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<{type(value).__name__} len={len(value)}>"
    if isinstance(value, (list, tuple, set, frozenset)):
        n = len(value)
        if n > 16 or (n >= 8 and all(isinstance(v, (int, float)) for v in value)):
            return f"<{type(value).__name__} len={n} omitted>"
        return [scrub_value(key, v, depth + 1) for v in value]
    if isinstance(value, dict):
        if depth >= 3 or len(value) > 32:
            return f"<dict len={len(value)} omitted>"
        return {str(k): scrub_value(k, v, depth + 1) for k, v in value.items()}
    return f"<{type(value).__name__}>"


_STD_ATTRS = frozenset(logging.LogRecord("x", 0, "x", 0, "x", (), None).__dict__) | {
    "message", "asctime", "taskName", "request_id"}

request_id_var: ContextVar[str] = ContextVar("pulseai_request_id", default="-")


class ContextFilter(logging.Filter):
    """Attach the current request id to every record."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_var.get()
        return True


class RedactionFilter(logging.Filter):
    """Scrub message, args, structured extras and exception text in place. Never drops a record."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:  # bad format args must not break logging
            msg = str(record.msg)
        record.msg = scrub_text(msg)
        record.args = ()
        for key in [k for k in record.__dict__ if k not in _STD_ATTRS]:
            record.__dict__[key] = scrub_value(key, record.__dict__[key])
        if record.exc_info and not record.exc_text:
            try:
                record.exc_text = logging.Formatter().formatException(record.exc_info)
            except Exception:
                record.exc_text = "<exception text unavailable>"
        if record.exc_text:
            record.exc_text = scrub_text(record.exc_text, MAX_TRACE_CHARS)
        if record.stack_info:
            record.stack_info = scrub_text(record.stack_info, MAX_TRACE_CHARS)
        return True


class RateLimitFilter(logging.Filter):
    """Bound log volume: at most `burst` records per (logger, level, message template) per window.

    The first record after a window that suppressed anything carries `suppressed_before=N`.
    The access logger is keyed by status class instead, with its own larger budget.
    """

    def __init__(self, burst: int = 30, window_s: float = 10.0, access_burst: int = 200,
                 max_keys: int = 2000, clock: Callable[[], float] = time.monotonic) -> None:
        super().__init__()
        self.burst, self.window_s, self.access_burst = burst, window_s, access_burst
        self.max_keys, self._clock = max_keys, clock
        self._lock = threading.Lock()
        self._state: Dict[tuple, list] = {}  # key -> [window_start, count, suppressed]
        self._streams: Dict[tuple, list] = {}  # per logger+level; kept apart so template churn cannot evict it
        self.suppressed_total = 0

    def _allow(self, table: Dict[tuple, list], key: tuple, limit: int, now: float, record: logging.LogRecord) -> bool:
        st = table.get(key)
        if st is None:
            if len(table) >= self.max_keys:
                table.pop(next(iter(table)))  # evict the oldest key
            table[key] = [now, 1, 0]
            return True
        if now - st[0] >= self.window_s:
            if st[2] and not hasattr(record, "suppressed_before"):
                record.suppressed_before = st[2]
            st[0], st[1], st[2] = now, 1, 0
            return True
        st[1] += 1
        if st[1] > limit:
            st[2] += 1
            return False
        return True

    def filter(self, record: logging.LogRecord) -> bool:
        now = self._clock()
        with self._lock:
            if record.name == "pulseai.access":
                allowed = self._allow(self._state, (record.name, int(getattr(record, "status", 0) or 0) // 100),
                                      self.access_burst, now, record)
            else:  # per message template, and per logger+level for streams of ever-changing messages
                a = self._allow(self._state, (record.name, record.levelno, str(record.msg)[:160]),
                                self.burst, now, record)
                b = self._allow(self._streams, (record.name, record.levelno), self.burst * 10, now, record)
                allowed = a and b
            if not allowed:
                self.suppressed_total += 1
            return allowed


class JsonFormatter(logging.Formatter):
    """One JSON object per line; ASCII only so a message can never forge a second line."""

    def format(self, record: logging.LogRecord) -> str:
        doc: Dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": scrub_text(record.getMessage()),
        }
        rid = getattr(record, "request_id", "-")
        if rid and rid != "-":
            doc["request_id"] = rid
        for key, val in record.__dict__.items():
            if key not in _STD_ATTRS and not key.startswith("_"):
                doc[key] = scrub_value(key, val)  # idempotent: also protects a handler without the filter
        if record.exc_info and not record.exc_text:
            record.exc_text = self.formatException(record.exc_info)
        if record.exc_text:
            doc["exc"] = scrub_text(record.exc_text, MAX_TRACE_CHARS)
        if record.stack_info:
            doc["stack"] = scrub_text(record.stack_info, MAX_TRACE_CHARS)
        return json.dumps(doc, ensure_ascii=True, separators=(",", ":"), default=lambda o: f"<{type(o).__name__}>")


class TextFormatter(logging.Formatter):
    """Human-readable variant. Newlines inside a message are escaped so it stays one line."""

    def __init__(self) -> None:
        super().__init__("%(asctime)s %(levelname)s %(name)s [%(request_id)s] %(message)s")

    def format(self, record: logging.LogRecord) -> str:
        record = logging.makeLogRecord(record.__dict__)
        record.msg = scrub_text(record.getMessage()).replace("\r", "\\r").replace("\n", "\\n")
        record.args = ()
        if not hasattr(record, "request_id"):
            record.request_id = "-"
        return super().format(record)


_HANDLER_TAG = "_pulseai_observability"
_QUIET_LIBS = ("paho", "paho.mqtt", "websockets", "urllib3", "httpcore", "httpx", "multipart", "asyncio")
LOG_FORMATS = ("json", "text")


def configure_logging(stream: Any = None, level: Optional[str] = None, fmt: Optional[str] = None) -> logging.Handler:
    """Install the redacting handler on the root logger (idempotent) and return it.

    Env: PULSEAI_LOG_LEVEL (default INFO), PULSEAI_LOG_FORMAT (json|text, default json).
    """
    level_name = (level or os.getenv("PULSEAI_LOG_LEVEL", "INFO")).strip().upper() or "INFO"
    numeric = logging.getLevelName(level_name)
    bad_level = not isinstance(numeric, int)
    if bad_level:
        numeric = logging.INFO
    fmt_name = (fmt or os.getenv("PULSEAI_LOG_FORMAT", "json")).strip().lower() or "json"
    bad_fmt = fmt_name not in LOG_FORMATS
    if bad_fmt:
        fmt_name = "json"

    root = logging.getLogger()
    for h in [h for h in root.handlers if getattr(h, _HANDLER_TAG, False)]:
        root.removeHandler(h)
    handler = logging.StreamHandler(stream or sys.stderr)
    setattr(handler, _HANDLER_TAG, True)
    handler.setFormatter(JsonFormatter() if fmt_name == "json" else TextFormatter())
    # Order matters: tag with the request id, apply the volume limit on the original template,
    # then redact. Filters on the handler also see records propagated from child loggers.
    handler.addFilter(ContextFilter())
    handler.addFilter(_RATE_LIMITER)
    handler.addFilter(RedactionFilter())
    root.addHandler(handler)
    root.setLevel(numeric)

    # uvicorn installs its own handlers (and logs request lines with the query string): route
    # everything through ours and rely on the access log written by the middleware instead.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers = []
        lg.propagate = True
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    # Libraries that can log payload bytes at DEBUG are held at WARNING whatever the app level.
    for name in _QUIET_LIBS:
        logging.getLogger(name).setLevel(logging.WARNING)
    log = logging.getLogger("pulseai.observability")
    if bad_level:
        log.warning("PULSEAI_LOG_LEVEL=%r is not a level name; using INFO", level_name)
    if bad_fmt:
        log.warning("PULSEAI_LOG_FORMAT must be json or text; using json")
    return handler


_RATE_LIMITER = RateLimitFilter()

# --------------------------------------------------------------------------------------
# Metrics registry (Prometheus text exposition 0.0.4)
# --------------------------------------------------------------------------------------

MAX_SERIES_PER_METRIC = 200
OVERFLOW = "overflow"


def _esc(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _fmt(v: float) -> str:
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, int):
        return str(v)
    if math.isnan(v):
        return "NaN"
    if math.isinf(v):
        return "+Inf" if v > 0 else "-Inf"
    return repr(float(v))


def _labels_str(names: Tuple[str, ...], values: Tuple[str, ...], extra: str = "") -> str:
    parts = [f'{n}="{_esc(v)}"' for n, v in zip(names, values)]
    if extra:
        parts.append(extra)
    return "{" + ",".join(parts) + "}" if parts else ""


class _Metric:
    kind = "untyped"

    def __init__(self, name: str, help_text: str, labelnames: Tuple[str, ...] = ()) -> None:
        self.name, self.help, self.labelnames = name, help_text, tuple(labelnames)
        self._lock = threading.Lock()
        self._series: Dict[Tuple[str, ...], Any] = {}

    def _key(self, labels: Dict[str, Any]) -> Tuple[str, ...]:
        key = tuple(str(labels.get(n, ""))[:80] for n in self.labelnames)
        if key not in self._series and len(self._series) >= MAX_SERIES_PER_METRIC:
            return tuple(OVERFLOW for _ in self.labelnames)  # cardinality guard
        return key

    def render(self) -> List[str]:
        raise NotImplementedError

    def _header(self) -> List[str]:
        return [f"# HELP {self.name} {self.help}", f"# TYPE {self.name} {self.kind}"]


class Counter(_Metric):
    kind = "counter"

    def inc(self, amount: float = 1, **labels: Any) -> None:
        with self._lock:
            k = self._key(labels)
            self._series[k] = self._series.get(k, 0) + amount

    def value(self, **labels: Any) -> float:
        with self._lock:
            return self._series.get(tuple(str(labels.get(n, ""))[:80] for n in self.labelnames), 0)

    def render(self) -> List[str]:
        with self._lock:
            items = sorted(self._series.items())
        out = self._header()
        for k, v in items:
            out.append(f"{self.name}{_labels_str(self.labelnames, k)} {_fmt(v)}")
        if not items and not self.labelnames:
            out.append(f"{self.name} 0")
        return out


class Gauge(_Metric):
    kind = "gauge"

    def set(self, value: float, **labels: Any) -> None:
        with self._lock:
            self._series[self._key(labels)] = value

    def inc(self, amount: float = 1, **labels: Any) -> None:
        with self._lock:
            k = self._key(labels)
            self._series[k] = self._series.get(k, 0) + amount

    def render(self) -> List[str]:
        with self._lock:
            items = sorted(self._series.items())
        out = self._header()
        for k, v in items:
            out.append(f"{self.name}{_labels_str(self.labelnames, k)} {_fmt(v)}")
        if not items and not self.labelnames:
            out.append(f"{self.name} 0")
        return out


class Histogram(_Metric):
    kind = "histogram"

    def __init__(self, name: str, help_text: str, buckets: Iterable[float], labelnames: Tuple[str, ...] = ()) -> None:
        super().__init__(name, help_text, labelnames)
        self.buckets = tuple(sorted(float(b) for b in buckets))

    def observe(self, value: float, **labels: Any) -> None:
        with self._lock:
            k = self._key(labels)
            s = self._series.get(k)
            if s is None:
                s = self._series[k] = [[0] * len(self.buckets), 0.0, 0]
            for i, ub in enumerate(self.buckets):
                if value <= ub:
                    s[0][i] += 1  # stored per bucket; rendered cumulatively
                    break
            s[1] += value
            s[2] += 1

    def snapshot(self, **labels: Any) -> Tuple[int, float]:
        with self._lock:
            s = self._series.get(tuple(str(labels.get(n, ""))[:80] for n in self.labelnames))
            return (s[2], s[1]) if s else (0, 0.0)

    def render(self) -> List[str]:
        with self._lock:
            items = sorted((k, [list(v[0]), v[1], v[2]]) for k, v in self._series.items())
        out = self._header()
        for k, (per_bucket, total, count) in items:
            cum = 0
            for ub, n in zip(self.buckets, per_bucket):
                cum += n
                out.append(f"{self.name}_bucket{_labels_str(self.labelnames, k, 'le=' + chr(34) + _fmt(ub) + chr(34))} {cum}")
            out.append(f"{self.name}_bucket{_labels_str(self.labelnames, k, 'le=' + chr(34) + '+Inf' + chr(34))} {count}")
            out.append(f"{self.name}_sum{_labels_str(self.labelnames, k)} {_fmt(total)}")
            out.append(f"{self.name}_count{_labels_str(self.labelnames, k)} {count}")
        return out


class GaugeFunc:
    """A gauge computed at scrape time. `fn` returns a number, or a list of (labels dict, number)."""

    def __init__(self, name: str, help_text: str, fn: Callable[[], Any], labelnames: Tuple[str, ...] = (),
                 kind: str = "gauge") -> None:
        self.name, self.help, self.fn, self.labelnames, self.kind = name, help_text, fn, tuple(labelnames), kind

    def render(self) -> List[str]:
        try:
            res = self.fn()
        except Exception:  # a broken probe hides its own series; it must not break the scrape
            logging.getLogger("pulseai.observability").debug("collector %s failed", self.name, exc_info=True)
            return []
        if res is None:
            return []
        rows = res if isinstance(res, list) else [({}, res)]
        out = [f"# HELP {self.name} {self.help}", f"# TYPE {self.name} {self.kind}"]
        for labels, val in rows:
            key = tuple(str(labels.get(n, ""))[:80] for n in self.labelnames)
            out.append(f"{self.name}{_labels_str(self.labelnames, key)} {_fmt(val)}")
        return out


class Registry:
    def __init__(self) -> None:
        self._metrics: List[Any] = []

    def add(self, metric: Any) -> Any:
        self._metrics.append(metric)
        return metric

    def render(self) -> str:
        lines: List[str] = []
        for m in self._metrics:
            lines.extend(m.render())
        return "\n".join(lines) + "\n"

    def names(self) -> List[str]:
        return [m.name for m in self._metrics]


REGISTRY = Registry()

_HTTP_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
_ANALYSIS_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0)

HTTP_REQUESTS = REGISTRY.add(Counter("http_requests_total", "HTTP requests by route template, method and status.",
                                     ("route", "method", "status")))
HTTP_DURATION = REGISTRY.add(Histogram("http_request_duration_seconds", "HTTP request duration by route template.",
                                       _HTTP_BUCKETS, ("route", "method")))
HTTP_IN_FLIGHT = REGISTRY.add(Gauge("http_requests_in_flight", "HTTP requests currently being served."))
WS_CONNECTIONS = REGISTRY.add(Counter("ws_connections_total", "WebSocket connections by outcome: a signed-in viewer, or refused (sign-in, client cap).", ("outcome",)))
ANALYSIS_TOTAL = REGISTRY.add(Counter("analysis_total", "Strip analyses by result category.", ("category",)))
ANALYSIS_DURATION = REGISTRY.add(Histogram("analysis_duration_seconds", "Time spent in one strip analysis.",
                                           _ANALYSIS_BUCKETS))
ANALYSIS_ERRORS = REGISTRY.add(Counter("analysis_errors_total", "Strip analyses or analysis cycles that raised, "
                                       "also when the input guard turned the error into POOR_RECORDING."))
STRIPS_REJECTED = REGISTRY.add(Counter("strips_rejected_total",
                                       "Strips refused or returned as POOR_RECORDING, by bounded reason.", ("reason",)))
LEADS_OFF_EVENTS = REGISTRY.add(Counter("leads_off_events_total", "Transitions from leads-on to leads-off."))
AUDIT_APPEND_FAILURES = REGISTRY.add(Counter("audit_append_failures_total", "Audit log appends that raised."))
LOG_SUPPRESSED = REGISTRY.add(GaugeFunc("log_records_suppressed_total",
                                        "Log records dropped by the volume limiter since start.",
                                        lambda: _RATE_LIMITER.suppressed_total, kind="counter"))

CATEGORIES_KNOWN = frozenset({"REGULAR_NO_AF", "POSSIBLE_AF", "INCONCLUSIVE_HR_LOW", "INCONCLUSIVE_HR_HIGH",
                              "INCONCLUSIVE", "POOR_RECORDING", "not_analysed"})
REJECT_REASONS = ("leads_off", "too_short", "non_finite", "flat_signal", "saturated", "too_few_beats", "noisy",
                  "timing_gap", "invalid_input", "too_long", "population_not_evaluated", "other")
_REASON_MAP = (  # first match wins: (substring of the free-text reason, bounded label)
    ("leads_off", "leads_off"), ("shorter", "too_short"), ("too_short", "too_short"),
    ("non_finite", "non_finite"), ("flat", "flat_signal"), ("saturat", "saturated"),
    ("too_few_beats", "too_few_beats"), ("noise", "noisy"), ("artefact", "noisy"),
    ("gap", "timing_gap"), ("missing", "timing_gap"), ("timing", "timing_gap"), ("seq", "timing_gap"),
    ("population", "population_not_evaluated"),
)
_HTTP_REJECT = {400: "invalid_input", 413: "too_long", 422: "population_not_evaluated"}
_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})

# Series that exist from the first scrape, so rate()/increase() see the first event.
for _c in sorted(CATEGORIES_KNOWN | {"other"}):
    ANALYSIS_TOTAL.inc(0, category=_c)
for _r in REJECT_REASONS:
    STRIPS_REJECTED.inc(0, reason=_r)
for _o in ("accepted", "rejected"):
    WS_CONNECTIONS.inc(0, outcome=_o)


def normalise_reject_reason(text: Any) -> str:
    t = str(text or "").lower()
    for needle, label in _REASON_MAP:
        if needle in t:
            return label
    return "other"


def category_label(result: Any) -> str:
    if isinstance(result, dict):
        cat = result.get("category")
        if cat is None and result.get("status") == "not_analysed":
            return "not_analysed"
        if cat in CATEGORIES_KNOWN:
            return cat
    return "other"


# --------------------------------------------------------------------------------------
# Runtime telemetry and wrappers (applied to main.py callables; see docs/ops/observability.md)
# --------------------------------------------------------------------------------------

class _Telemetry:
    def __init__(self) -> None:
        self.started_mono = time.monotonic()
        self.started_wall = time.time()
        self.last_sample_mono: Optional[float] = None         # ECG arrived, by any path
        self.last_single_sample_mono: Optional[float] = None  # through the per-sample callback (fills ecg_buffer)
        self.leads_off: Optional[bool] = None
        self.cycle_inflight = 0
        self.cycle_oldest_start: Dict[int, float] = {}
        self._cycle_ids = itertools.count(1)
        self.last_cycle_end_mono: Optional[float] = None
        self.last_cycle_start_mono: Optional[float] = None
        self.audit_last_ok_mono: Optional[float] = None
        self.audit_last_fail_mono: Optional[float] = None


TELEMETRY = _Telemetry()


def wrap_sample_callback(fn: Callable) -> Callable:
    """Record 'a sample arrived' for seconds_since_last_sample. Two attribute writes per sample."""
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        TELEMETRY.last_sample_mono = TELEMETRY.last_single_sample_mono = time.monotonic()
        return fn(*args, **kwargs)
    return wrapper


def note_frame() -> None:
    """A device frame (v2) was accepted. Without this, PulseaiDataStale fires for every signed device."""
    TELEMETRY.last_sample_mono = time.monotonic()


def wrap_status_callback(fn: Callable) -> Callable:
    """Count leads-on -> leads-off transitions."""
    @functools.wraps(fn)
    def wrapper(is_on: bool, *args: Any, **kwargs: Any) -> Any:
        off = not is_on
        if off and TELEMETRY.leads_off is False:
            LEADS_OFF_EVENTS.inc()
        TELEMETRY.leads_off = off
        return fn(is_on, *args, **kwargs)
    return wrapper


def record_analysis(result: Any, seconds: float) -> None:
    cat = category_label(result)
    ANALYSIS_TOTAL.inc(category=cat)
    ANALYSIS_DURATION.observe(seconds)
    if cat == "POOR_RECORDING" and isinstance(result, dict):
        if result.get("reason") == "analysis_error":  # input_guard caught an exception of the algorithm
            ANALYSIS_ERRORS.inc()
        STRIPS_REJECTED.inc(reason=normalise_reject_reason(result.get("reason")))


def instrument_analysis(fn: Callable) -> Callable:
    """Wrap main._analyse: count by category, time it, count errors."""
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        t0 = time.perf_counter()
        try:
            res = fn(*args, **kwargs)
        except Exception:
            ANALYSIS_ERRORS.inc()
            raise
        record_analysis(res, time.perf_counter() - t0)
        return res
    return wrapper


def instrument_cycle(fn: Callable) -> Callable:
    """Wrap main.run_inference_cycle (a coroutine function): in-flight tracking for /ready."""
    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        cid = next(TELEMETRY._cycle_ids)
        now = time.monotonic()
        TELEMETRY.cycle_oldest_start[cid] = now
        TELEMETRY.last_cycle_start_mono = now
        try:
            return await fn(*args, **kwargs)
        except asyncio.CancelledError:
            raise
        except Exception:
            ANALYSIS_ERRORS.inc()
            logging.getLogger("pulseai.observability").error("analysis cycle failed", exc_info=True)
            raise
        finally:
            TELEMETRY.cycle_oldest_start.pop(cid, None)
            TELEMETRY.last_cycle_end_mono = time.monotonic()
    return wrapper


def instrument_audit(audit: Any) -> Any:
    """Count audit append failures and remember when appends last worked. Idempotent."""
    if getattr(audit, "_a12_instrumented", False):
        return audit
    original = audit.append

    @functools.wraps(original)
    def append(*args: Any, **kwargs: Any) -> Any:
        try:
            out = original(*args, **kwargs)
        except Exception:
            AUDIT_APPEND_FAILURES.inc()
            TELEMETRY.audit_last_fail_mono = time.monotonic()
            raise
        TELEMETRY.audit_last_ok_mono = time.monotonic()
        return out

    audit.append = append
    audit._a12_instrumented = True
    return audit


# --------------------------------------------------------------------------------------
# Audit-chain check with a cache (verify() reads the whole file; a scrape must stay cheap)
# --------------------------------------------------------------------------------------

AUDIT_VERIFY_BASE_TTL_S = 60.0


class AuditChainCache:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._result: Optional[dict] = None
        self._at = 0.0
        self._for: Any = None

    def get(self, audit: Any) -> dict:
        with self._lock:
            now = self._clock()
            ttl = AUDIT_VERIFY_BASE_TTL_S
            if ttl > 0:  # ttl == 0 means "never cache" (tests, debugging)
                try:
                    ttl = max(ttl, os.path.getsize(audit.path) / 1e6 * 5.0)  # large logs are re-read less often
                except (OSError, AttributeError):
                    pass
            if self._result is not None and self._for is audit and now - self._at < ttl:
                return dict(self._result, age_s=now - self._at)
            res: dict = {"ok": False, "records": 0, "error": "unreadable"}
            for attempt in range(3):  # a concurrent append can leave a half-written last line
                try:
                    res = dict(audit.verify())
                    break
                except Exception as exc:
                    res = {"ok": False, "records": 0, "error": type(exc).__name__}
                    time.sleep(0.05 * (attempt + 1))
            self._result, self._at, self._for = res, now, audit
            return dict(res, age_s=0.0)


AUDIT_CACHE = AuditChainCache()

# --------------------------------------------------------------------------------------
# Readiness
# --------------------------------------------------------------------------------------

ANALYSIS_STUCK_S = 30.0
AUDIT_RECENT_FAIL_S = 60.0
DATA_FRESH_S = 10.0


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


class Context:
    """What the observability layer needs from main.py, as callables so it never imports main."""

    def __init__(self, get_state: Callable[[], Any], get_ingestor: Callable[[], Any], get_manager: Callable[[], Any],
                 config_check: Callable[[], None], app_version: str, algorithm_version: str,
                 deployment_env: str, analyse_every_seconds: float = 5.0) -> None:
        self.get_state, self.get_ingestor, self.get_manager = get_state, get_ingestor, get_manager
        self.config_check = config_check
        self.app_version, self.algorithm_version, self.deployment_env = app_version, algorithm_version, deployment_env
        self.analyse_every_seconds = analyse_every_seconds


_CTX: Optional[Context] = None


def probe_audit_writable(audit: Any) -> Tuple[bool, str]:
    """Can the audit file be opened for append, with disk space left? Writes nothing to the chain."""
    path = getattr(audit, "path", None)
    if path is None:
        return False, "audit logger has no path"
    try:
        with open(path, "a", encoding="utf-8"):
            pass
        free = shutil.disk_usage(os.path.dirname(os.path.abspath(str(path)))).free
        min_free_mb = _env_float("PULSEAI_READY_MIN_FREE_MB", 20.0)
        if free < min_free_mb * 1024 * 1024:
            return False, f"audit volume has less than {min_free_mb:g} MB free"
    except OSError as exc:  # never put the path in the answer: /ready is unauthenticated
        return False, f"audit log not writable ({type(exc).__name__}, errno {exc.errno})"
    fail, ok = TELEMETRY.audit_last_fail_mono, TELEMETRY.audit_last_ok_mono
    if fail is not None and time.monotonic() - fail < AUDIT_RECENT_FAIL_S and (ok is None or ok < fail):
        return False, "an audit append failed in the last 60 s"
    return True, "ok"


def seconds_since_last_sample() -> float:
    ref = TELEMETRY.last_sample_mono if TELEMETRY.last_sample_mono is not None else TELEMETRY.started_mono
    return max(0.0, time.monotonic() - ref)


def evaluate_readiness(ctx: Context) -> Tuple[bool, Dict[str, dict]]:
    checks: Dict[str, dict] = {}
    now = time.monotonic()

    # ingestion engine started and no ingestion task died with an exception
    ing = ctx.get_ingestor()
    dead = []
    for t in list(getattr(ing, "_tasks", []) or []):
        try:
            if t.done() and not t.cancelled() and t.exception() is not None:
                dead.append(type(t.exception()).__name__)
        except Exception:
            continue
    if not getattr(ing, "is_running", False):
        checks["ingestion"] = {"ok": False, "gating": True, "detail": "ingestion engine is not running"}
    elif dead:
        checks["ingestion"] = {"ok": False, "gating": True, "detail": "ingestion task failed: " + ",".join(sorted(set(dead)))}
    else:
        checks["ingestion"] = {"ok": True, "gating": True, "detail": "ok"}

    # analysis loop: nothing stuck, and (while data flows and strips are full) results keep coming
    oldest = min(TELEMETRY.cycle_oldest_start.values(), default=None)
    detail, ok = "ok", True
    if oldest is not None and now - oldest > ANALYSIS_STUCK_S:
        ok, detail = False, f"an analysis cycle has been running for {now - oldest:.0f} s"
    else:
        st = ctx.get_state()
        # ecg_buffer is filled by single samples only; v2 frames start a cycle with each strip, so a
        # buffer left full by an earlier replay must not count as "strips are full" when frames arrive
        single = TELEMETRY.last_single_sample_mono
        flowing = single is not None and now - single < 5.0
        full = len(getattr(st, "ecg_buffer", ())) >= getattr(getattr(st, "ecg_buffer", None), "maxlen", 1 << 30)
        last = TELEMETRY.last_cycle_end_mono or TELEMETRY.last_cycle_start_mono
        limit = max(60.0, 6.0 * ctx.analyse_every_seconds)
        if flowing and full and not getattr(st, "leads_off", False) and last is not None and now - last > limit:
            ok, detail = False, f"no analysis cycle for {now - last:.0f} s while samples arrive"
    checks["analysis"] = {"ok": ok, "gating": True, "detail": detail}

    # audit log writable (open for append, free space, no fresh append failure)
    ok, detail = probe_audit_writable(ctx.get_state().audit_logger)
    checks["audit"] = {"ok": ok, "gating": True, "detail": detail}

    # configuration still valid, and the fitted rhythm parameters actually loaded
    try:
        ctx.config_check()
        checks["config"] = {"ok": True, "gating": True, "detail": "ok"}
    except Exception as exc:
        checks["config"] = {"ok": False, "gating": True, "detail": scrub_text(f"{type(exc).__name__}: {exc}", 200)}

    # informational only: a device that is switched off is a data-stale alert, not an unready server
    age = seconds_since_last_sample()
    checks["data_flowing"] = {"ok": age < DATA_FRESH_S, "gating": False,
                              "detail": f"last sample {age:.0f} s ago" if TELEMETRY.last_sample_mono else "no sample yet"}
    return all(c["ok"] for c in checks.values() if c["gating"]), checks


# --------------------------------------------------------------------------------------
# Collectors read at scrape time
# --------------------------------------------------------------------------------------

def _mqtt_connected() -> int:
    client = getattr(_CTX.get_ingestor(), "_mqtt_client", None) if _CTX else None
    try:
        return 1 if client is not None and client.is_connected() else 0
    except Exception:
        return 0


def _audit_status() -> Optional[dict]:
    return AUDIT_CACHE.get(_CTX.get_state().audit_logger) if _CTX else None


def _rss_bytes() -> Optional[int]:
    try:
        with open("/proc/self/statm") as fh:
            return int(fh.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError):
        return None


def _when_ctx(fn: Callable[[Context], Any]) -> Callable[[], Any]:
    return lambda: fn(_CTX) if _CTX else None


_SOURCES = ("SIMULATION", "MQTT", "SERIAL", "BLUETOOTH", "HTTP", "REMOTE", "RECORDED_REAL", "REPLAY", "SOCKET")

REGISTRY.add(GaugeFunc("build_info", "Build information (value is always 1).", _when_ctx(
    lambda c: [({"version": c.app_version, "algorithm_version": c.algorithm_version,
                 "deployment_env": c.deployment_env}, 1)]), ("version", "algorithm_version", "deployment_env")))
REGISTRY.add(GaugeFunc("ready", "1 when /ready would answer 200.", _when_ctx(
    lambda c: 1 if evaluate_readiness(c)[0] else 0)))
REGISTRY.add(GaugeFunc("ws_clients", "Connected WebSocket clients.", _when_ctx(
    lambda c: len(c.get_manager().active_connections))))
REGISTRY.add(GaugeFunc("ws_clients_max", "Client cap (PULSEAI_MAX_WS_CLIENTS); further clients are refused.",
                       _when_ctx(lambda c: c.get_manager().max_clients)))
REGISTRY.add(GaugeFunc("mqtt_connected", "1 when the MQTT client reports a broker connection (0 if MQTT is unused).",
                       _mqtt_connected))
REGISTRY.add(GaugeFunc("seconds_since_last_sample",
                       "Seconds since any sample reached the pipeline (since start if none yet).",
                       seconds_since_last_sample))
REGISTRY.add(GaugeFunc("leads_off", "1 while the device reports leads-off.", _when_ctx(
    lambda c: 1 if getattr(c.get_state(), "leads_off", False) else 0)))
REGISTRY.add(GaugeFunc("ingest_source_info", "Active data source (value is always 1).", _when_ctx(
    lambda c: [({"source": s if s in _SOURCES else "OTHER"}, 1)
               for s in [str(getattr(c.get_ingestor(), "active_source", "")).upper()]]), ("source",)))
REGISTRY.add(GaugeFunc("analysis_inflight", "Analysis cycles currently running.",
                       lambda: len(TELEMETRY.cycle_oldest_start)))
REGISTRY.add(GaugeFunc("seconds_since_last_analysis", "Seconds since an analysis cycle finished (-1 if none yet).",
                       lambda: -1 if TELEMETRY.last_cycle_end_mono is None
                       else time.monotonic() - TELEMETRY.last_cycle_end_mono))
REGISTRY.add(GaugeFunc("audit_chain_ok", "1 if the audit hash chain verified (result cached; see audit_chain_age_seconds).",
                       lambda: (lambda s: None if s is None else 1 if s["ok"] else 0)(_audit_status())))
REGISTRY.add(GaugeFunc("audit_records", "Records the audit chain verification counted.",
                       lambda: (lambda s: None if s is None else s.get("records", 0))(_audit_status())))
REGISTRY.add(GaugeFunc("audit_chain_age_seconds", "Age of the cached audit chain verification.",
                       lambda: (lambda s: None if s is None else s.get("age_s", 0.0))(_audit_status())))
REGISTRY.add(GaugeFunc("audit_writable", "1 if the audit file can be opened for append with free space.", _when_ctx(
    lambda c: 1 if probe_audit_writable(c.get_state().audit_logger)[0] else 0)))
REGISTRY.add(GaugeFunc("process_start_time_seconds", "Process start, seconds since the epoch.",
                       lambda: TELEMETRY.started_wall))
REGISTRY.add(GaugeFunc("process_cpu_seconds_total", "CPU seconds used by this process.", time.process_time,
                       kind="counter"))
REGISTRY.add(GaugeFunc("process_resident_memory_bytes", "Resident memory (Linux only; absent elsewhere).", _rss_bytes))

# --------------------------------------------------------------------------------------
# ASGI middleware: request id, access log, HTTP metrics
# --------------------------------------------------------------------------------------

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{8,64}$")
_QUIET_ROUTES = frozenset({"/metrics", "/health", "/api/health", "/ready"})
access_logger = logging.getLogger("pulseai.access")


def new_request_id() -> str:
    return uuid.uuid4().hex


def _inbound_request_id(scope: dict) -> Optional[str]:
    for k, v in scope.get("headers") or ():
        if k == b"x-request-id":
            try:
                cand = v.decode("ascii")
            except UnicodeDecodeError:
                return None
            return cand if _REQUEST_ID_RE.match(cand) else None
    return None


def route_template(scope: dict) -> str:
    """The route's path template ('/api/consent/{id}'), never the raw path. 'unmatched' if none."""
    route = scope.get("route")
    path = getattr(route, "path", None)
    if isinstance(path, str):
        return path
    app = scope.get("app")
    try:
        from starlette.routing import Match
        for r in getattr(app, "routes", ()):
            if r.matches(scope)[0] == Match.FULL and isinstance(getattr(r, "path", None), str):
                return r.path
    except Exception:
        pass
    return "unmatched"


class ObservabilityMiddleware:
    """Pure ASGI (no BaseHTTPMiddleware): safe for streaming and WebSockets, small overhead."""

    def __init__(self, app: Callable) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        rid = _inbound_request_id(scope) or new_request_id()
        token = request_id_var.set(rid)
        try:
            if scope["type"] == "http":
                await self._http(scope, receive, send, rid)
            else:
                await self._websocket(scope, receive, send)
        finally:
            request_id_var.reset(token)

    async def _http(self, scope: dict, receive: Callable, send: Callable, rid: str) -> None:
        t0 = time.perf_counter()
        status, size = 500, 0

        async def send_wrapper(message: dict) -> None:
            nonlocal status, size
            if message["type"] == "http.response.start":
                status = int(message["status"])
                headers = list(message.get("headers") or [])
                if not any(k.lower() == b"x-request-id" for k, _ in headers):
                    headers.append((b"x-request-id", rid.encode("ascii")))
                message = {**message, "headers": headers}
            elif message["type"] == "http.response.body":
                size += len(message.get("body") or b"")
            await send(message)

        HTTP_IN_FLIGHT.inc()
        try:
            await self.app(scope, receive, send_wrapper)
        except Exception as exc:
            logging.getLogger("pulseai.observability").error(
                "unhandled %s while serving request", type(exc).__name__, exc_info=True)
            raise
        finally:
            HTTP_IN_FLIGHT.inc(-1)
            dur = time.perf_counter() - t0
            route = route_template(scope)
            method = scope.get("method", "")
            method = method if method in _METHODS else "OTHER"
            code = status
            HTTP_REQUESTS.inc(route=route, method=method, status=code)
            HTTP_DURATION.observe(dur, route=route, method=method)
            if route == "/api/predict" and code in _HTTP_REJECT:
                STRIPS_REJECTED.inc(reason=_HTTP_REJECT[code])
            quiet = route in _QUIET_ROUTES  # probes and scrapes: DEBUG when fine, WARNING (not ERROR) when not
            level = (logging.DEBUG if quiet and code < 400 else logging.WARNING if quiet
                     else logging.ERROR if code >= 500 else logging.INFO)
            if access_logger.isEnabledFor(level):
                access_logger.log(
                    level, "%s %s %d %.1fms %dB", method, route, code, dur * 1000.0, size,
                    extra={"method": method, "route": route, "status": code,
                           "duration_ms": round(dur * 1000.0, 2), "bytes": size})

    async def _websocket(self, scope: dict, receive: Callable, send: Callable) -> None:
        """Count the sockets that are refused before they open (unknown path, HTTP answer).

        An opened socket is not yet a viewer: sign-in and the client cap come after the accept, so
        main.websocket_endpoint counts those outcomes.
        """
        done = False

        async def send_wrapper(message: dict) -> None:
            nonlocal done
            if not done:
                if message["type"] == "websocket.accept":
                    done = True
                elif message["type"] in ("websocket.close", "websocket.http.response.start"):
                    done = True
                    WS_CONNECTIONS.inc(outcome="rejected")
            await send(message)

        await self.app(scope, receive, send_wrapper)


# --------------------------------------------------------------------------------------
# Endpoints
# --------------------------------------------------------------------------------------

_LOOPBACK = frozenset({"127.0.0.1", "::1", "::ffff:127.0.0.1", "localhost"})
_PROXY_HEADERS = ("x-forwarded-for", "x-forwarded-host", "x-real-ip", "forwarded", "via")
_admin_checker: Optional[Callable[[Request], bool]] = None


def set_admin_checker(fn: Optional[Callable[[Request], bool]]) -> None:
    """TODO(integrator): once backend/auth.py exists, register `lambda req: role_of(req) == "admin"`.

    Until then /metrics is open only to direct loopback callers, a bearer PULSEAI_METRICS_TOKEN
    holder, or when PULSEAI_METRICS_PUBLIC=1.
    """
    global _admin_checker
    _admin_checker = fn


def _truthy(name: str) -> bool:
    return os.getenv(name, "0").strip().lower() in ("1", "true", "yes")


def scrape_token_ok(headers: Mapping[str, str]) -> bool:
    """The request carries PULSEAI_METRICS_TOKEN: Prometheus, not a user."""
    token = os.getenv("PULSEAI_METRICS_TOKEN", "")
    supplied = headers.get("authorization", "")
    return bool(token) and supplied.lower().startswith("bearer ") and hmac.compare_digest(
        supplied[7:].strip().encode(), token.encode())


def metrics_allowed(request: Request) -> bool:
    if _truthy("PULSEAI_METRICS_PUBLIC") or scrape_token_ok(request.headers):
        return True
    if getattr(request.state, "role", None) == "admin":
        return True
    if _admin_checker is not None:
        try:
            if _admin_checker(request):
                return True
        except Exception:
            pass
    host = request.client.host if request.client else ""
    # A reverse proxy on the same host would make every caller look like loopback: a proxy
    # header means "not a direct local call".
    return host in _LOOPBACK and not any(h in request.headers for h in _PROXY_HEADERS)


def metrics_endpoint(request: Request) -> Response:
    if not metrics_allowed(request):
        return JSONResponse({"detail": "metrics access denied"}, status_code=403)
    return Response(REGISTRY.render(), media_type="text/plain; version=0.0.4; charset=utf-8",
                    headers={"Cache-Control": "no-store"})


def ready_endpoint() -> Response:
    if _CTX is None:
        return JSONResponse({"status": "not_ready", "detail": "observability not installed"}, status_code=503)
    ready, checks = evaluate_readiness(_CTX)
    return JSONResponse({"status": "ready" if ready else "not_ready", "checks": checks},
                        status_code=200 if ready else 503, headers={"Cache-Control": "no-store"})


def install(app: Any, ctx: Context) -> None:
    """Register /metrics, /ready and the middleware. Call LAST among add_middleware calls in main.py
    so request-id/access-log/metrics are the outermost layer (CONTRACTS C4)."""
    global _CTX
    _CTX = ctx
    if getattr(app.state, "_a12_installed", False):
        return
    app.state._a12_installed = True
    app.add_api_route("/metrics", metrics_endpoint, methods=["GET"], include_in_schema=False)
    app.add_api_route("/ready", ready_endpoint, methods=["GET"], include_in_schema=False)
    app.add_middleware(ObservabilityMiddleware)
