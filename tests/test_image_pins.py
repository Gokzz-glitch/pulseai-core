"""Image pins and the scan verdict: the failure cases are the point, a check that cannot fail is no check."""
import sys
from pathlib import Path

import pytest

sys.path.append(str(Path(__file__).resolve().parents[1] / "scripts"))  # last: a script there shares its name with a backend module
import image_pins  # noqa: E402
import scan_report  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
A, B = "sha256:" + "a" * 64, "sha256:" + "b" * 64


def _tree(root, **files):
    for rel, text in files.items():
        path = root / rel.replace("__", "/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def test_the_repository_pins_every_image():
    assert image_pins.problems(ROOT) == []
    named = {ref.partition("@")[0].partition(":")[0] for _, _, ref in image_pins.references(ROOT)}
    assert named == {"python", "node", "nginx", "golang", "alpine", "eclipse-mosquitto", "anchore/syft", "anchore/grype",
                     "mcr.microsoft.com/playwright/python"}


def test_unpinned_images_are_found_wherever_they_are_named(tmp_path):
    _tree(tmp_path, Dockerfile="FROM --platform=linux/amd64 python:3.12-slim AS build\nFROM debian\n"
                               "COPY --from=busybox:1 /a /b\n")
    (tmp_path / "docker-compose.yml").write_text("name: pulseai\nservices:\n  db: {}\n  x:\n    image: redis\n  y:\n    image: \"nginx:1\"  # web\n")
    (tmp_path / "cloudbuild.yaml").write_text("steps:\n  - id: a\n    name: node:22\n  - name: alpine:3\n")
    _tree(tmp_path, **{"scripts__run.sh": "docker run \\\n  python:3.12-slim python x.py\n",
                       ".github__workflows__ci.yml": "      - run: docker run eclipse-mosquitto:2.0.22\n"})
    found = {(p.split(":")[0], p.split(": ")[1].split(" has")[0]) for p in image_pins.problems(tmp_path)}
    assert found == {("Dockerfile", "python:3.12-slim"), ("Dockerfile", "debian"), ("Dockerfile", "busybox:1"),
                     ("docker-compose.yml", "redis"), ("docker-compose.yml", "nginx:1"),
                     ("cloudbuild.yaml", "node:22"), ("cloudbuild.yaml", "alpine:3"),
                     ("scripts/run.sh", "python:3.12-slim"), (".github/workflows/ci.yml", "eclipse-mosquitto:2.0.22")}


def test_what_we_build_and_comments_need_no_pin(tmp_path):
    _tree(tmp_path, Dockerfile=f"# FROM python:3\nFROM python:3@{A} AS build\nFROM build AS test\nCOPY --from=build /a /b\n"
                               "COPY --from=0 /a /b\n")
    (tmp_path / "cloudbuild.yaml").write_text("steps:\n  - name: gcr.io/cloud-builders/docker\n")
    (tmp_path / "docker-compose.yml").write_text("services:\n  a:\n    image: pulseai-backend:local\n")
    assert image_pins.problems(tmp_path) == []


def test_one_tag_has_one_digest(tmp_path):
    _tree(tmp_path, Dockerfile=f"FROM python:3@{A}\n", x__Dockerfile=f"FROM python:3@{B}\n")
    assert image_pins.problems(tmp_path) == ["x/Dockerfile:1: python:3 is pinned to a second, different digest"]


def test_update_moves_every_reference_and_the_broker_date(tmp_path):
    _tree(tmp_path, Dockerfile=f"FROM python:3@{A} AS b\nFROM python:3\nFROM python:3-slim@{A}\nARG PATCHED_ON=2026-01-01\n")
    changed = image_pins.rewrite(tmp_path, {"python:3": B, "python:3-slim": A}.__getitem__, "2026-12-23")
    assert changed == ["Dockerfile"]
    assert (tmp_path / "Dockerfile").read_text() == (
        f"FROM python:3@{B} AS b\nFROM python:3@{B}\nFROM python:3-slim@{A}\nARG PATCHED_ON=2026-12-23\n")
    assert image_pins.rewrite(tmp_path, {"python:3": B, "python:3-slim": A}.__getitem__, "2026-12-23") == []


def _match(vuln, severity, state, versions=(), name="libssl3"):
    return {"vulnerability": {"id": vuln, "severity": severity, "fix": {"state": state, "versions": list(versions)}},
            "artifact": {"name": name, "version": "1"}}


@pytest.mark.parametrize("severity,state,versions,passes", [
    ("Critical", "fixed", ["2"], False),
    ("High", "fixed", ["2"], False),
    ("High", "wont-fix", [], True),
    ("Critical", "not-fixed", [], True),
    ("Medium", "fixed", ["2"], True),
])
def test_only_what_an_update_would_remove_fails_the_scan(severity, state, versions, passes):
    lines, ok = scan_report.summarize({"matches": [_match("CVE-1", severity, state, versions)]})
    assert ok is passes
    assert any("CVE-1" in line for line in lines) or severity == "Medium"  # never hidden when serious


def test_scan_counts_a_finding_once_per_package():
    m = _match("CVE-1", "High", "fixed", ["2"])
    lines, _ = scan_report.summarize({"matches": [m, m, _match("CVE-1", "High", "fixed", ["2"], name="libcrypto3")]})
    assert lines[0] == "  high 2 (2 with a fix)"
