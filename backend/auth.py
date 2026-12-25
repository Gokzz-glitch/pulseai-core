"""Authentication and authorization for the PulseAI API (CONTRACTS C1, GAP-07).

Model (docs/security/authn-authz.md has the full description and its limits):

* Dashboard users sign in with ``POST /api/auth/login`` (username + password). Passwords
  are stored as scrypt hashes in a users file (``PULSEAI_USERS_FILE``). The reply carries
  a short-lived HMAC-SHA256 bearer token (``PULSEAI_TOKEN_SECRET``), sent as
  ``Authorization: Bearer <token>``. The WebSocket takes the token as its first message,
  never in the URL.
* Machines (device bridge, scripts) send ``X-API-Key: <PULSEAI_API_KEY>`` and are role
  ``operator``, never ``admin``.
* Roles are ``viewer`` < ``operator`` < ``admin``. One table, ``ROUTE_POLICY``, says which
  role each route needs. A single application-level dependency, ``enforce_policy``,
  applies it to every HTTP route, so a route added without an entry is refused to everyone
  below ``admin`` (fail closed) instead of being silently open.
* Auth is enabled when ``PULSEAI_API_KEY`` or ``PULSEAI_USERS_FILE`` is set, or
  ``PULSEAI_DEPLOYMENT_ENV=production``. With none of these in development the API is open
  exactly as before, and every caller is treated as ``admin``.

Everything here is single process and in memory (token revocation, throttles). Stdlib
only apart from FastAPI/pydantic, which the backend already needs.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import stat
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect  # type: ignore
from fastapi.requests import HTTPConnection  # type: ignore
from pydantic import BaseModel, Field  # type: ignore

from observability import scrape_token_ok  # type: ignore
from ratelimit import FailureThrottle, KeyedTokenBucket  # type: ignore

logger = logging.getLogger("pulseai.auth")

# --------------------------------------------------------------------------- roles

ROLES: Tuple[str, ...] = ("viewer", "operator", "admin")
_RANK: Dict[str, int] = {r: i for i, r in enumerate(ROLES)}
PUBLIC = "public"  # a policy level: no credentials needed

API_KEY_USERNAME = "api-key"   # principal name for X-API-Key callers
OPEN_USERNAME = "anonymous"    # principal name when auth is disabled (development only)


def role_rank(role: str) -> int:
    return _RANK.get(role, -1)


def lower_role(a: str, b: str) -> str:
    """The less privileged of two roles (unknown roles rank below viewer)."""
    return a if role_rank(a) <= role_rank(b) else b


# ----------------------------------------------------------------- route -> role table
# (methods or None for any, path template, level). A pattern ending in "*" is a prefix.
# Paths are FastAPI route templates ("/api/consent/{consent_id}"), not concrete URLs.
# First match wins. CONTRACTS C1 is the source of the role assignments.
ROUTE_POLICY: List[Tuple[Optional[Tuple[str, ...]], str, str]] = [
    # open: the dashboard needs these before it can sign in
    (("GET",), "/health", PUBLIC),
    (("GET",), "/api/health", PUBLIC),
    (("GET",), "/ready", PUBLIC),      # A12: orchestrator probe; the body carries no paths or secrets
    (("GET",), "/metrics", PUBLIC),    # A12: gated by observability.metrics_allowed (loopback, scrape token, or admin role)
    (("POST",), "/api/auth/login", PUBLIC),
    # any signed-in user
    (("GET",), "/api/auth/me", "viewer"),
    (("POST",), "/api/auth/refresh", "viewer"),
    (("POST",), "/api/auth/logout", "viewer"),
    (("GET",), "/api/ecg", "viewer"),
    (("GET",), "/api/diagnostic", "viewer"),
    (("GET",), "/api/privacy/notice", "viewer"),
    (("GET",), "/api/patient", "viewer"),
    # operator
    (("POST",), "/api/predict", "operator"),
    (("POST", "DELETE"), "/api/patient", "operator"),
    (None, "/api/consent*", "operator"),
    (("POST",), "/api/source", "operator"),
    (None, "/api/replay*", "operator"),
    (None, "/api/config/*", "operator"),
    (("POST",), "/api/simulation/mode", "operator"),
    (("POST",), "/api/ingest", "operator"),
    # admin
    (("GET",), "/api/audit/recent", "admin"),
    (("POST",), "/api/privacy/erase", "admin"),
    (("POST",), "/api/firebase/publish-benchmark", "admin"),
]
DEFAULT_LEVEL = "admin"  # any route not in the table

# Routes that get a per-principal token bucket (the analysis is the expensive call).
RATE_LIMITED: Tuple[Tuple[str, str], ...] = (("POST", "/api/predict"),)


def policy_level(method: str, path: str) -> str:
    method = method.upper()
    for methods, pattern, level in ROUTE_POLICY:
        if methods is not None and method not in methods:
            continue
        if pattern.endswith("*"):
            if path.startswith(pattern[:-1]):
                return level
        elif path == pattern:
            return level
    return DEFAULT_LEVEL


# ----------------------------------------------------------------------- passwords

SCRYPT_N = 2 ** 17        # 128 MiB, ~0.3 s on a laptop; chosen per OWASP password-storage guidance (not re-verified here)
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
SCRYPT_SALT_BYTES = 16
MIN_ACCEPTED_N = 2 ** 10     # a stored hash weaker than this is rejected outright
MAX_ACCEPTED_N = 2 ** 18     # and one stronger than this is refused too: it would be a denial-of-service lever
PRODUCTION_MIN_N = 2 ** 14   # production refuses to start on a users file with weaker hashes
MAX_PASSWORD_CHARS = 256
MIN_PASSWORD_CHARS = 12      # enforced by scripts/pulseai_users.py, not at login


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int, dklen: int) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=dklen,
                          maxmem=130 * n * r + 129 * r * p + (1 << 20))


def hash_password(password: str, *, n: int = SCRYPT_N, r: int = SCRYPT_R, p: int = SCRYPT_P,
                  salt: Optional[bytes] = None) -> str:
    """``scrypt$N$r$p$salt_b64$hash_b64`` (standard base64, padded)."""
    if not MIN_ACCEPTED_N <= n <= MAX_ACCEPTED_N or n & (n - 1):
        raise ValueError("n must be a power of two between 2**10 and 2**18")
    salt = salt if salt is not None else secrets.token_bytes(SCRYPT_SALT_BYTES)
    dk = _scrypt(password, salt, n, r, p, SCRYPT_DKLEN)
    return "$".join(["scrypt", str(n), str(r), str(p),
                     base64.b64encode(salt).decode("ascii"), base64.b64encode(dk).decode("ascii")])


def parse_pw_hash(stored: Any) -> Optional[Tuple[int, int, int, bytes, bytes]]:
    """(n, r, p, salt, hash) or None when `stored` is not a well-formed, in-bounds hash."""
    if not isinstance(stored, str) or len(stored) > 512:
        return None
    parts = stored.split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        return None
    try:
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        salt = base64.b64decode(parts[4], validate=True)
        digest = base64.b64decode(parts[5], validate=True)
    except (ValueError, binascii.Error):
        return None
    if not MIN_ACCEPTED_N <= n <= MAX_ACCEPTED_N or n & (n - 1):
        return None
    if not 1 <= r <= 8 or not 1 <= p <= 4:
        return None
    if not 8 <= len(salt) <= 64 or not 16 <= len(digest) <= 64:
        return None
    return n, r, p, salt, digest


def verify_password(password: str, stored: Any) -> bool:
    """Constant-time check. A malformed `stored` value is a failure, never an exception."""
    parsed = parse_pw_hash(stored)
    if parsed is None or not isinstance(password, str) or len(password) > MAX_PASSWORD_CHARS:
        return False
    n, r, p, salt, digest = parsed
    try:
        got = _scrypt(password, salt, n, r, p, len(digest))
    except (ValueError, MemoryError):
        return False
    return hmac.compare_digest(got, digest)


# --------------------------------------------------------------------------- users

@dataclass(frozen=True)
class User:
    username: str
    pw_hash: str
    role: str


class UserStore:
    """Users from a JSON file (reloaded when it changes) or from a mapping (tests).

    File format: ``{"<username>": {"pw_hash": "scrypt$...", "role": "viewer|operator|admin"}}``.
    A malformed entry is skipped and listed in ``problems``; it never grants access. When a
    reload fails the previous good set stays in force and the failure is logged.
    """

    RECHECK_SECONDS = 1.0

    def __init__(self, path: Optional[str] = None, mapping: Optional[Mapping[str, Any]] = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.path = path or None
        self._clock = clock
        self._lock = threading.Lock()
        self._users: Dict[str, User] = {}
        self._sig: Optional[Tuple[int, int]] = None
        self._checked = float("-inf")
        self.problems: List[str] = []
        if mapping is not None:
            self._load_mapping(mapping)
        elif self.path:
            self._reload(force=True)

    def _load_mapping(self, data: Any) -> None:
        users: Dict[str, User] = {}
        problems: List[str] = []
        if not isinstance(data, dict):
            self._users, self.problems = {}, ["users file must be a JSON object"]
            return
        for name, entry in data.items():
            if not isinstance(name, str) or not 1 <= len(name) <= 64:
                problems.append("skipped an entry with an invalid username")
            elif not isinstance(entry, dict) or entry.get("role") not in _RANK:
                problems.append(f"skipped user {name!r}: role must be one of {', '.join(ROLES)}")
            elif parse_pw_hash(entry.get("pw_hash")) is None:
                problems.append(f"skipped user {name!r}: pw_hash is not a valid scrypt hash")
            else:
                users[name] = User(name, entry["pw_hash"], entry["role"])
        self._users, self.problems = users, problems

    def _reload(self, force: bool = False) -> None:
        if not self.path:
            return
        now = self._clock()
        if not force and now - self._checked < self.RECHECK_SECONDS:
            return
        self._checked = now
        try:
            st = os.stat(self.path)
            sig = (st.st_mtime_ns, st.st_size)
            if sig == self._sig:
                return
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError) as exc:
            if self._sig is None:
                self.problems = [f"cannot read users file: {type(exc).__name__}"]
            logger.error("users file could not be (re)loaded: %s; keeping the previous set", type(exc).__name__)
            return
        self._sig = sig
        self._load_mapping(data)
        logger.info("users file loaded: %d user(s), %d problem(s)", len(self._users), len(self.problems))

    def get(self, username: str) -> Optional[User]:
        with self._lock:
            self._reload()
            return self._users.get(username)

    def usernames(self) -> List[str]:
        with self._lock:
            self._reload()
            return sorted(self._users)

    def any_hash(self) -> Optional[str]:
        with self._lock:
            return next((u.pw_hash for u in self._users.values()), None)

    def __len__(self) -> int:
        return len(self._users)


# -------------------------------------------------------------------------- config

def _env_int(env: Mapping[str, str], name: str, default: int, lo: int, hi: int) -> int:
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        logger.warning("%s=%r is not an integer; using %d", name, raw, default)
        return default
    return max(lo, min(hi, value))


def _env_float(env: Mapping[str, str], name: str, default: float, lo: float, hi: float) -> float:
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        logger.warning("%s=%r is not a number; using %s", name, raw, default)
        return default
    if value != value:  # NaN
        return default
    return max(lo, min(hi, value))


@dataclass
class AuthConfig:
    enabled: bool = False
    production: bool = False
    api_key: str = ""
    users_file: str = ""
    token_secret: bytes = b""
    token_secret_generated: bool = False
    token_ttl_seconds: int = 900
    max_body_bytes: int = 2 * 1024 * 1024
    max_predict_samples: int = 120 * 2000       # 120 s at the highest accepted rate (today's limit)
    rate_limit: bool = False                    # token bucket on /api/predict
    predict_burst: int = 10
    predict_per_minute: int = 30
    login_ip_burst: int = 10
    login_ip_per_minute: int = 20
    login_max_failures: int = 5                 # per (username, client IP) ...
    login_failure_window_seconds: int = 60      # ... inside this window
    ws_auth_timeout_seconds: float = 5.0
    trusted_proxy_hops: int = 0

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "AuthConfig":
        env = os.environ if env is None else env
        production = (env.get("PULSEAI_DEPLOYMENT_ENV", "") or "").strip().lower() == "production"
        api_key = (env.get("PULSEAI_API_KEY", "") or "").strip()
        users_file = (env.get("PULSEAI_USERS_FILE", "") or "").strip()
        enabled = bool(api_key or users_file or production)
        secret = (env.get("PULSEAI_TOKEN_SECRET", "") or "").strip().encode("utf-8")
        generated = False
        if not secret:
            secret, generated = secrets.token_bytes(32), True
        mode = (env.get("PULSEAI_RATE_LIMIT", "auto") or "auto").strip().lower()
        if mode in ("1", "true", "yes", "on"):
            rate_limit = True
        elif mode in ("0", "false", "no", "off"):
            rate_limit = False
        else:
            rate_limit = enabled   # "auto": limits follow authentication, so open demo mode is never throttled
        return cls(
            enabled=enabled, production=production, api_key=api_key, users_file=users_file,
            token_secret=secret, token_secret_generated=generated,
            token_ttl_seconds=_env_int(env, "PULSEAI_TOKEN_TTL_SECONDS", 900, 60, 86400),
            max_body_bytes=_env_int(env, "PULSEAI_MAX_BODY_BYTES", 2 * 1024 * 1024, 1024, 64 * 1024 * 1024),
            max_predict_samples=_env_int(env, "PULSEAI_MAX_PREDICT_SAMPLES", 120 * 2000, 100, 10_000_000),
            rate_limit=rate_limit,
            predict_burst=_env_int(env, "PULSEAI_PREDICT_BURST", 10, 1, 10_000),
            predict_per_minute=_env_int(env, "PULSEAI_PREDICT_PER_MINUTE", 30, 1, 100_000),
            login_ip_burst=_env_int(env, "PULSEAI_LOGIN_IP_BURST", 10, 1, 10_000),
            login_ip_per_minute=_env_int(env, "PULSEAI_LOGIN_IP_PER_MINUTE", 20, 1, 100_000),
            login_max_failures=_env_int(env, "PULSEAI_LOGIN_MAX_FAILURES", 5, 1, 1000),
            login_failure_window_seconds=_env_int(env, "PULSEAI_LOGIN_FAILURE_WINDOW_SECONDS", 60, 1, 86400),
            ws_auth_timeout_seconds=_env_float(env, "PULSEAI_WS_AUTH_TIMEOUT_SECONDS", 5.0, 0.05, 60.0),
            trusted_proxy_hops=_env_int(env, "PULSEAI_TRUSTED_PROXY_HOPS", 0, 0, 5),
        )


def fastapi_kwargs(env: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    """Interactive docs and the OpenAPI schema are not served in production, or whenever auth is on
    (FastAPI mounts them outside the app-level role dependency, so the policy table cannot protect them)."""
    env = os.environ if env is None else env
    if ((env.get("PULSEAI_DEPLOYMENT_ENV", "") or "").strip().lower() == "production"
            or (env.get("PULSEAI_API_KEY", "") or "").strip() or (env.get("PULSEAI_USERS_FILE", "") or "").strip()):
        return {"docs_url": None, "redoc_url": None, "openapi_url": None}
    return {}


# ------------------------------------------------------------------------- tokens

_B64URL = re.compile(r"^[A-Za-z0-9_-]*$")
MAX_TOKEN_CHARS = 1024


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64u_decode(text: str) -> bytes:
    if not _B64URL.match(text):
        raise ValueError("not base64url")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


@dataclass
class Principal:
    username: str
    role: str
    method: str                      # "bearer" | "api_key" | "open"
    jti: Optional[str] = None
    exp: Optional[int] = None

    def expires_in(self, now: float) -> int:
        return max(0, int(self.exp - now)) if self.exp is not None else 0


OPEN_PRINCIPAL = Principal(OPEN_USERNAME, "admin", "open")


class TokenError(Exception):
    """Internal: a token failed verification. The reason is for logs and tests, never for clients."""


# -------------------------------------------------------------------------- service

AuditHook = Callable[[str, Dict[str, Any]], Any]


class AuthService:
    def __init__(self, config: AuthConfig, users: Optional[UserStore] = None,
                 *, clock: Callable[[], float] = time.time,
                 mono: Callable[[], float] = time.monotonic) -> None:
        self.config = config
        self._clock = clock
        if users is None and config.users_file:
            users = UserStore(config.users_file)
        self.users = users
        self.audit: Optional[AuditHook] = None
        self._revoked: Dict[str, int] = {}
        self._rev_lock = threading.Lock()
        self._dummy_hash: Optional[str] = None
        self._dummy_lock = threading.Lock()
        c = config
        self.login_failures = FailureThrottle(c.login_max_failures, c.login_failure_window_seconds, clock=mono)
        self.login_ip_bucket = KeyedTokenBucket(c.login_ip_burst, c.login_ip_per_minute / 60.0, clock=mono)
        self.predict_bucket = KeyedTokenBucket(c.predict_burst, c.predict_per_minute / 60.0, clock=mono)

    # ---- time, audit ----
    def now(self) -> float:
        return self._clock()

    def record(self, event: str, **payload: Any) -> None:
        if self.audit is None:
            return
        try:
            self.audit(event, payload)
        except Exception:  # an audit failure must not turn into an authentication outage
            logger.exception("audit hook failed for %s", event)

    def user_ref(self, username: str) -> str:
        return hmac.new(self.config.token_secret, b"user-ref|" + username.encode("utf-8", "replace"),
                        hashlib.sha256).hexdigest()[:16]

    # ---- policy ----
    def required_level(self, method: str, path: str) -> str:
        return policy_level(method, path)

    # ---- tokens ----
    def issue_token(self, username: str, role: str) -> Tuple[str, int]:
        exp = int(self.now()) + self.config.token_ttl_seconds
        payload = {"sub": username, "role": role, "exp": exp, "jti": secrets.token_urlsafe(16)}
        body = _b64u(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
        mac = hmac.new(self.config.token_secret, body.encode("ascii"), hashlib.sha256).digest()
        return f"{body}.{_b64u(mac)}", self.config.token_ttl_seconds

    def verify_token(self, token: str) -> Principal:
        """Return the principal for a valid token or raise TokenError."""
        if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_CHARS:
            raise TokenError("malformed")
        parts = token.split(".")
        if len(parts) != 2:
            raise TokenError("malformed")
        body, sig = parts
        try:
            sig_raw = _b64u_decode(sig)
            expected = hmac.new(self.config.token_secret, body.encode("ascii"), hashlib.sha256).digest()
            if not hmac.compare_digest(sig_raw, expected):
                raise TokenError("bad signature")
            payload = json.loads(_b64u_decode(body))
        except TokenError:
            raise
        except (ValueError, UnicodeError, binascii.Error):
            raise TokenError("malformed")
        if not isinstance(payload, dict):
            raise TokenError("malformed")
        sub, role, exp, jti = payload.get("sub"), payload.get("role"), payload.get("exp"), payload.get("jti")
        if (not isinstance(sub, str) or not 1 <= len(sub) <= 64 or role not in _RANK
                or not isinstance(exp, int) or isinstance(exp, bool) or not isinstance(jti, str) or not jti):
            raise TokenError("malformed")
        if exp <= self.now():
            raise TokenError("expired")
        if self.is_revoked(jti):
            raise TokenError("revoked")
        # A removed or demoted user loses access at once, not when the token runs out.
        user = self.users.get(sub) if self.users is not None else None
        if user is None:
            raise TokenError("unknown user")
        return Principal(sub, lower_role(role, user.role), "bearer", jti, exp)

    def revoke(self, jti: str, exp: int) -> None:
        now = self.now()
        with self._rev_lock:
            for k in [k for k, e in self._revoked.items() if e <= now]:
                del self._revoked[k]
            self._revoked[jti] = exp

    def is_revoked(self, jti: str) -> bool:
        with self._rev_lock:
            return jti in self._revoked

    # ---- credentials on a request ----
    def api_key_ok(self, supplied: str) -> bool:
        key = self.config.api_key
        if not key or not supplied:
            return False
        return hmac.compare_digest(hashlib.sha256(supplied.encode("utf-8", "replace")).digest(),
                                   hashlib.sha256(key.encode("utf-8")).digest())

    def principal_from_headers(self, headers: Mapping[str, str]) -> Optional[Principal]:
        """The principal named by the request headers, or None. Never raises."""
        authz = headers.get("authorization")
        if authz is not None:
            scheme, _, token = authz.partition(" ")
            if scheme.lower() != "bearer" or not token.strip():
                return None
            try:
                return self.verify_token(token.strip())
            except TokenError as exc:
                logger.info("bearer token refused: %s", exc)
                return None
        supplied = headers.get("x-api-key")
        if supplied is not None:
            return Principal(API_KEY_USERNAME, "operator", "api_key") if self.api_key_ok(supplied) else None
        return None

    def principal_from_ws_text(self, text: Any) -> Optional[Principal]:
        if not isinstance(text, str) or len(text) > 4096:
            return None
        try:
            msg = json.loads(text)
        except ValueError:
            return None
        if not isinstance(msg, dict) or msg.get("type") != "auth" or not isinstance(msg.get("token"), str):
            return None
        try:
            return self.verify_token(msg["token"])
        except TokenError as exc:
            logger.info("websocket token refused: %s", exc)
            return None

    # ---- login ----
    def _dummy(self) -> str:
        """A hash with the users' own cost parameters, to equalise unknown-user timing."""
        with self._dummy_lock:
            sample = self.users.any_hash() if self.users is not None else None
            parsed = parse_pw_hash(sample) if sample else None
            n, r, p = (parsed[0], parsed[1], parsed[2]) if parsed else (SCRYPT_N, SCRYPT_R, SCRYPT_P)
            if self._dummy_hash is None or parse_pw_hash(self._dummy_hash)[:3] != (n, r, p):  # type: ignore[index]
                self._dummy_hash = hash_password(secrets.token_urlsafe(12), n=n, r=r, p=p)
            return self._dummy_hash

    def check_credentials(self, username: str, password: str) -> Optional[User]:
        user = self.users.get(username) if self.users is not None else None
        stored = user.pw_hash if user is not None else self._dummy()
        ok = verify_password(password, stored)
        return user if (ok and user is not None) else None

    def client_ip(self, conn: HTTPConnection) -> str:
        hops = self.config.trusted_proxy_hops
        if hops > 0:
            fwd = [p.strip() for p in conn.headers.get("x-forwarded-for", "").split(",") if p.strip()]
            if len(fwd) >= hops:
                return fwd[-hops][:64]
        return (conn.client.host if conn.client else "unknown")[:64]


def get_service(app: Any) -> AuthService:
    return app.state.auth


# ------------------------------------------------------------------ HTTP dependency

def _unauthorized() -> HTTPException:
    return HTTPException(status_code=401, detail="Unauthorized", headers={"WWW-Authenticate": "Bearer"})


def _too_many(retry_after: int, detail: str = "too many requests") -> HTTPException:
    return HTTPException(status_code=429, detail=detail, headers={"Retry-After": str(retry_after)})


async def enforce_policy(conn: HTTPConnection) -> None:
    """Application-level dependency: authenticate, then check the route's required role."""
    if conn.scope["type"] != "http":
        return  # WebSockets authenticate with their first message (ws_handshake)
    svc = get_service(conn.app)
    route = conn.scope.get("route")
    path = getattr(route, "path", None) or conn.url.path
    method = conn.scope["method"]
    level = svc.required_level(method, path)
    if not svc.config.enabled:
        conn.state.principal = OPEN_PRINCIPAL
        return
    if path == "/metrics" and scrape_token_ok(conn.headers):
        conn.state.principal = None   # Prometheus: no user, and not a "token refused" line in the log every 15 seconds
        return
    principal = svc.principal_from_headers(conn.headers)
    if level == PUBLIC:
        conn.state.principal = principal  # None for an anonymous caller; never an error
        return
    if principal is None:
        raise _unauthorized()
    conn.state.principal = principal
    if role_rank(principal.role) < role_rank(level):
        svc.record("auth_forbidden", user=principal.username, role=principal.role,
                   method=method, route=path, required=level)
        raise HTTPException(status_code=403, detail="Forbidden")
    if svc.config.rate_limit and (method, path) in RATE_LIMITED:
        ok, retry = svc.predict_bucket.allow(principal.username)
        if not ok:
            raise _too_many(retry, "rate limit exceeded")


def shape_health(request: Request, full: Dict[str, Any]) -> Dict[str, Any]:
    """/api/health is open so the dashboard can learn whether it must sign in. Anonymous callers
    get only what a probe needs; signed-in callers (and development mode) get everything."""
    svc = get_service(request.app)
    principal = getattr(request.state, "principal", None)
    if principal is None:
        keep = ("status", "version", "algorithm", "regulatory_status")
        return {**{k: full[k] for k in keep if k in full}, "auth_required": True}
    return {**full, "auth_required": bool(svc.config.enabled)}


# ---------------------------------------------------------------------- /api/auth/*

router = APIRouter()


class LoginBody(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=MAX_PASSWORD_CHARS)


def _token_reply(svc: AuthService, username: str, role: str) -> Dict[str, Any]:
    token, ttl = svc.issue_token(username, role)
    return {"access_token": token, "token_type": "bearer", "role": role, "expires_in": ttl}


@router.post("/api/auth/login")
def login(body: LoginBody, request: Request) -> Dict[str, Any]:
    svc = get_service(request.app)
    if not svc.config.enabled:
        raise HTTPException(status_code=404, detail="authentication is not enabled")
    ip = svc.client_ip(request)
    if svc.config.rate_limit:
        ok, retry = svc.login_ip_bucket.allow(ip)
        if not ok:
            svc.record("auth_login_throttled", scope="ip", ip=ip)
            raise _too_many(retry, "too many login attempts")
    key = (body.username.strip().lower()[:64], ip)
    blocked, retry = svc.login_failures.check(key)
    if blocked:
        svc.record("auth_login_throttled", scope="user_ip", user_ref=svc.user_ref(key[0]), ip=ip)
        raise _too_many(retry, "too many login attempts")
    user = svc.check_credentials(body.username, body.password)
    if user is None:
        svc.login_failures.record_failure(key)
        known = svc.users is not None and svc.users.get(body.username) is not None
        # An unknown name may be a mistyped password, so it is logged as a keyed reference only.
        svc.record("auth_login_failed", ip=ip, **({"user": body.username} if known else {"user_ref": svc.user_ref(key[0])}))
        raise HTTPException(status_code=401, detail="invalid credentials")
    svc.login_failures.reset(key)
    svc.record("auth_login_ok", user=user.username, role=user.role, ip=ip)
    return _token_reply(svc, user.username, user.role)


def _session_principal(request: Request) -> Principal:
    p = getattr(request.state, "principal", None)
    if p is None:
        raise _unauthorized()
    return p


@router.get("/api/auth/me")
def me(request: Request) -> Dict[str, Any]:
    svc = get_service(request.app)
    p = _session_principal(request)
    return {"username": p.username, "role": p.role, "expires_in": p.expires_in(svc.now())}


@router.post("/api/auth/refresh")
def refresh(request: Request) -> Dict[str, Any]:
    svc = get_service(request.app)
    p = _session_principal(request)
    if p.method != "bearer" or p.jti is None or p.exp is None:
        raise HTTPException(status_code=400, detail="refresh needs a user token")
    svc.revoke(p.jti, p.exp)  # the old token stops working: a stolen copy cannot outlive the next refresh
    svc.record("auth_refresh", user=p.username, role=p.role)
    return _token_reply(svc, p.username, p.role)


@router.post("/api/auth/logout")
def logout(request: Request) -> Dict[str, Any]:
    svc = get_service(request.app)
    p = _session_principal(request)
    if p.method == "bearer" and p.jti is not None and p.exp is not None:
        svc.revoke(p.jti, p.exp)
        svc.record("auth_logout", user=p.username)
        return {"status": "logged_out"}
    return {"status": "no_session"}


# --------------------------------------------------------------------- WebSocket

CLOSE_UNAUTHORIZED = 4401


async def _close(websocket: WebSocket, code: int, reason: str) -> None:
    try:
        await websocket.close(code=code, reason=reason)
    except TypeError:  # a socket double that takes only the code
        try:
            await websocket.close(code=code)
        except Exception:
            pass
    except Exception:  # already closed by the peer
        pass


@dataclass
class WSSession:
    svc: AuthService
    principal: Principal

    def still_valid(self) -> bool:
        if not self.svc.config.enabled or self.principal.method == "open":
            return True
        p = self.principal
        if p.exp is None or p.jti is None or p.exp <= self.svc.now() or self.svc.is_revoked(p.jti):
            return False
        user = self.svc.users.get(p.username) if self.svc.users is not None else None
        return user is not None

    def poll_seconds(self) -> Optional[float]:
        """How long to wait for a message before re-checking the token (None: wait forever)."""
        if not self.svc.config.enabled or self.principal.exp is None:
            return None
        return max(0.05, min(5.0, self.principal.exp - self.svc.now()))


async def ws_handshake(websocket: WebSocket) -> Optional[WSSession]:
    """Accept the socket and, when auth is on, require ``{"type":"auth","token":...}`` first.

    Returns None when the socket was closed (code 4401). No secret is read from the URL.
    The socket is accepted before the check so the client can see the 4401 close code.
    """
    svc = get_service(websocket.app)
    await websocket.accept()
    if not svc.config.enabled:
        return WSSession(svc, OPEN_PRINCIPAL)
    try:
        msg = await asyncio.wait_for(websocket.receive(), timeout=svc.config.ws_auth_timeout_seconds)
    except asyncio.TimeoutError:
        await _close(websocket, CLOSE_UNAUTHORIZED, "auth timeout")
        return None
    except (WebSocketDisconnect, RuntimeError):
        return None
    if msg.get("type") == "websocket.disconnect":
        return None
    principal = svc.principal_from_ws_text(msg.get("text"))
    if principal is None:
        await _close(websocket, CLOSE_UNAUTHORIZED, "unauthorized")
        return None
    await websocket.send_text(json.dumps({"type": "auth_ok", "role": principal.role}))
    return WSSession(svc, principal)


async def ws_pump(websocket: WebSocket, session: "Optional[WSSession]",
                  guard: "Optional[Callable[[dict], Optional[int]]]" = None) -> None:
    """Read (and ignore) client messages until it disconnects.

    With auth on, the connection is closed with 4401 once its token expires, is revoked, or
    its user is removed. A client may send a new ``{"type":"auth","token":...}`` for the same
    user at any time to extend the session without reconnecting.

    ``guard(msg)`` (optional) sees every inbound message first and returns a WebSocket close code
    to end the connection (size and flood caps, A20), or None to carry on. ``session=None`` means
    no authentication layer (unit tests of the manager): only the guard applies.
    """
    svc = session.svc if session is not None else None
    recv: "Optional[asyncio.Future]" = None
    try:
        while True:
            if recv is None:
                recv = asyncio.ensure_future(websocket.receive())
            done, _ = await asyncio.wait({recv}, timeout=session.poll_seconds() if session is not None else None)
            if not done:
                if session is not None and not session.still_valid():
                    await _close(websocket, CLOSE_UNAUTHORIZED, "token expired")
                    return
                continue
            msg = recv.result()
            recv = None
            if msg.get("type") == "websocket.disconnect":
                raise WebSocketDisconnect(msg.get("code", 1000))
            if guard is not None:
                code = guard(msg)
                if code is not None:
                    await _close(websocket, code, "policy")
                    return
            text = msg.get("text")
            if svc is not None and svc.config.enabled and isinstance(text, str) and text.startswith("{") and '"auth"' in text[:64]:
                renewed = svc.principal_from_ws_text(text)
                if renewed is None or renewed.username != session.principal.username:
                    await _close(websocket, CLOSE_UNAUTHORIZED, "unauthorized")
                    return
                session.principal = renewed
                await websocket.send_text(json.dumps({"type": "auth_ok", "role": renewed.role}))
            elif session is not None and not session.still_valid():
                await _close(websocket, CLOSE_UNAUTHORIZED, "token expired")
                return
    finally:
        if recv is not None and not recv.done():
            recv.cancel()


# ------------------------------------------------------------ production start checks

def production_problems(cfg: AuthConfig, users: Optional[UserStore], allow_origins: Sequence[str],
                        env: Optional[Mapping[str, str]] = None) -> List[str]:
    """Everything that must be fixed before the API may start with PULSEAI_DEPLOYMENT_ENV=production."""
    if not cfg.production:
        return []
    env = os.environ if env is None else env
    problems: List[str] = []
    # Docker Compose reads `KEY=   # note` in an env file as the value "# note": a public string would
    # then be the API key, or an unset switch would read as set. Names only, never the value.
    commented = sorted(k for k, v in env.items()
                       if k.startswith(("PULSEAI_", "FIREBASE_", "CORS_")) and v.lstrip().startswith("# "))
    if commented:
        problems.append("these variables hold a comment instead of a value (put the comment on its own line in .env): "
                        + ", ".join(commented))
    if cfg.token_secret_generated or len(cfg.token_secret) < 32:
        problems.append("PULSEAI_TOKEN_SECRET is required in production and must be at least 32 bytes.")
    elif cfg.api_key and cfg.token_secret == cfg.api_key.encode("utf-8"):
        problems.append("PULSEAI_TOKEN_SECRET must differ from PULSEAI_API_KEY.")
    if not cfg.users_file and not cfg.api_key:
        problems.append("Set PULSEAI_USERS_FILE (dashboard users) and/or PULSEAI_API_KEY (machines) in production.")
    if cfg.api_key and len(cfg.api_key) < 16:
        problems.append("PULSEAI_API_KEY must be at least 16 characters in production.")
    if cfg.users_file:
        if users is None or len(users) == 0:
            problems.append("PULSEAI_USERS_FILE has no valid users (or cannot be read).")
        else:
            for name in users.usernames():
                u = users.get(name)
                parsed = parse_pw_hash(u.pw_hash) if u else None
                if parsed is not None and parsed[0] < PRODUCTION_MIN_N:
                    problems.append(f"user {name!r}: scrypt N below 2**14 is not accepted in production.")
        if users is not None and users.problems:
            logger.warning("users file problems: %s", "; ".join(users.problems))
        try:
            mode = stat.S_IMODE(os.stat(cfg.users_file).st_mode)
            if mode & 0o027:  # same rule as the device key file: 0640 lets a container read it through a group
                logger.warning("users file %s is too open (mode %o); use 0600, or 0640 with a group", cfg.users_file, mode)
        except OSError:
            pass
    if "*" in allow_origins:
        problems.append("CORS wildcard is not allowed in production.")
    try:
        if int((env.get("WEB_CONCURRENCY", "") or "1").strip() or "1") > 1:
            problems.append("WEB_CONCURRENCY > 1: token revocation and login throttles are per process; run one worker.")
    except ValueError:
        pass
    return problems


def describe_mode(cfg: AuthConfig) -> str:
    if not cfg.enabled:
        return "authentication DISABLED (development mode: every caller is treated as admin)"
    parts = []
    if cfg.users_file:
        parts.append("user sign-in")
    if cfg.api_key:
        parts.append("X-API-Key (operator)")
    if cfg.production and not parts:
        parts.append("nothing configured yet")
    return "authentication enabled: " + ", ".join(parts)
