"""scripts/pulseai_users.py: add / list / remove, file mode, atomic write, password rules."""
import importlib.util
import io
import json
import os
import stat
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import auth
import main
from auth_helpers import SECRET

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def cli():
    spec = importlib.util.spec_from_file_location("pulseai_users_cli", ROOT / "scripts" / "pulseai_users.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run(cli, monkeypatch, path, *argv, password=None):
    if password is not None:
        monkeypatch.setattr(sys, "stdin", io.StringIO(password + "\n"))
    return cli.main(["--file", str(path), *argv])


def test_add_list_remove_roundtrip(cli, monkeypatch, tmp_path, capsys):
    f = tmp_path / "users.json"
    assert run(cli, monkeypatch, f, "add", "alice", "--role", "admin", "--password-stdin", "--n-log2", "10",
               password="a long enough password") == 0
    assert run(cli, monkeypatch, f, "add", "bob", "--role", "viewer", "--password-stdin", "--n-log2", "10",
               password="another long password") == 0
    capsys.readouterr()
    run(cli, monkeypatch, f, "list")
    out = capsys.readouterr().out
    assert "alice\tadmin\tok" in out and "bob\tviewer\tok" in out
    assert "scrypt" not in out and "password" not in out          # hashes are never printed
    run(cli, monkeypatch, f, "remove", "bob")
    assert sorted(json.loads(f.read_text())) == ["alice"]


def test_file_is_0600_and_no_temp_files_are_left(cli, monkeypatch, tmp_path):
    f = tmp_path / "sub" / "users.json"
    run(cli, monkeypatch, f, "add", "alice", "--role", "operator", "--password-stdin", "--n-log2", "10",
        password="a long enough password")
    assert stat.S_IMODE(os.stat(f).st_mode) == 0o600
    assert [p.name for p in f.parent.iterdir()] == ["users.json"]
    run(cli, monkeypatch, f, "add", "alice", "--update", "--password-stdin", "--n-log2", "10", password="changed long password")
    assert stat.S_IMODE(os.stat(f).st_mode) == 0o600 and [p.name for p in f.parent.iterdir()] == ["users.json"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX modes")
def test_group_read_and_group_survive_an_update(cli, monkeypatch, tmp_path):
    """The backend container reads the file through its group (0640); an update must not lock it out."""
    f = tmp_path / "users.json"
    f.write_text("{}")
    gid = 10001 if os.geteuid() == 0 else os.getegid()
    os.chown(f, -1, gid)
    os.chmod(f, 0o640)
    run(cli, monkeypatch, f, "add", "alice", "--role", "operator", "--password-stdin", "--n-log2", "10", password="a long enough password")
    st = os.stat(f)
    assert stat.S_IMODE(st.st_mode) == 0o640 and st.st_gid == gid
    os.chmod(f, 0o666)
    run(cli, monkeypatch, f, "remove", "alice")
    assert stat.S_IMODE(os.stat(f).st_mode) == 0o640, "never writable by others"


def test_update_keeps_the_role_unless_changed(cli, monkeypatch, tmp_path):
    f = tmp_path / "users.json"
    run(cli, monkeypatch, f, "add", "alice", "--role", "operator", "--password-stdin", "--n-log2", "10", password="a long enough password")
    old_hash = json.loads(f.read_text())["alice"]["pw_hash"]
    run(cli, monkeypatch, f, "add", "alice", "--update", "--password-stdin", "--n-log2", "10", password="a new long password")
    entry = json.loads(f.read_text())["alice"]
    assert entry["role"] == "operator" and entry["pw_hash"] != old_hash
    run(cli, monkeypatch, f, "add", "alice", "--update", "--role", "viewer", "--password-stdin", "--n-log2", "10", password="a new long password")
    assert json.loads(f.read_text())["alice"]["role"] == "viewer"


@pytest.mark.parametrize("password,reason", [
    ("short", "at least"),
    ("alice", "at least"),
    ("aaaaaaaaaaaaaaaa", "repetitive"),
    ("x" * 300, "at most"),
])
def test_weak_passwords_are_refused(cli, monkeypatch, tmp_path, password, reason):
    f = tmp_path / "users.json"
    with pytest.raises(SystemExit, match=reason):
        run(cli, monkeypatch, f, "add", "alice", "--role", "admin", "--password-stdin", "--n-log2", "10", password=password)
    assert not f.exists()


def test_password_equal_to_username_is_refused(cli, monkeypatch, tmp_path):
    with pytest.raises(SystemExit, match="username"):
        run(cli, monkeypatch, tmp_path / "u.json", "add", "alice-the-admin", "--role", "admin", "--password-stdin",
            "--n-log2", "10", password="Alice-The-Admin")


def test_duplicates_bad_names_and_missing_users_are_refused(cli, monkeypatch, tmp_path):
    f = tmp_path / "users.json"
    run(cli, monkeypatch, f, "add", "alice", "--role", "admin", "--password-stdin", "--n-log2", "10", password="a long enough password")
    with pytest.raises(SystemExit, match="exists"):
        run(cli, monkeypatch, f, "add", "alice", "--role", "admin", "--password-stdin", "--n-log2", "10", password="a long enough password")
    for bad in ("../etc", "has space", "", "-lead", "x" * 65):
        with pytest.raises(SystemExit):
            run(cli, monkeypatch, f, "add", bad, "--role", "viewer", "--password-stdin", "--n-log2", "10", password="a long enough password")
    with pytest.raises(SystemExit, match="no such user"):
        run(cli, monkeypatch, f, "remove", "nobody")
    with pytest.raises(SystemExit, match="--role"):
        run(cli, monkeypatch, f, "add", "carol", "--password-stdin", "--n-log2", "10", password="a long enough password")


def test_file_option_falls_back_to_the_environment(cli, monkeypatch, tmp_path):
    f = tmp_path / "env-users.json"
    monkeypatch.setenv("PULSEAI_USERS_FILE", str(f))
    monkeypatch.setattr(sys, "stdin", io.StringIO("a long enough password\n"))
    assert cli.main(["add", "alice", "--role", "admin", "--password-stdin", "--n-log2", "10"]) == 0
    assert f.exists()


def test_non_object_users_file_is_refused(cli, monkeypatch, tmp_path):
    f = tmp_path / "users.json"
    f.write_text("[1, 2]")
    with pytest.raises(SystemExit, match="JSON object"):
        run(cli, monkeypatch, f, "list")


def test_cli_created_file_works_end_to_end_through_the_api(cli, monkeypatch, tmp_path):
    f = tmp_path / "users.json"
    run(cli, monkeypatch, f, "add", "alice", "--role", "admin", "--password-stdin", "--n-log2", "10", password="a long enough password")
    cfg = auth.AuthConfig.from_env({"PULSEAI_USERS_FILE": str(f), "PULSEAI_TOKEN_SECRET": SECRET.decode()})
    monkeypatch.setitem(main.app.state._state, "auth", auth.AuthService(cfg))
    c = TestClient(main.app)
    r = c.post("/api/auth/login", json={"username": "alice", "password": "a long enough password"})
    assert r.status_code == 200 and r.json()["role"] == "admin"
    assert c.get("/api/audit/recent", headers={"Authorization": "Bearer " + r.json()["access_token"]}).status_code == 200
    assert c.post("/api/auth/login", json={"username": "alice", "password": "a long enough passwor"}).status_code == 401
