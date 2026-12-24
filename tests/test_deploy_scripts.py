"""backup-volumes.sh / restore-volumes.sh, run for real on temporary directories.

PULSEAI_VOLUME_ROOT points the scripts at <root>/<volume>/_data, so no Docker is needed.
A stub `docker` on PATH stands in for the CLI where the scripts call it (stop/start of the
backend, `docker ps`, `docker volume create/inspect`). scripts/compose_smoke.sh runs the same
scripts against real volumes.
"""
from __future__ import annotations

import io
import os
import shutil
import stat
import subprocess
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKUP = ROOT / "deploy" / "scripts" / "backup-volumes.sh"
RESTORE = ROOT / "deploy" / "scripts" / "restore-volumes.sh"

pytestmark = pytest.mark.skipif(not (shutil.which("bash") and shutil.which("tar") and shutil.which("sha256sum")),
                                reason="needs bash, GNU tar and sha256sum")

NAMES = ("pulseai-audit", "pulseai-consent", "pulseai-anchor")


def run(script, *args, env=None, cwd=None):
    full = {k: v for k, v in os.environ.items() if not k.startswith("PULSEAI_")}
    full.update(env or {})
    return subprocess.run(["bash", str(script), *args], capture_output=True, text=True, timeout=30, env=full, cwd=cwd)


@pytest.fixture
def vols(tmp_path):
    root = tmp_path / "vols"
    for n in NAMES:
        d = root / n / "_data" / "sub"
        d.mkdir(parents=True)
        (d / "file.txt").write_text(f"content of {n}\n")
        (root / n / "_data" / "top.log").write_text(f"{n} line\n" * 3)
    return root


def snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def make_backup(vols, tmp_path):
    out = tmp_path / "out"
    r = run(BACKUP, "-o", str(out), env={"PULSEAI_VOLUME_ROOT": str(vols)})
    assert r.returncode == 0, r.stderr
    (backup,) = out.glob("pulseai-backup-*")
    return backup


def test_scripts_are_executable_strict_and_shellcheck_clean():
    for s in (BACKUP, RESTORE):
        assert s.stat().st_mode & stat.S_IXUSR, f"{s.name} must be executable"
        head = s.read_text()
        assert head.startswith("#!/usr/bin/env bash") and "set -euo pipefail" in head and "umask 077" in head
    sc = shutil.which("shellcheck")
    if not sc:
        pytest.skip("shellcheck not installed")
    assert subprocess.run([sc, str(BACKUP), str(RESTORE)], capture_output=True, text=True).returncode == 0


def test_backup_writes_one_archive_per_volume_with_checksums_and_private_modes(vols, tmp_path):
    backup = make_backup(vols, tmp_path)
    assert sorted(p.name for p in backup.iterdir()) == sorted([f"{n}.tar.gz" for n in NAMES] + ["MANIFEST.txt", "SHA256SUMS"])
    assert stat.S_IMODE(backup.stat().st_mode) == 0o700
    assert stat.S_IMODE((backup / "SHA256SUMS").stat().st_mode) == 0o600
    check = subprocess.run(["sha256sum", "--check", "--strict", "SHA256SUMS"], cwd=backup, capture_output=True, text=True)
    assert check.returncode == 0, check.stderr
    manifest = (backup / "MANIFEST.txt").read_text()
    assert "pulseai-audit" in manifest and "created_utc:" in manifest
    assert not list((tmp_path / "out").glob("*.partial")), "no half-written backup is left behind"


def test_restore_round_trips_every_byte_into_empty_volumes(vols, tmp_path):
    backup = make_backup(vols, tmp_path)
    target = tmp_path / "restored"
    r = run(RESTORE, str(backup), env={"PULSEAI_VOLUME_ROOT": str(target)})
    assert r.returncode == 0, r.stderr
    assert snapshot(target) == snapshot(vols)


def test_restore_refuses_a_non_empty_volume_and_changes_nothing(vols, tmp_path):
    backup = make_backup(vols, tmp_path)
    target = tmp_path / "t"
    (target / "pulseai-consent" / "_data").mkdir(parents=True)
    (target / "pulseai-consent" / "_data" / "keep.txt").write_text("existing")
    r = run(RESTORE, str(backup), env={"PULSEAI_VOLUME_ROOT": str(target)})
    assert r.returncode != 0 and "not empty" in r.stderr and "Nothing was restored" in r.stderr
    assert (target / "pulseai-consent" / "_data" / "keep.txt").read_text() == "existing"
    assert not (target / "pulseai-audit" / "_data" / "top.log").exists(), "no volume may be half-restored"


def test_restore_force_saves_the_current_content_first(vols, tmp_path):
    backup = make_backup(vols, tmp_path)
    target = tmp_path / "t"
    (target / "pulseai-audit" / "_data").mkdir(parents=True)
    (target / "pulseai-audit" / "_data" / "old.txt").write_text("old")
    r = run(RESTORE, "-f", str(backup), env={"PULSEAI_VOLUME_ROOT": str(target)})
    assert r.returncode == 0, r.stderr
    assert not (target / "pulseai-audit" / "_data" / "old.txt").exists()
    assert (target / "pulseai-audit" / "_data" / "top.log").exists()
    (safety,) = (tmp_path / "out").glob("pre-restore-*-pulseai-audit.tar.gz")
    with tarfile.open(safety) as tf:
        assert any(m.name.endswith("old.txt") for m in tf.getmembers())


def test_restore_rejects_a_tampered_archive_before_writing(vols, tmp_path):
    backup = make_backup(vols, tmp_path)
    with open(backup / "pulseai-audit.tar.gz", "ab") as fh:
        fh.write(b"tamper")
    target = tmp_path / "t"
    r = run(RESTORE, str(backup), env={"PULSEAI_VOLUME_ROOT": str(target)})
    assert r.returncode != 0 and "did NOT match" in r.stderr
    assert not target.exists() or not any(target.rglob("*.txt"))


def _evil_backup(tmp_path, member: tarfile.TarInfo, data: bytes | None = None, files_after: int = 0) -> Path:
    backup = tmp_path / "evil"
    backup.mkdir()
    for n in NAMES:
        with tarfile.open(backup / f"{n}.tar.gz", "w:gz") as tf:
            if n == "pulseai-audit":
                tf.addfile(member, io.BytesIO(data) if data is not None else None)
                for i in range(files_after):
                    tf.addfile(tarfile.TarInfo(f"rotated/{i:06d}-{'x' * 80}.log"))
            else:
                ok = tarfile.TarInfo("ok.txt")
                ok.size = 2
                tf.addfile(ok, io.BytesIO(b"ok"))
    sums = subprocess.run(["sha256sum", *[f"{n}.tar.gz" for n in NAMES]], cwd=backup, capture_output=True, text=True)
    (backup / "SHA256SUMS").write_text(sums.stdout)
    return backup


def test_restore_rejects_path_traversal_and_absolute_members(tmp_path):
    for name in ("../escape.txt", "sub/../../escape.txt", "/tmp/absolute-escape.txt"):
        member = tarfile.TarInfo(name)
        member.size = 3
        backup = _evil_backup(tmp_path / name.replace("/", "_"), member, b"bad") if False else None
        d = tmp_path / ("evil_" + str(abs(hash(name))))
        d.mkdir()
        backup = _evil_backup(d, member, b"bad")
        target = d / "t"
        r = run(RESTORE, str(backup), env={"PULSEAI_VOLUME_ROOT": str(target)})
        assert r.returncode != 0 and "unsafe path" in r.stderr, name
        assert not (d / "escape.txt").exists() and not Path("/tmp/absolute-escape.txt").exists()
        assert not target.exists() or not any(target.rglob("ok.txt")), "nothing restored when any archive is unsafe"


def test_restore_rejects_symlinks_and_special_members(tmp_path):
    link = tarfile.TarInfo("link")
    link.type = tarfile.SYMTYPE
    link.linkname = "/etc/passwd"
    backup = _evil_backup(tmp_path, link)
    r = run(RESTORE, str(backup), env={"PULSEAI_VOLUME_ROOT": str(tmp_path / "t")})
    assert r.returncode != 0 and "links or special files" in r.stderr


@pytest.mark.parametrize("name,kind,says", [("../escape.txt", tarfile.REGTYPE, "unsafe path"), ("link", tarfile.SYMTYPE, "links or special files")])
def test_restore_finds_an_unsafe_member_ahead_of_a_long_listing(tmp_path, name, kind, says):
    """The listing used to go through a pipe that broke at the first hit, and that counted as "no hit"."""
    member = tarfile.TarInfo(name)
    member.type, member.linkname = kind, "/etc/passwd" if kind == tarfile.SYMTYPE else ""
    backup = _evil_backup(tmp_path, member, files_after=20000)
    r = run(RESTORE, str(backup), env={"PULSEAI_VOLUME_ROOT": str(tmp_path / "t")})
    assert r.returncode != 0 and says in r.stderr and not (tmp_path / "t").exists()


def test_restore_refuses_archives_for_unknown_volumes(vols, tmp_path):
    backup = make_backup(vols, tmp_path)
    shutil.copy(backup / "pulseai-audit.tar.gz", backup / "other-volume.tar.gz")
    sums = subprocess.run(["sha256sum", *sorted(p.name for p in backup.glob("*.tar.gz"))], cwd=backup,
                          capture_output=True, text=True)
    (backup / "SHA256SUMS").write_text(sums.stdout)
    r = run(RESTORE, str(backup), env={"PULSEAI_VOLUME_ROOT": str(tmp_path / "t")})
    assert r.returncode != 0 and "unexpected archive" in r.stderr


def test_backup_fails_clearly_when_a_volume_is_missing(vols, tmp_path):
    shutil.rmtree(vols / "pulseai-anchor")
    r = run(BACKUP, "-o", str(tmp_path / "out"), env={"PULSEAI_VOLUME_ROOT": str(vols)})
    assert r.returncode != 0 and "volume directory not found" in r.stderr
    assert not list((tmp_path / "out").glob("pulseai-backup-*")), "a failed backup must leave no backup directory behind"


def test_prefix_follows_pulseai_name(tmp_path):
    root = tmp_path / "vols"
    for n in ("edge-audit", "edge-consent", "edge-anchor"):
        (root / n / "_data").mkdir(parents=True)
        (root / n / "_data" / "f").write_text("x")
    r = run(BACKUP, "-o", str(tmp_path / "out"), env={"PULSEAI_VOLUME_ROOT": str(root), "PULSEAI_NAME": "edge"})
    assert r.returncode == 0, r.stderr
    (backup,) = (tmp_path / "out").glob("pulseai-backup-*")
    assert (backup / "edge-audit.tar.gz").exists()


# ----------------------------------------------------------- docker stub ----

STUB = """#!/usr/bin/env bash
echo "$@" >> "$STUB_LOG"
case "$1 $2" in
  "compose -f") exit 0 ;;
  "ps --quiet") [ "${STUB_RUNNING:-0}" = "1" ] && echo abc123; exit 0 ;;
  "volume create") mkdir -p "$STUB_ROOT/$3/_data"; echo "$3"; exit 0 ;;
  # like the real CLI: a missing volume is an error, and an empty line still goes to stdout
  "volume inspect") for last; do :; done; [ -d "$STUB_ROOT/$last/_data" ] || { echo; echo "no such volume" >&2; exit 1; }
    echo "$STUB_ROOT/$last/_data"; exit 0 ;;
esac
exit 0
"""


@pytest.fixture
def docker_stub(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    exe = bindir / "docker"
    exe.write_text(STUB)
    exe.chmod(0o755)
    log = tmp_path / "docker.log"
    return {"PATH": f"{bindir}:{os.environ['PATH']}", "STUB_LOG": str(log)}, log


def test_quiesce_stops_the_backend_then_starts_it_again(vols, tmp_path, docker_stub):
    env, log = docker_stub
    env.update({"PULSEAI_VOLUME_ROOT": str(vols)})
    r = run(BACKUP, "-q", "-o", str(tmp_path / "out"), env=env)
    assert r.returncode == 0, r.stderr
    calls = log.read_text().splitlines()
    assert calls == ["compose -f docker-compose.prod.yml stop backend", "compose -f docker-compose.prod.yml start backend"]


def test_quiesce_restarts_the_backend_even_when_the_backup_fails(vols, tmp_path, docker_stub):
    env, log = docker_stub
    env.update({"PULSEAI_VOLUME_ROOT": str(vols)})
    shutil.rmtree(vols / "pulseai-consent")
    r = run(BACKUP, "-q", "-o", str(tmp_path / "out"), env=env)
    assert r.returncode != 0
    assert log.read_text().splitlines()[-1] == "compose -f docker-compose.prod.yml start backend"


def test_restore_refuses_while_the_backend_container_is_running(vols, tmp_path, docker_stub):
    backup = make_backup(vols, tmp_path)
    env, log = docker_stub
    env.update({"STUB_ROOT": str(tmp_path / "docker-vols"), "STUB_RUNNING": "1"})
    r = run(RESTORE, str(backup), env=env)
    assert r.returncode != 0 and "is running" in r.stderr
    assert not (tmp_path / "docker-vols").exists()
    env["STUB_RUNNING"] = "0"
    r = run(RESTORE, str(backup), env=env)
    assert r.returncode == 0, r.stderr
    assert snapshot(tmp_path / "docker-vols") == snapshot(vols)


def test_restore_onto_a_host_without_the_volumes(vols, tmp_path, docker_stub):
    """Disaster recovery: nothing exists yet. The data must land in the new volumes, not in a stray
    directory under the current one (`docker volume inspect` prints an empty line for a missing volume)."""
    backup = make_backup(vols, tmp_path)
    env, _ = docker_stub
    env.update({"STUB_ROOT": str(tmp_path / "docker-vols")})
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    r = subprocess.run(["bash", str(RESTORE), str(backup)], capture_output=True, text=True, cwd=cwd, env={**os.environ, **env})
    assert r.returncode == 0, r.stderr
    assert snapshot(tmp_path / "docker-vols") == snapshot(vols)
    assert list(cwd.iterdir()) == []
