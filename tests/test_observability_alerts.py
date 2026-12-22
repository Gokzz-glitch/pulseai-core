"""A12: alert rules parse, use only metrics/labels the backend really exports, and link to real runbook sections."""
import re
from pathlib import Path

import pytest

import main  # noqa: F401  (installs the collectors that /metrics renders)
import observability as obs

yaml = pytest.importorskip("yaml")
ROOT = Path(__file__).resolve().parent.parent
RULES = yaml.safe_load((ROOT / "deploy" / "alerts" / "prometheus-rules.yml").read_text())
RUNBOOK = (ROOT / "docs" / "ops" / "runbook.md").read_text()
PROMQL_WORDS = {"rate", "increase", "sum", "by", "on", "and", "or", "clamp_min", "histogram_quantile", "le"}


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
            assert tok in known or tok in PROMQL_WORDS, f"{r['alert']}: unknown identifier {tok}"


def test_reason_and_source_label_values_exist_in_the_backend():
    allowed_reasons = set(obs.REJECT_REASONS)
    for r in _rules():
        for m in re.finditer(r'reason(=|!=)"([^"]+)"', r["expr"]):
            assert m.group(2) in allowed_reasons, f"{r['alert']}: reason {m.group(2)}"
        for m in re.finditer(r'source="([^"]+)"', r["expr"]):
            assert m.group(1) in obs._SOURCES


def test_runbook_links_resolve_and_runbook_has_ten_sections():
    slugs = _slugs()
    for r in _rules():
        assert r["annotations"]["runbook"].split("#", 1)[1] in slugs, r["alert"]
    assert len(re.findall(r"^## \d+\. ", RUNBOOK, flags=re.M)) >= 10
