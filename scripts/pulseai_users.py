#!/usr/bin/env python3
"""Manage the PulseAI dashboard users file (PULSEAI_USERS_FILE).

    python scripts/pulseai_users.py --file users.json add alice --role operator
    python scripts/pulseai_users.py --file users.json list
    python scripts/pulseai_users.py --file users.json remove alice

Run it where the backend dependencies are installed (it imports backend/auth.py for the
scrypt hash). The password is prompted twice without echo; `--password-stdin` reads one
line from stdin for scripted set-up and must not be used with a password on a command line.
The file is written through a temporary file and an atomic rename, so the running server
(which reloads the file when it changes) never sees a half-written file. A new file gets mode
0600; an existing file keeps its group and its group-read bit (0640), which is how the container
in docker-compose.prod.yml reads it. Mount its DIRECTORY into a container, not the file: a
single-file mount keeps showing the old file after the rename. Hashes are
never printed. Removing a user or lowering a role takes effect on the server's next request.

If --file is omitted the PULSEAI_USERS_FILE environment variable is used.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import stat
import sys
import tempfile
from pathlib import Path
from typing import Dict, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

import auth  # noqa: E402  (needs the sys.path entry above)

USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.@-]{0,63}$")


def load(path: Path) -> Dict[str, dict]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise SystemExit(f"{path}: top level must be a JSON object")
    return data


def save(path: Path, users: Dict[str, dict]) -> None:
    """Replace atomically (same directory, so the rename cannot cross devices). Mode 0600, or 0640 if
    the existing file already lets its group read; never more. Group (and owner, as root) are kept."""
    path.parent.mkdir(parents=True, exist_ok=True)
    mode, old = 0o600, None
    if path.exists():
        old = path.stat()
        mode |= stat.S_IMODE(old.st_mode) & 0o040
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        if old is not None:
            keep_owner(fd, old, path)
        os.chmod(tmp, mode)  # by path: os.fchmod does not exist on Windows before Python 3.13
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(users, fh, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def keep_owner(fd: int, old: os.stat_result, path: Path) -> None:
    """Give the replacement the old file's group (and owner when root), or say why the server may lose access."""
    new = os.fstat(fd)
    if (new.st_uid, new.st_gid) == (old.st_uid, old.st_gid):
        return
    try:
        os.fchown(fd, old.st_uid if os.geteuid() == 0 else -1, old.st_gid)
    except OSError:
        print(f"WARNING: could not keep group {old.st_gid} on {path}; check that the server can still read it",
              file=sys.stderr)


def check_password(username: str, password: str) -> Optional[str]:
    """Return a reason the password is refused, or None. Length and not-the-username only:
    there is no breached-password list here (listed as a limit in docs/security/authn-authz.md)."""
    if len(password) < auth.MIN_PASSWORD_CHARS:
        return f"password must be at least {auth.MIN_PASSWORD_CHARS} characters"
    if len(password) > auth.MAX_PASSWORD_CHARS:
        return f"password must be at most {auth.MAX_PASSWORD_CHARS} characters"
    if password.lower() == username.lower():
        return "password must not equal the username"
    if len(set(password)) < 5:
        return "password is too repetitive"
    return None


def read_password(args: argparse.Namespace) -> str:
    if args.password_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    first = getpass.getpass("Password: ")
    if first != getpass.getpass("Repeat password: "):
        raise SystemExit("passwords do not match")
    return first


def cmd_add(args: argparse.Namespace, path: Path) -> int:
    if not USERNAME_RE.match(args.username):
        raise SystemExit("username must be 1-64 characters from A-Z a-z 0-9 _ . @ - and start with a letter or digit")
    users = load(path)
    if args.username in users and not args.update:
        raise SystemExit(f"user {args.username!r} exists; use --update to change the password or role")
    role = args.role or (users.get(args.username, {}).get("role"))
    if role not in auth.ROLES:
        raise SystemExit(f"--role must be one of: {', '.join(auth.ROLES)}")
    password = read_password(args)
    problem = check_password(args.username, password)
    if problem:
        raise SystemExit(problem)
    users[args.username] = {"pw_hash": auth.hash_password(password, n=2 ** args.n_log2), "role": role}
    save(path, users)
    print(f"{'updated' if args.update else 'added'} {args.username} ({role}) in {path}")
    return 0


def cmd_remove(args: argparse.Namespace, path: Path) -> int:
    users = load(path)
    if args.username not in users:
        raise SystemExit(f"no such user: {args.username}")
    del users[args.username]
    save(path, users)
    print(f"removed {args.username} from {path}")
    return 0


def cmd_list(args: argparse.Namespace, path: Path) -> int:
    users = load(path)
    for name in sorted(users):
        entry = users[name] if isinstance(users[name], dict) else {}
        ok = auth.parse_pw_hash(entry.get("pw_hash")) is not None and entry.get("role") in auth.ROLES
        print(f"{name}\t{entry.get('role', '?')}\t{'ok' if ok else 'INVALID ENTRY'}")
    if not users:
        print("(no users)")
    return 0


def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--file", help="users file (default: $PULSEAI_USERS_FILE)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="add a user (or change one with --update)")
    a.add_argument("username")
    a.add_argument("--role", choices=auth.ROLES, help="viewer, operator or admin (kept on --update if omitted)")
    a.add_argument("--update", action="store_true", help="allow changing an existing user")
    a.add_argument("--password-stdin", action="store_true", help="read the password from one line of stdin")
    a.add_argument("--n-log2", type=int, default=17, choices=range(10, 19), metavar="10-18",
                   help="scrypt cost N = 2**value (default 17; lower only for tests)")
    a.set_defaults(fn=cmd_add)
    r = sub.add_parser("remove", help="remove a user")
    r.add_argument("username")
    r.set_defaults(fn=cmd_remove)
    sub.add_parser("list", help="list usernames and roles (never hashes)").set_defaults(fn=cmd_list)
    args = ap.parse_args(argv)
    target = args.file or os.environ.get("PULSEAI_USERS_FILE", "")
    if not target:
        ap.error("give --file or set PULSEAI_USERS_FILE")
    return args.fn(args, Path(target))


if __name__ == "__main__":
    sys.exit(main())
