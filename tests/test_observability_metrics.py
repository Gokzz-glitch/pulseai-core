"""A12: /metrics format, access control, domain counters, scrape cost."""
import time

import pytest
from fastapi.testclient import TestClient

import main
import observability as obs
import rhythm
from audit_log import AuditLogger
from ecg_synth import strip
from obs_helpers import loopback, parse_prom, value_of

local = TestClient(loopback(main.app))      # looks like 127.0.0.1
remote = TestClient(main.app)               # TestClient peer is "testclient": not loopback


def scrape(client=local, **kw):
    r = client.get("/metrics", **kw)
    assert r.status_code == 200, r.text
    return parse_prom(r.text)


def predict(samples, **extra):
    return local.post("/api/predict", json={"ecg_window": [float(v) for v in samples], **extra})


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ("PULSEAI_METRICS_PUBLIC", "PULSEAI_METRICS_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    obs.set_admin_checker(None)
    yield
    obs.set_admin_checker(None)


@pytest.fixture
def own_audit(tmp_path, monkeypatch):
    audit = obs.instrument_audit(AuditLogger(str(tmp_path / "audit.log")))
    monkeypatch.setattr(main.state, "audit_logger", audit)
    monkeypatch.setattr(obs, "AUDIT_CACHE", obs.AuditChainCache())
    return audit


def test_exposition_format_parses_and_has_every_required_metric():
    p = scrape()
    required = {
        "http_requests_total": "counter", "http_request_duration_seconds": "histogram",
        "analysis_total": "counter", "analysis_duration_seconds": "histogram", "ws_clients": "gauge",
        "mqtt_connected": "gauge", "seconds_since_last_sample": "gauge", "strips_rejected_total": "counter",
        "audit_chain_ok": "gauge", "build_info": "gauge", "ready": "gauge", "leads_off_events_total": "counter",
        "audit_append_failures_total": "counter",
    }
    for name, kind in required.items():
        assert name in p and p[name]["type"] == kind, name
        assert p[name]["help"]
    info = [lab for (_, lab) in p["build_info"]["samples"]][0]
    assert dict(info)["algorithm_version"].startswith("pulseai-rhythm-")


def test_histograms_are_consistent():
    predict(strip(hr=72))
    p = scrape()
    for name in ("http_request_duration_seconds", "analysis_duration_seconds"):
        series = {}
        for (sample, lab), v in p[name]["samples"].items():
            series.setdefault(tuple(kv for kv in lab if kv[0] != "le"), {})[(sample, dict(lab).get("le"))] = v
        assert series
        for s in series.values():
            buckets = [(float(le), v) for (smp, le), v in s.items() if smp.endswith("_bucket") and le != "+Inf"]
            buckets.sort()
            counts = [v for _, v in buckets]
            assert counts == sorted(counts)  # cumulative buckets never decrease
            inf = s[(name + "_bucket", "+Inf")]
            assert inf == s[(name + "_count", None)] and inf >= (counts[-1] if counts else 0)
            assert s[(name + "_sum", None)] >= 0


def test_label_values_are_escaped():
    c = obs.Counter("t_esc_total", "x", ("v",))
    c.inc(v='a"b\\c\nd')
    parsed = parse_prom("\n".join(c.render()) + "\n")
    ((_, lab),) = parsed["t_esc_total"]["samples"]
    assert dict(lab)["v"] == 'a\\"b\\\\c\\nd'
    assert "\n" not in "".join(c.render())[len("# HELP"):].split("t_esc_total{")[1].split("}")[0]


# --- access control ----------------------------------------------------------------

def test_metrics_open_to_direct_loopback_only_by_default():
    assert local.get("/metrics").status_code == 200
    r = remote.get("/metrics")
    assert r.status_code == 403 and "metrics" in r.json()["detail"]


@pytest.mark.parametrize("header", ["X-Forwarded-For", "X-Real-IP", "Forwarded", "Via", "X-Forwarded-Host"])
def test_a_reverse_proxy_on_the_same_host_does_not_unlock_metrics(header):
    assert local.get("/metrics", headers={header: "203.0.113.9"}).status_code == 403


def test_public_flag_token_and_admin_hook(monkeypatch):
    monkeypatch.setenv("PULSEAI_METRICS_PUBLIC", "1")
    assert remote.get("/metrics").status_code == 200
    monkeypatch.delenv("PULSEAI_METRICS_PUBLIC")
    assert remote.get("/metrics").status_code == 403

    monkeypatch.setenv("PULSEAI_METRICS_TOKEN", "scrape-token-0123456789")
    assert remote.get("/metrics", headers={"Authorization": "Bearer scrape-token-0123456789"}).status_code == 200
    assert remote.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 403
    assert remote.get("/metrics", headers={"Authorization": "scrape-token-0123456789"}).status_code == 403
    monkeypatch.delenv("PULSEAI_METRICS_TOKEN")
    assert remote.get("/metrics", headers={"Authorization": "Bearer scrape-token-0123456789"}).status_code == 403

    obs.set_admin_checker(lambda req: req.headers.get("x-test-role") == "admin")
    assert remote.get("/metrics", headers={"x-test-role": "admin"}).status_code == 200
    assert remote.get("/metrics", headers={"x-test-role": "viewer"}).status_code == 403
    obs.set_admin_checker(lambda req: 1 / 0)  # a crashing hook must fail closed
    assert remote.get("/metrics").status_code == 403


def test_metrics_output_contains_no_identifiers():
    predict(strip(hr=72), patient_id="PID-SENTINEL-9")
    text = local.get("/metrics").text
    assert "PID-SENTINEL-9" not in text and "testclient" not in text


# --- domain counters ----------------------------------------------------------------

def test_analysis_and_rejection_counters_follow_predict_calls():
    p0 = scrape()
    ok0 = value_of(p0, "analysis_total", category="REGULAR_NO_AF")
    poor0 = value_of(p0, "analysis_total", category="POOR_RECORDING")
    short0 = value_of(p0, "strips_rejected_total", reason="too_short")
    bad0 = value_of(p0, "strips_rejected_total", reason="invalid_input")
    big0 = value_of(p0, "strips_rejected_total", reason="too_long")
    cnt0 = value_of(p0, "analysis_duration_seconds", "analysis_duration_seconds_count")

    assert predict(strip(hr=72)).json()["category"] == "REGULAR_NO_AF"
    assert predict(strip(seconds=3)).json()["category"] == "POOR_RECORDING"
    assert local.post("/api/predict", json={"ecg_window": [0.0] * 5}).status_code == 400
    assert local.post("/api/predict", json={"ecg_window": [0.0] * (121 * 250), "fs": 250}).status_code == 413

    p1 = scrape()
    assert value_of(p1, "analysis_total", category="REGULAR_NO_AF") == ok0 + 1
    assert value_of(p1, "analysis_total", category="POOR_RECORDING") == poor0 + 1
    assert value_of(p1, "strips_rejected_total", reason="too_short") == short0 + 1
    assert value_of(p1, "strips_rejected_total", reason="invalid_input") == bad0 + 1
    assert value_of(p1, "strips_rejected_total", reason="too_long") == big0 + 1
    assert value_of(p1, "analysis_duration_seconds", "analysis_duration_seconds_count") == cnt0 + 2
    # the first scrape already shows every category and reason at 0, so rate() sees the first event
    for c in ("POSSIBLE_AF", "INCONCLUSIVE", "not_analysed"):
        assert value_of(p0, "analysis_total", category=c) is not None
    assert value_of(p1, "http_requests_total", route="/api/predict", method="POST", status="413") >= 1


@pytest.mark.parametrize("text,label", [
    ("leads_off_reported_by_device", "leads_off"), ("strip_shorter_than_10s", "too_short"),
    ("non_finite_samples", "non_finite"), ("flat_signal", "flat_signal"), ("amplifier_saturated", "saturated"),
    ("too_few_beats_detected", "too_few_beats"), ("noise_or_artefact", "noisy"),
    ("timing gap of 140 ms in strip", "timing_gap"), ("missing_batches=3", "timing_gap"),
    ("something new and unexpected", "other"), (None, "other"),
])
def test_reject_reason_labels_stay_in_a_closed_set(text, label):
    assert obs.normalise_reject_reason(text) == label and label in obs.REJECT_REASONS


def test_category_labels_are_closed():
    assert obs.category_label({"category": "POSSIBLE_AF"}) == "POSSIBLE_AF"
    assert obs.category_label({"status": "not_analysed", "reason": "population_not_evaluated"}) == "not_analysed"
    assert obs.category_label({"category": "VENTRICULAR_TACHYCARDIA"}) == "other"  # never a new label value
    assert obs.category_label(None) == "other"


def test_analysis_errors_are_counted_and_reraised():
    def broken(*a, **k):
        raise ValueError("bad strip")
    before = obs.ANALYSIS_ERRORS.value()
    with pytest.raises(ValueError):
        obs.instrument_analysis(broken)([1], "p")
    assert obs.ANALYSIS_ERRORS.value() == before + 1


def test_a_crash_that_the_input_guard_catches_is_counted_as_an_analysis_error(monkeypatch):
    """The user sees "record again"; without the counter nobody learns that the analysis is broken."""
    def broken(*a, **k):
        raise RuntimeError("simulated numerical failure")
    monkeypatch.setattr(rhythm, "analyze_strip", broken)
    before = obs.ANALYSIS_ERRORS.value()
    body = predict(strip(hr=72, seconds=30, seed=1)).json()
    assert body["category"] == "POOR_RECORDING" and body["reason"] == "analysis_error"
    assert obs.ANALYSIS_ERRORS.value() == before + 1


def test_leads_off_transitions_and_sample_clock():
    main.on_status_change(True)
    before = obs.LEADS_OFF_EVENTS.value()
    main.on_status_change(False)
    main.on_status_change(False)  # repeated reports are not new events
    assert obs.LEADS_OFF_EVENTS.value() == before + 1
    assert value_of(scrape(), "leads_off") == 1
    main.on_status_change(True)
    assert value_of(scrape(), "leads_off") == 0
    main.on_raw_sample(0.5)
    assert value_of(scrape(), "seconds_since_last_sample") < 2.0


def test_ws_clients_and_mqtt_gauges(monkeypatch):
    monkeypatch.setattr(main.manager, "active_connections", [object(), object(), object()])
    assert value_of(scrape(), "ws_clients") == 3
    assert value_of(scrape(), "ws_clients_max") == main.manager.max_clients == 20

    class FakeClient:
        def __init__(self, up):
            self.up = up

        def is_connected(self):
            return self.up
    monkeypatch.setattr(main.ingestor, "_mqtt_client", FakeClient(True))
    assert value_of(scrape(), "mqtt_connected") == 1
    monkeypatch.setattr(main.ingestor, "_mqtt_client", FakeClient(False))
    assert value_of(scrape(), "mqtt_connected") == 0
    monkeypatch.setattr(main.ingestor, "_mqtt_client", None)
    assert value_of(scrape(), "mqtt_connected") == 0


def test_a_failing_collector_does_not_break_the_scrape(monkeypatch):
    monkeypatch.setattr(main.ingestor, "_mqtt_client", object())  # no is_connected(): probe fails -> 0
    assert value_of(scrape(), "mqtt_connected") == 0
    g = obs.GaugeFunc("t_broken", "x", lambda: 1 / 0)
    assert g.render() == []


# --- audit chain -------------------------------------------------------------------

def test_audit_chain_ok_flips_when_the_file_is_tampered(own_audit, monkeypatch):
    monkeypatch.setattr(obs, "AUDIT_VERIFY_BASE_TTL_S", 0.0)
    for i in range(5):
        own_audit.append("evt", {"i": i})
    p = scrape()
    assert value_of(p, "audit_chain_ok") == 1 and value_of(p, "audit_records") == 5
    lines = own_audit.path.read_text().splitlines()
    lines[2] = lines[2].replace('"i": 2', '"i": 9').replace('"i":2', '"i":9')
    own_audit.path.write_text("\n".join(lines) + "\n")
    assert value_of(scrape(), "audit_chain_ok") == 0


def test_audit_check_is_cached_and_scrape_is_cheap(own_audit):
    calls = []
    real = own_audit.verify
    own_audit.verify = lambda: calls.append(1) or real()
    for i in range(300):
        own_audit.append("evt", {"i": i})
    for _ in range(20):
        scrape()
    assert len(calls) == 1  # 20 scrapes, one pass over the log

    n = 100
    t0 = time.perf_counter()
    for _ in range(n):
        obs.REGISTRY.render()
    per_scrape_ms = (time.perf_counter() - t0) / n * 1000
    print(f"\nA12 scrape cost: {per_scrape_ms:.2f} ms per render (300-record audit log, cached)")
    assert per_scrape_ms < 25


def test_audit_append_failure_is_counted_and_reraised(tmp_path):
    audit = obs.instrument_audit(AuditLogger(str(tmp_path / "a.log")))
    audit.append("ok", {})
    audit.path = tmp_path  # a directory: open(..., "a") raises
    before = obs.AUDIT_APPEND_FAILURES.value()
    with pytest.raises(OSError):
        audit.append("lost", {})
    assert obs.AUDIT_APPEND_FAILURES.value() == before + 1
    assert obs.instrument_audit(audit) is audit  # idempotent: no double wrapping
