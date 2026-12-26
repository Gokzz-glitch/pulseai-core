"""A12: alert rules parse, use only metrics/labels the backend really exports, and link to real runbook sections."""
import re
from pathlib import Path

import pytest

import main  # noqa: F401  (installs the collectors that /metrics renders)
import observability as obs

yaml = pytest.importorskip("yaml")
ROOT = Path(__file__).resolve().parent.parent
RULES = yaml.safe_load((ROOT / "deploy" / "alerts" / "prometheus-rules.yml").read_text())
CASES = yaml.safe_load((ROOT / "deploy" / "alerts" / "prometheus-rules.test.yml").read_text())["tests"]
RUNBOOK = (ROOT / "docs" / "ops" / "runbook.md").read_text()
PROMQL_WORDS = {"rate", "increase", "sum", "by", "on", "and", "or", "clamp_min", "histogram_quantile", "le",
                "changes"}
FOREIGN = {"alertmanager_notifications_failed_total"}   # Alertmanager's own metric, scraped next to the backend's


def _rules():
    return [r for g in RULES["groups"] for r in g["rules"]]


def _exported_names():
    names = {"up"}
    for line in obs.REGISTRY.render().splitlines():
        if line.startswith("# TYPE "):
            base, kind = line.split()[2:4]
            names.add(base)
            if kind == "histogram":
                names |= {base + "_bucket", base + "_sum", base + "_count"}
    return names


def _slugs():
    return {re.sub(r"[^a-z0-9 _-]", "", h.lower()).replace(" ", "-")
            for h in re.findall(r"^#{2,3} (.+)$", RUNBOOK, flags=re.M)}


def test_every_rule_has_the_required_fields_and_unique_name():
    rules = _rules()
    assert len(rules) >= 10
    assert len({r["alert"] for r in rules}) == len(rules)
    for r in rules:
        assert r["expr"].strip() and r["labels"]["severity"] in ("page", "ticket")
        assert r["annotations"]["summary"] and r["annotations"]["runbook"].startswith("docs/ops/runbook.md#")


def test_required_alert_topics_are_covered():
    text = " ".join(r["alert"].lower() for r in _rules())
    for topic in ("stale", "gap", "audit", "5xx", "slow"):
        assert topic in text, topic


def test_expressions_only_use_exported_metrics():
    known = _exported_names()
    for r in _rules():
        expr = re.sub(r'"[^"]*"', '""', r["expr"])
        expr = re.sub(r"\{[^}]*\}", "", expr)
        expr = re.sub(r"\[[^\]]*\]", "", expr)
        for tok in re.findall(r"[a-z_][a-z0-9_]*", expr):
            assert tok in known | PROMQL_WORDS | FOREIGN, f"{r['alert']}: unknown identifier {tok}"


def test_reason_and_source_label_values_exist_in_the_backend():
    allowed_reasons = set(obs.REJECT_REASONS)
    for r in _rules():
        for m in re.finditer(r'reason(=|!=|=~|!~)"([^"]+)"', r["expr"]):
            assert set(m.group(2).split("|")) <= allowed_reasons, f"{r['alert']}: reason {m.group(2)}"
        for m in re.finditer(r'source="([^"]+)"', r["expr"]):
            assert m.group(1) in obs._SOURCES


def test_runbook_links_resolve_and_runbook_has_its_sections():
    slugs = _slugs()
    for r in _rules():
        assert r["annotations"]["runbook"].split("#", 1)[1] in slugs, r["alert"]
    assert len(re.findall(r"^## \d+\. ", RUNBOOK, flags=re.M)) >= 10


def test_every_alert_has_a_made_up_case_in_which_it_fires():
    """deploy/alerts/prometheus-rules.test.yml, run by promtool in scripts/compose_smoke.sh. Each check there lists ALL
    alerts that fire at that moment, so the other cases also show that a rule stays silent."""
    assert CASES[0]["name"].startswith("a healthy afternoon") and CASES[0]["promql_expr_test"][0]["exp_samples"] == []
    fires = set()
    for case in CASES:
        for step in case["promql_expr_test"]:
            assert 'sum by (alertname) (ALERTS{alertstate="firing"})' in step["expr"], case["name"]
            fires |= set(re.findall(r'alertname="(\w+)"', " ".join(s["labels"] for s in step["exp_samples"])))
    assert fires == {r["alert"] for r in _rules()}


def test_the_made_up_measurements_have_the_names_that_the_backend_exports():
    known = _exported_names() | FOREIGN
    for case in CASES:
        for series in case["input_series"]:
            name = re.match(r"\w+", series["series"])[0]
            assert name in known, f"{case['name']}: {name}"
