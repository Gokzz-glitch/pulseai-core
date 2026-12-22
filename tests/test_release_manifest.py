"""GAP-10: the release manifest ties the algorithm, its frozen parameters and the evidence
behind the published numbers to one reproducible, checkable record."""
import json
import os
import re

import pytest

import release as rel
from release_testlib import ROOT, copy_tree, regenerate, run_script


def test_committed_manifest_matches_the_tree():
    res = run_script("--check")
    assert res.returncode == 0, res.stderr
    assert "check: OK" in res.stdout


def test_check_is_deterministic_across_runs():
    a, b = run_script("--check"), run_script("--check")
    assert (a.returncode, a.stdout, a.stderr) == (b.returncode, b.stdout, b.stderr)


def test_generate_is_reproducible_and_has_no_wall_clock(tmp_path):
    root = copy_tree(tmp_path / "a")
    env = dict(os.environ, SOURCE_DATE_EPOCH="1700000000")
    outputs = []
    for _ in range(2):
        assert run_script("--generate", "--root", root, env=env).returncode == 0
        outputs.append((root / "release" / "manifest.json").read_bytes())
    assert outputs[0] == outputs[1]
    second = outputs[1]
    manifest = json.loads(second)
    assert manifest["build"]["build_date_utc"] == "2023-11-14T22:13:20Z"  # from SOURCE_DATE_EPOCH, not the clock
    # the hashed part is identical to the committed manifest's (same files, same bytes)
    committed = json.loads((ROOT / "release" / "manifest.json").read_text())
    assert manifest["content"] == committed["content"]
    assert manifest["content_sha256"] == committed["content_sha256"]


def test_content_part_has_no_timestamps_or_host_details():
    content = json.loads((ROOT / "release" / "manifest.json").read_text())["content"]
    text = json.dumps(content)
    assert not re.search(r"20\d\d-\d\d-\d\d", text)
    assert "/home/" not in text and "\\" not in text
    assert list(content["files"]) == sorted(content["files"])


def test_manifest_covers_algorithm_params_pack_evidence_and_lockfile():
    manifest = json.loads((ROOT / "release" / "manifest.json").read_text())
    files = manifest["content"]["files"]
    roles = {info["role"] for info in files.values()}
    assert {"algorithm", "parameters", "replay_pack", "evidence", "frontend_lockfile"} <= roles
    assert files["backend/rhythm.py"]["role"] == "algorithm"
    assert manifest["content"]["algorithm"]["version"] == "pulseai-rhythm-1.0.0"
    assert re.fullmatch(r"[0-9a-f]{40}", manifest["build"]["git_commit"] or "0" * 40)


def test_every_test_result_json_cited_in_readme_or_regulatory_docs_is_in_the_manifest():
    cited = set()
    for doc in [ROOT / "README.md", *(ROOT / "docs" / "regulatory").glob("*.md")]:
        cited |= set(re.findall(r"test_results/[A-Za-z0-9_.\-]+\.json", doc.read_text(encoding="utf-8")))
    cited = {c for c in cited if (ROOT / c).is_file()}
    assert "test_results/rhythm_eval_cinc2017.json" in cited  # sanity: the regex found the headline evidence
    listed = {p for p, _ in rel.MANIFEST_FILES}
    assert cited <= listed, f"cited evidence not covered by the manifest: {sorted(cited - listed)}"


def test_changed_parameter_without_regenerating_fails_check(tmp_path):
    root = copy_tree(tmp_path)
    assert run_script("--check", "--root", root).returncode == 0
    params = root / "backend" / "rhythm_params.json"
    text = params.read_text()
    assert '"min_template_corr": 0.45' in text
    params.write_text(text.replace('"min_template_corr": 0.45', '"min_template_corr": 0.46'))
    res = run_script("--check", "--root", root)
    assert res.returncode == 1
    assert "backend/rhythm_params.json: sha256 changed" in res.stderr
    assert "change-control.md" in res.stderr


@pytest.mark.parametrize("relpath", [p for p, _ in rel.MANIFEST_FILES])
def test_one_extra_byte_in_any_covered_file_fails_check(tmp_path, relpath):
    root = copy_tree(tmp_path)
    with open(root / relpath, "ab") as fh:
        fh.write(b" ")
    res = run_script("--check", "--root", root)
    assert res.returncode == 1
    assert f"{relpath}: sha256 changed" in res.stderr


def test_regenerating_after_an_intended_change_makes_check_pass_again(tmp_path):
    root = copy_tree(tmp_path)
    with open(root / "test_results" / "qrs_eval_mitdb.json", "ab") as fh:
        fh.write(b"\n")
    assert run_script("--check", "--root", root).returncode == 1
    regenerate(root)
    assert run_script("--check", "--root", root).returncode == 0


def _rewrite(root, mutate, fix_hash=True):
    path = root / "release" / "manifest.json"
    manifest = json.loads(path.read_text())
    mutate(manifest)
    if fix_hash:
        manifest["content_sha256"] = rel.manifest_id(manifest["content"])
    path.write_text(json.dumps(manifest, indent=2, sort_keys=True))


def test_dropping_or_adding_a_manifest_entry_fails_check(tmp_path):
    root = copy_tree(tmp_path)
    _rewrite(root, lambda m: m["content"]["files"].pop("backend/rhythm.py"))
    res = run_script("--check", "--root", root)
    assert res.returncode == 1 and "backend/rhythm.py: expected but missing from the manifest" in res.stderr

    root2 = copy_tree(tmp_path / "second")
    _rewrite(root2, lambda m: m["content"]["files"].update({"backend/extra.py": {"role": "algorithm", "sha256": "0" * 64}}))
    res = run_script("--check", "--root", root2)
    assert res.returncode == 1 and "backend/extra.py" in res.stderr


def test_hand_edited_manifest_hash_is_detected(tmp_path):
    root = copy_tree(tmp_path)
    _rewrite(root, lambda m: m["content"]["files"]["backend/rhythm_params.json"].update(sha256="f" * 64), fix_hash=False)
    res = run_script("--check", "--root", root)
    assert res.returncode == 1 and "content_sha256 does not match" in res.stderr


def test_windows_line_endings_do_not_change_the_hash(tmp_path):
    root = copy_tree(tmp_path)
    for name in ("backend/rhythm.py", "backend/rhythm_params.json"):
        p = root / name
        p.write_bytes(p.read_bytes().replace(b"\n", b"\r\n"))
    assert run_script("--check", "--root", root).returncode == 0


def test_generate_refuses_when_params_and_code_disagree_on_the_algorithm_version(tmp_path):
    root = copy_tree(tmp_path)
    params = root / "backend" / "rhythm_params.json"
    params.write_text(params.read_text().replace('"algorithm": "pulseai-rhythm-1.0.0"', '"algorithm": "pulseai-rhythm-1.0.1"'))
    res = run_script("--generate", "--root", root)
    assert res.returncode == 1
    assert "bump both together" in res.stderr


def test_generate_refuses_when_a_covered_file_is_missing(tmp_path):
    root = copy_tree(tmp_path)
    (root / "test_results" / "qrs_eval_mitdb.json").unlink()
    res = run_script("--generate", "--root", root)
    assert res.returncode == 1 and "qrs_eval_mitdb.json" in res.stderr


def test_no_action_is_a_usage_error():
    assert run_script().returncode == 2


def test_manifest_does_not_pin_the_legacy_cnn_files():
    files = json.loads((ROOT / "release" / "manifest.json").read_text())["content"]["files"]
    assert not any("hctg" in p or p.endswith("model_thresholds.json") or p.endswith(".h5") for p in files)
