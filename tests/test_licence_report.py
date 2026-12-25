"""The licence check of the images we ship: what it must refuse, and that no exception outlives its package."""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(ROOT / "scripts"))  # last: a script there shares its name with a backend module
import licence_report  # noqa: E402

MIT = "Permission is hereby granted, free of charge, to any person obtaining a copy of this software"
BSD2 = "Redistribution and use in source and binary forms ... 2. Redistributions in binary form must reproduce"
BSD3 = BSD2 + " ... 3. Neither the name of X may be\n// used to endorse or promote products"
APACHE = "                Apache License\n          Version 2.0, January 2004"
MPL = ("Mozilla Public License, version 2.0\n\n1.12. \"Secondary License\"\n\n     means either the GNU General Public License, "
       "Version 2.0, the GNU Lesser\n     General Public License, Version 2.1, the GNU Affero General Public License,\n"
       "     Version 3.0, or any later versions of those licenses.\n")


def _package(name, *licences, kind="python", files=()):
    return {"name": name, "version": "1", "type": kind, "licenses": [{"value": v, "spdxExpression": v} for v in licences],
            "metadata": {"files": [{"path": p} for p in files]}}


def _run(*packages, image="pulseai-frontend", texts=Path("/nowhere")):
    return licence_report.report(image, {"artifacts": list(packages)}, texts)


def _go(tmp_path, texts, *modules, image="pulseai-frontend"):
    """An image with one Go program made of <modules>, and <texts> as {path: content} in its licence folder."""
    for path, content in texts.items():
        target = tmp_path / "program" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return _run(*(_package(name, kind="go-module") for name in modules), image=image, texts=tmp_path)


@pytest.mark.parametrize("kind,licence,passes", [
    ("python", "MIT", True),
    ("python", "MIT OR GPL-3.0-only", True),            # the choice is ours
    ("python", "MIT AND LGPL-3.0-or-later", False),
    ("python", "Eclipse Public License v2.0 / Eclipse Distribution License v1.0", True),       # paho-mqtt 1.6.1
    ("python", "EPL-2.0", False),
    ("python", "GPL-2.0-only", False),
    ("python", "MPL-2.0", False),                       # only with a named exception
    ("python", "Some licence of my own", False),
    ("python", "(MIT OR GPL-2.0-only) AND GPL-2.0-only", False),
    ("deb", "GPL-2.0-only", True),
    ("apk", "AGPL-3.0-or-later", False),
    ("deb", "CC-BY-NC-4.0", False),
    ("apk", "SSPL-1.0", False),
    ("npm", "MIT", False),                              # a kind that no image has had so far
])
def test_each_kind_of_package_has_its_rule(kind, licence, passes):
    lines, _, ok = _run(_package("thing", licence, kind=kind))
    assert ok is passes
    assert any("thing" in line for line in lines) is not passes


@pytest.mark.parametrize("kind", ["python", "deb", "apk", "binary", "go-module"])
def test_a_package_without_a_licence_fails(kind):
    assert not _run(_package("thing", kind=kind))[2]
    assert not _run(_package("thing", "sha256:abc", kind=kind))[2]      # syft could not name the text
    assert _run(_package("libgcc-s1", "sha256:abc", kind="deb"))[2]


def test_one_bad_licence_among_good_ones_is_enough():
    assert not _run(_package("a", "MIT"), _package("b", "MIT", "GPL-3.0-only"))[2]


def test_an_empty_list_is_not_a_pass():
    lines, _, ok = _run()
    assert not ok and "nothing was checked" in lines[1]


@pytest.mark.parametrize("text,licence", [
    (MIT, "MIT"), (BSD2, "BSD-2-Clause"), (BSD3, "BSD-3-Clause"), (APACHE, "Apache-2.0"), (MPL, "MPL-2.0"),
    ("Permission to use, copy, modify, and/or distribute this software for any", "ISC"),
    (APACHE + "\n---\n" + MIT, "Apache-2.0 AND MIT"),
    ("GNU LESSER GENERAL PUBLIC LICENSE\n Version 3", "LGPL"),
    ("GNU AFFERO GENERAL PUBLIC LICENSE", "AGPL"),
    (MPL + "Files in x/ are under the GNU General Public License.", "MPL-2.0 AND GPL"),
    ("\"Commons Clause\" License Condition v1.0\n" + APACHE, "Apache-2.0 AND Commons-Clause"),
    ("All rights reserved.", ""),
])
def test_a_text_is_recognised_by_its_wording(text, licence):
    assert licence_report.recognise(text) == licence


def test_a_go_module_is_judged_by_its_texts(tmp_path):
    texts = {"example.org/a/LICENSE": MIT, "example.org/a/NOTICE": "Thanks to everybody", "std/LICENSE": BSD3}
    lines, full, ok = _go(tmp_path, texts, "example.org/a", "stdlib")
    assert ok, lines
    assert "go-module example.org/a 1: MIT" in full and "go-module stdlib 1: BSD-3-Clause" in full


@pytest.mark.parametrize("texts,message", [
    ({}, "example.org/a (go-module) has no licence that can be read"),
    ({"example.org/a/NOTICE": MIT}, "example.org/a (go-module) has no licence that can be read"),
    ({"example.org/ab/LICENSE": MIT}, "example.org/a (go-module) has no licence that can be read"),
    ({"example.org/a/LICENSE": "GNU GENERAL PUBLIC LICENSE"}, "example.org/a: GPL"),
    ({"example.org/a/LICENSE": MIT, "example.org/a/internal/b/LICENSE": "GNU LESSER GENERAL"}, "example.org/a: LGPL; MIT"),
    ({"example.org/a/LICENSE": "Ask me first."}, "a text nobody has read: program/example.org/a/LICENSE"),
    ({"example.org/a/LICENSE": MPL}, "example.org/a: MPL-2.0"),
])
def test_a_go_module_that_must_not_pass(tmp_path, texts, message):
    lines, _, ok = _go(tmp_path, texts, "example.org/a")
    assert not ok and any(message in line for line in lines), lines


def test_a_module_below_another_keeps_its_own_licence(tmp_path):
    lines, full, ok = _go(tmp_path, {"example.org/a/LICENSE": APACHE, "example.org/a/v2/LICENSE": "GNU GENERAL PUBLIC"},
                          "example.org/a", "example.org/a/v2")
    assert not ok and "go-module example.org/a 1: Apache-2.0" in full and "  NOT ALLOWED  example.org/a/v2: GPL" in lines


def test_a_library_inside_a_wheel_must_be_known():
    blas = "scipy.libs/libopenblasp-r0-01191904.3.27.so"
    lines, full, ok = _run(_package("scipy", "BSD-3-Clause", files=[blas, "scipy/lib.so"]))
    assert ok and "library   openblasp (inside scipy): BSD-3-Clause" in full
    lines, _, ok = _run(_package("wheel", "MIT", files=["wheel.libs/libx264-0a1b2c3d.so.164"]))
    assert not ok and any("x264, a library inside wheel" in line for line in lines)


def test_an_exception_counts_in_one_image_and_ends_with_its_package(tmp_path):
    certifi = _package("certifi", "MPL-2.0")
    assert _run(certifi, image="pulseai-build-42-backend")[2]
    assert not _run(certifi, image="pulseai-frontend")[2]
    lines, _, ok = _run(_package("a", "MIT"), image="pulseai-backend")
    assert not ok and any("certifi is no longer needed" in line for line in lines)
    assert _run(_package("certifi", "MPL-2.0", "BSD-3-Clause"), image="pulseai-backend")[2]
    # It is for the MPL only: the same package under another licence is a new question.
    assert not _run(_package("certifi", "GPL-3.0-only"), image="pulseai-backend")[2]
    assert not _run(_package("certifi", "MPL-2.0", "GPL-3.0-only"), image="pulseai-backend")[2]


def test_the_broker_must_bring_the_texts_of_mosquitto(tmp_path):
    system = _package("musl", "MIT", kind="apk")
    lines, _, ok = _run(system, image="pulseai-broker", texts=tmp_path)
    assert not ok and any("mosquitto: its licence texts are not in the image" in line for line in lines)
    (tmp_path / "mosquitto").mkdir()
    (tmp_path / "mosquitto" / "edl-v10").write_text(BSD3, encoding="utf-8")
    _, full, ok = _run(system, image="pulseai-broker", texts=tmp_path)
    assert ok and "program   mosquitto: EPL-2.0 OR BSD-3-Clause" in full


def test_the_list_is_written_and_the_exit_code_says_the_verdict(tmp_path, capsys):
    source, target = tmp_path / "sbom.json", tmp_path / "list.txt"
    source.write_text(json.dumps({"artifacts": [_package("a", "MIT"), _package("b", "GPL-3.0-only")]}), encoding="utf-8")
    assert licence_report.main(["pulseai-frontend", str(source), str(tmp_path), str(target)]) == 1
    assert target.read_text(encoding="utf-8").splitlines() == ["python    a 1: MIT", "python    b 1: GPL-3.0-only"]
    assert capsys.readouterr().out.startswith("FAIL  pulseai-frontend")


def test_no_library_in_the_table_is_gpl_without_an_exception():
    for table in (licence_report.BUNDLED, licence_report.KNOWN):
        assert not [n for n, v in table.items() if re.match("GPL", v) and "WITH" not in v and n != "debian-archive-keyring"]


def test_every_shipped_image_goes_through_the_check():
    scan = (ROOT / "scripts/scan_images.sh").read_text(encoding="utf-8")
    assert 'scripts/licence_report.py "$name" "$work/sbom.json" "$work/licenses" "$out/$name.licences.txt" || failed=1' in scan


def test_both_go_images_collect_their_texts_the_same_way():
    """Each image has its own build folder, so the script is there twice."""
    caddy, monitoring = (ROOT / "deploy" / part / "program/licences.sh" for part in ("caddy", "monitoring"))
    assert caddy.read_bytes() == monitoring.read_bytes()
    assert "sh licences.sh /licences" in (ROOT / "deploy/caddy/Dockerfile").read_text(encoding="utf-8")
    assert 'licences.sh" "/out/usr/share/licenses/$name"' in (caddy.parents[2] / "monitoring/program/build.sh").read_text(encoding="utf-8")


@pytest.mark.skipif(not shutil.which("sh") or sys.platform == "win32", reason="needs a POSIX shell")
def test_the_collector_stops_at_a_module_without_a_text(tmp_path):
    """With a stand-in for `go`: a module with texts at its top and in a package's folder, and one without any."""
    good, bad = tmp_path / "mod/good@v1", tmp_path / "mod/bad@v1"
    for path in (good / "LICENSE", good / "NOTICE.md", good / "deep/er/COPYING", good / "unused/LICENSE", tmp_path / "goroot/LICENSE",
                 bad / "README"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(path.name, encoding="utf-8")
    go = tmp_path / "bin/go"
    go.parent.mkdir()
    go.write_text(f'#!/bin/sh\n[ "$1" = env ] && echo "{tmp_path}/goroot" || cat "{tmp_path}/list"\n', encoding="utf-8")
    go.chmod(0o755)

    def collect(*lines):
        (tmp_path / "list").write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
        shutil.rmtree(tmp_path / "out", ignore_errors=True)
        done = subprocess.run(["sh", ROOT / "deploy/caddy/program/licences.sh", tmp_path / "out", "", "."], text=True,
                              capture_output=True, env={"PATH": f"{go.parent}:/usr/bin:/bin"}, check=False)
        return done, sorted(str(p.relative_to(tmp_path / "out")) for p in (tmp_path / "out").rglob("*") if p.is_file())

    done, files = collect(f"x.org/good {good} {good}/deep/er", f"x.org/good {good} {good}")
    assert done.returncode == 0, done.stderr
    assert files == ["std/LICENSE", "x.org/good/LICENSE", "x.org/good/NOTICE.md", "x.org/good/deep/er/COPYING"]
    done, _ = collect(f"x.org/good {good} {good}", f"x.org/bad {bad} {bad}")
    assert done.returncode == 1 and "x.org/bad has no licence text" in done.stdout
