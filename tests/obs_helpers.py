"""Shared helpers for tests/test_observability_*.py (not a test module)."""
import io
import logging
import re
from contextlib import contextmanager

import observability as obs

_SAMPLE = re.compile(r'^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{(.*)\})? (-?[0-9.eE+-]+|NaN|\+Inf|-Inf)$')
_LABEL = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:[^"\\]|\\.)*)"')


def parse_prom(text):
    """Strict-enough parser for the Prometheus text format 0.0.4.

    Returns {metric_name: {"type": str, "help": str, "samples": {(sample_name, labels_tuple): float}}}.
    Fails (AssertionError) on a line that is not HELP/TYPE/sample, a sample before its TYPE, or a
    duplicate series.
    """
    out = {}
    current = None
    for line in text.splitlines():
        if not line.strip():
            continue
        if line.startswith("# HELP "):
            name, _, helptext = line[7:].partition(" ")
            out.setdefault(name, {"type": None, "help": helptext, "samples": {}})
            current = name
            continue
        if line.startswith("# TYPE "):
            name, _, kind = line[7:].partition(" ")
            assert kind in ("counter", "gauge", "histogram", "summary", "untyped"), line
            out.setdefault(name, {"type": None, "help": "", "samples": {}})["type"] = kind
            current = name
            continue
        assert not line.startswith("#"), line
        m = _SAMPLE.match(line)
        assert m, f"not a valid sample line: {line!r}"
        sample, _, rawlabels, value = m.groups()
        labels = tuple(sorted((k, v) for k, v in _LABEL.findall(rawlabels or "")))
        base = re.sub(r"_(bucket|sum|count)$", "", sample) if current and sample.startswith(current) else sample
        assert current is not None and (sample == current or base == current), f"sample {sample} before its TYPE"
        key = (sample, labels)
        assert key not in out[current]["samples"], f"duplicate series {key}"
        out[current]["samples"][key] = float("inf") if value == "+Inf" else float(value)
    return out


def value_of(parsed, name, sample=None, **labels):
    want = tuple(sorted((k, str(v)) for k, v in labels.items()))
    for (sname, lab), val in parsed[name]["samples"].items():
        if sname == (sample or name) and lab == want:
            return val
    return None


@contextmanager
def capture_logs(level=logging.INFO, fmt="json", burst=10_000, target=None):
    """Attach a handler with the production filter chain to the root logger (or `target`, which
    then stops propagating); yield the stream."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(obs.JsonFormatter() if fmt == "json" else obs.TextFormatter())
    handler.addFilter(obs.ContextFilter())
    handler.addFilter(obs.RateLimitFilter(burst=burst, access_burst=burst))
    handler.addFilter(obs.RedactionFilter())
    root = logging.getLogger(target) if target else logging.getLogger()
    old_level, old_prop = root.level, root.propagate
    root.addHandler(handler)
    root.setLevel(level)
    if target:
        root.propagate = False
    try:
        yield stream
    finally:
        root.removeHandler(handler)
        root.setLevel(old_level)
        root.propagate = old_prop


def loopback(app):
    """Wrap an ASGI app so TestClient requests look like they come from 127.0.0.1."""
    async def wrapped(scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            scope = dict(scope, client=("127.0.0.1", 50000))
        await app(scope, receive, send)
    return wrapped
