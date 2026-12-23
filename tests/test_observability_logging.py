"""A12: JSON logging, redaction with hostile inputs, bounded volume."""
import io
import json
import logging
import re
import time

import pytest

import observability as obs
from obs_helpers import capture_logs

TOKEN = "eyJzdWIiOiJ1c2VyIiwicm9sZSI6ImFkbWluIn0.AbCdEfGhIjKlMnOpQrStUvWxYz0123456789abcdefGH"
HEXKEY = "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"
ADC = ",".join(str(2000 + i) for i in range(40))

HOSTILE = [  # (log text, the secret that must not survive)
    ("Authorization: Bearer SECRETBEARER123456", "SECRETBEARER123456"),
    ("authorization=Basic dXNlcjpwYXNzd29yZDEyMw==", "dXNlcjpwYXNzd29yZDEyMw"),
    ("x-api-key: sk_live_ABCDEFGH12345678", "sk_live_ABCDEFGH12345678"),
    ("X_API_KEY=ENVSTYLESECRET99", "ENVSTYLESECRET99"),
    ("GET /ws?api_key=TOPSECRETKEY&x=1 HTTP/1.1", "TOPSECRETKEY"),
    ("GET /api/ecg?x=1&token=QUERYTOKEN777 HTTP/1.1", "QUERYTOKEN777"),
    ('{"password": "hunter2hunter2", "user": "u"}', "hunter2hunter2"),
    ("access_token='quoted secret value'", "quoted secret value"),
    ('"refresh_token":"RT-abcdef0123456789"', "RT-abcdef0123456789"),
    ("cookie: session=ABCSESSION123", "ABCSESSION123"),
    (f"got token {TOKEN} from client", TOKEN),
    (f"key {HEXKEY} loaded", HEXKEY),
    (f"frame v2|device-01|1|7|99|250|40|{ADC}", "2020,2021,2022"),
    (f"adc batch [{ADC}]", "2020,2021"),
    ("ecg_window=[1.5, 2.5, 3.5, 4.5, 5.5, 6.5, 7.5, 8.5, 9.5]", "9.5"),
    ('{"age": 54, "name": "Alice Kumar", "label": "Mrs-Rao-ward-3"}', "Alice Kumar"),
    ("age_years=71", "71"),
    ("patient label: Mrs-Rao-ward-3", "Mrs-Rao-ward-3"),
    ("Patient registered: P-123 \u2014 Alice Kumar, age 54", "Alice Kumar"),
    ("patient_name=Alice", "Alice"),
    ("subject was aged 67 at intake", "67"),
    ("a 72 years old man", "72 years"),
    ("device mac=7ee913e7cc38bfa9124787d48dfa60ab", "7ee913e7cc38bfa9124787d48dfa60ab"),
]


@pytest.mark.parametrize("text,secret", HOSTILE)
def test_scrub_text_removes_secret(text, secret):
    out = obs.scrub_text(text)
    assert secret not in out, out
    assert obs.scrub_text(out) == out  # idempotent: scrubbing twice changes nothing


@pytest.mark.parametrize("text,secret", HOSTILE)
def test_secret_never_reaches_the_log_stream(text, secret):
    log = logging.getLogger("test.a12.hostile")
    with capture_logs() as stream:
        log.info(text)
        log.info("as arg: %s", text)
        log.warning("extra", extra={"detail": text})
        try:
            raise ValueError(text)
        except ValueError:
            log.exception("failed")
    # A clock reading such as 39.717 contains "71". Take out each line's own timestamp, and nothing else.
    logged, lines = re.subn(r'^\{"ts":"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}\+00:00"', "{", stream.getvalue(), flags=re.M)
    assert lines == 4
    assert secret not in logged


def test_structured_extras_are_redacted_by_key_and_by_value():
    log = logging.getLogger("test.a12.extras")
    with capture_logs() as stream:
        log.info("evt", extra={
            "ecg_window": [1.0] * 500, "token": "TOK1234567", "label": "Bob", "age_years": 54,
            "headers": {"authorization": "Bearer H1234567"}, "adc": list(range(300)),
            "nested": {"patient_id": "P1", "ok": 1}, "category": "POSSIBLE_AF", "n": 5,
            "blob": b"\x00\x01" * 100, "obj": object(), "samples_seen": list(range(20)),
        })
    row = json.loads(stream.getvalue().strip())
    assert row["ecg_window"] == row["token"] == row["label"] == row["age_years"] == "[REDACTED]"
    assert row["headers"] == row["adc"] == "[REDACTED]"
    assert row["nested"] == {"patient_id": "[REDACTED]", "ok": 1}
    assert row["category"] == "POSSIBLE_AF" and row["n"] == 5  # harmless fields survive
    assert row["blob"].startswith("<bytes len=") and row["obj"] == "<object>"
    assert row["samples_seen"].startswith("<list len=20")  # long numeric lists are never logged
    assert "TOK1234567" not in stream.getvalue() and "H1234567" not in stream.getvalue()


def test_every_line_is_one_json_object_even_with_newline_injection():
    log = logging.getLogger("test.a12.inject")
    with capture_logs() as stream:
        log.info('first\n{"level":"CRITICAL","msg":"forged"}\r\nsecond \u2603 \x00')
        log.info("plain")
    lines = stream.getvalue().splitlines()
    assert len(lines) == 2
    first = json.loads(lines[0])
    assert first["level"] == "INFO" and "forged" in first["msg"]  # content kept, but inside one value
    assert {"ts", "level", "logger", "msg"} <= set(first)


def test_text_format_escapes_newlines():
    log = logging.getLogger("test.a12.text")
    with capture_logs(fmt="text") as stream:
        log.info("one\nFORGED LINE\r\nthree token=SECRETXYZ789")
    out = stream.getvalue()
    assert out.count("\n") == 1 and "SECRETXYZ789" not in out and "\\n" in out


def test_bad_format_arguments_do_not_raise():
    log = logging.getLogger("test.a12.badargs")
    with capture_logs(target="test.a12.badargs") as stream:  # pytest's own handler would re-raise
        log.info("%d items", "not-a-number")
        log.info("ok")
    assert "ok" in stream.getvalue()


def test_huge_message_is_truncated():
    log = logging.getLogger("test.a12.huge")
    with capture_logs() as stream:
        log.info("x" * 500_000)
    row = json.loads(stream.getvalue())
    assert len(row["msg"]) < obs.MAX_MESSAGE_CHARS + 50 and row["msg"].endswith("[truncated]")


@pytest.mark.parametrize("payload", ["a-" * 4000, "1" * 8000, "1," * 4000, "[" * 4000, "A1" * 4000 + "." + "B2" * 4000,
                                     "a." * 4000, "ab " * 2600, " " * 8000])
def test_redaction_has_no_quadratic_regex_blowup(payload):
    t0 = time.perf_counter()
    obs.scrub_text(payload)
    assert time.perf_counter() - t0 < 0.25


def test_exception_traceback_is_scrubbed_and_bounded():
    log = logging.getLogger("test.a12.exc")
    with capture_logs() as stream:
        try:
            float("Bearer ABCDEFGHIJKLMNOP")
        except ValueError:
            log.exception("boom")
    row = json.loads(stream.getvalue())
    assert "ABCDEFGHIJKLMNOP" not in row["exc"] and "ValueError" in row["exc"]
    assert len(row["exc"]) <= obs.MAX_TRACE_CHARS + 50


# --- volume bounds -----------------------------------------------------------------

def _record(msg="m", name="t", level=logging.INFO, **extra):
    r = logging.LogRecord(name, level, __file__, 1, msg, (), None)
    r.__dict__.update(extra)
    return r


def test_rate_limit_caps_a_repeating_message_and_reports_suppression():
    now = [0.0]
    f = obs.RateLimitFilter(burst=5, window_s=10.0, clock=lambda: now[0])
    allowed = sum(f.filter(_record("same")) for _ in range(100))
    assert allowed == 5 and f.suppressed_total == 95
    now[0] = 11.0
    nxt = _record("same")
    assert f.filter(nxt) and nxt.suppressed_before == 95  # the gap is visible, not silent


def test_rate_limit_caps_a_stream_of_ever_changing_messages():
    f = obs.RateLimitFilter(burst=5, window_s=10.0, clock=lambda: 0.0)
    allowed = sum(f.filter(_record(f"sample value {i}")) for i in range(5000))
    assert allowed <= 50  # burst * 10 per logger+level, however the text varies


def test_rate_limit_state_is_bounded():
    f = obs.RateLimitFilter(burst=1, max_keys=100, clock=lambda: 0.0)
    for i in range(10_000):
        f.filter(_record(f"unique {i}", name=f"lg{i}"))
    assert len(f._state) <= 100


def test_access_logger_has_its_own_budget_per_status_class():
    f = obs.RateLimitFilter(burst=1, access_burst=3, window_s=10.0, clock=lambda: 0.0)
    ok = sum(f.filter(_record("GET /a 200", name="pulseai.access", status=200)) for _ in range(10))
    err = sum(f.filter(_record("GET /a 500", name="pulseai.access", status=500)) for _ in range(10))
    assert ok == 3 and err == 3  # a flood of 200s cannot hide the 5xx lines


def test_no_per_sample_logging_in_the_hot_path(caplog):
    import main
    caplog.set_level(logging.DEBUG)
    caplog.clear()  # drop import-time records
    for v in (0.1, 0.2, 0.3):
        main.on_raw_sample(v)
    assert not [r for r in caplog.records if r.name in ("main", "ingestion")]


# --- configure_logging ---------------------------------------------------------------

@pytest.fixture
def restore_logging():
    root = logging.getLogger()
    saved = (list(root.handlers), root.level)
    quiet = {n: logging.getLogger(n).level for n in obs._QUIET_LIBS}
    yield
    root.handlers[:] = saved[0]
    root.setLevel(saved[1])
    for n, lvl in quiet.items():
        logging.getLogger(n).setLevel(lvl)


def test_configure_logging_is_idempotent_and_tags_one_handler(restore_logging):
    obs.configure_logging(stream=io.StringIO())
    h = obs.configure_logging(stream=io.StringIO())
    tagged = [x for x in logging.getLogger().handlers if getattr(x, obs._HANDLER_TAG, False)]
    assert tagged == [h]
    assert [type(f).__name__ for f in h.filters] == ["ContextFilter", "RateLimitFilter", "RedactionFilter"]


def test_configure_logging_reads_env_and_survives_bad_values(restore_logging, monkeypatch):
    s = io.StringIO()
    monkeypatch.setenv("PULSEAI_LOG_LEVEL", "WARNING")
    monkeypatch.setenv("PULSEAI_LOG_FORMAT", "text")
    h = obs.configure_logging(stream=s)
    assert logging.getLogger().level == logging.WARNING and isinstance(h.formatter, obs.TextFormatter)
    monkeypatch.setenv("PULSEAI_LOG_LEVEL", "LOUD")
    monkeypatch.setenv("PULSEAI_LOG_FORMAT", "xml")
    h = obs.configure_logging(stream=s)
    assert logging.getLogger().level == logging.INFO and isinstance(h.formatter, obs.JsonFormatter)
    assert "not a level name" in s.getvalue()


def test_uvicorn_access_lines_with_secrets_are_scrubbed(restore_logging):
    s = io.StringIO()
    obs.configure_logging(stream=s, level="INFO")
    uv = logging.getLogger("uvicorn.access")
    uv.setLevel(logging.INFO)  # simulate someone raising it: the filter must still protect
    uv.info('%s - "%s %s HTTP/%s" %d', "10.0.0.1:5000", "GET", "/ws?api_key=UVICORNSECRET", "1.1", 101)
    assert "UVICORNSECRET" not in s.getvalue() and "/ws" in s.getvalue()


def test_chatty_libraries_are_held_at_warning_even_at_debug(restore_logging):
    s = io.StringIO()
    obs.configure_logging(stream=s, level="DEBUG")
    logging.getLogger("paho.mqtt.client").debug("Received PUBLISH payload 2048,2051")
    assert "PUBLISH" not in s.getvalue()
