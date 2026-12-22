"""Shared fixtures for the test_auth_* modules (fast scrypt, controllable clocks, a service factory)."""
from __future__ import annotations

import auth

PASSWORDS = {
    "vera": "viewer password 1",
    "oscar": "operator password 1",
    "alice": "admin password 12345",
}
ROLE_OF = {"vera": "viewer", "oscar": "operator", "alice": "admin"}
API_KEY = "k-" + "x" * 30
SECRET = b"s" * 32


class Clock:
    """A settable clock: wall time for token expiry, monotonic time for the throttles."""

    def __init__(self, t: float = 1_000_000.0) -> None:
        self.t = float(t)

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def user_mapping() -> dict:
    # N=2**10 keeps the whole module fast; production uses 2**17 (the CLI default).
    return {u: {"pw_hash": auth.hash_password(PASSWORDS[u], n=2 ** 10), "role": ROLE_OF[u]} for u in PASSWORDS}


def make_service(*, users=None, wall: Clock | None = None, mono: Clock | None = None, **cfg) -> auth.AuthService:
    base = dict(enabled=True, token_secret=SECRET, api_key=API_KEY, ws_auth_timeout_seconds=0.3, rate_limit=False)
    base.update(cfg)
    store = users if users is not None else auth.UserStore(mapping=user_mapping())
    return auth.AuthService(auth.AuthConfig(**base), store, clock=wall or Clock(), mono=mono or Clock(50.0))


def bearer(svc: auth.AuthService, user: str) -> dict:
    token, _ = svc.issue_token(user, ROLE_OF[user])
    return {"Authorization": f"Bearer {token}"}
