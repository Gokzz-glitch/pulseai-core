"""Auth building blocks without HTTP: scrypt hashes, tokens, users file, rate-limit primitives, config."""
import base64
import json
import os
import re

import pytest

import auth
from auth_helpers import PASSWORDS, ROLE_OF, SECRET, Clock, make_service, user_mapping
from ratelimit import FailureThrottle, KeyedTokenBucket


# ------------------------------------------------------------------ passwords

def test_scrypt_wrapper_matches_rfc7914_vector():
    # RFC 7914 section 12, second vector (recalled, not fetched: if this fails, check the vector first).
    got = auth._scrypt("password", b"NaCl", 1024, 8, 16, 64)
    assert got.hex() == ("fdbabe1c9d3472007856e7190d01e9fe7c6ad7cbc8237830e77376634b373162"
                         "2eaf30d92e22a3886ff109279d9830dac727afb94a83ee6d8360cbdfa2cc0640")


def test_hash_format_and_roundtrip():
    h = auth.hash_password("correct horse battery", n=2 ** 10)
    assert re.fullmatch(r"scrypt\$1024\$8\$1\$[A-Za-z0-9+/=]+\$[A-Za-z0-9+/=]+", h)
    assert auth.verify_password("correct horse battery", h)
    assert not auth.verify_password("correct horse batter", h)
    assert not auth.verify_password("", h)
    assert auth.hash_password("correct horse battery", n=2 ** 10) != h  # random salt each time


def test_unicode_password_roundtrip():
    h = auth.hash_password("pässwörd-密码-🔑-123", n=2 ** 10)
    assert auth.verify_password("pässwörd-密码-🔑-123", h)
    assert not auth.verify_password("passwörd-密码-🔑-123", h)


@pytest.mark.parametrize("stored", [
    None, "", 12345, "scrypt", "scrypt$1024$8$1$AAAA", "bcrypt$1024$8$1$AAAAAAAAAAAA$AAAAAAAAAAAAAAAAAAAAAA==",
    "scrypt$1000$8$1$" + base64.b64encode(b"s" * 16).decode() + "$" + base64.b64encode(b"h" * 32).decode(),   # N not 2**k
    "scrypt$2048$8$1$!!!!$!!!!",
    "scrypt$" + str(2 ** 22) + "$8$1$" + base64.b64encode(b"s" * 16).decode() + "$" + base64.b64encode(b"h" * 32).decode(),
    "scrypt$1024$64$1$" + base64.b64encode(b"s" * 16).decode() + "$" + base64.b64encode(b"h" * 32).decode(),
    "x" * 600,
])
def test_malformed_or_out_of_bounds_hash_is_a_failure_not_an_exception(stored):
    assert auth.verify_password("anything", stored) is False


def test_hash_password_refuses_out_of_range_cost():
    with pytest.raises(ValueError):
        auth.hash_password("x" * 12, n=2 ** 4)
    with pytest.raises(ValueError):
        auth.hash_password("x" * 12, n=2 ** 20)
    with pytest.raises(ValueError):
        auth.hash_password("x" * 12, n=3000)


def test_overlong_password_is_refused_before_hashing():
    h = auth.hash_password("a" * 12, n=2 ** 10)
    assert auth.verify_password("a" * (auth.MAX_PASSWORD_CHARS + 1), h) is False


# --------------------------------------------------------------------- tokens

def test_token_shape_and_claims():
    svc = make_service()
    token, ttl = svc.issue_token("oscar", "operator")
    body, sig = token.split(".")
    assert ttl == 900
    claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    assert set(claims) == {"sub", "role", "exp", "jti"}
    assert claims["sub"] == "oscar" and claims["role"] == "operator" and claims["exp"] == 1_000_000 + 900
    assert "=" not in token and "+" not in token and "/" not in token
    p = svc.verify_token(token)
    assert (p.username, p.role, p.method) == ("oscar", "operator", "bearer")


def test_token_jti_is_unique():
    svc = make_service()
    assert len({svc.verify_token(svc.issue_token("vera", "viewer")[0]).jti for _ in range(20)}) == 20


def _tamper_payload(token: str, **changes) -> str:
    body, sig = token.split(".")
    claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    claims.update(changes)
    new = base64.urlsafe_b64encode(json.dumps(claims, separators=(",", ":"), sort_keys=True).encode()).rstrip(b"=").decode()
    return f"{new}.{sig}"  # old signature kept: this is what an attacker without the secret can do


@pytest.mark.parametrize("make_bad", [
    lambda t: _tamper_payload(t, role="admin"),
    lambda t: _tamper_payload(t, sub="alice"),
    lambda t: _tamper_payload(t, exp=2_000_000_000),
    lambda t: t[:-2] + ("AA" if not t.endswith("AA") else "BB"),   # flipped signature tail
    lambda t: t + "A",                                               # extra signature char
    lambda t: t + "!",                                               # outside the base64url alphabet
    lambda t: t.split(".")[0],                                       # signature missing
    lambda t: t + ".extra",                                          # third segment
    lambda t: "",
    lambda t: "a." + t.split(".")[1],
    lambda t: "A" * 5000,
])
def test_tampered_or_malformed_tokens_are_refused(make_bad):
    svc = make_service()
    good, _ = svc.issue_token("vera", "viewer")
    svc.verify_token(good)
    with pytest.raises(auth.TokenError):
        svc.verify_token(make_bad(good))


def test_token_signed_with_another_secret_is_refused():
    other = make_service(token_secret=b"z" * 32)
    token, _ = other.issue_token("alice", "admin")
    with pytest.raises(auth.TokenError, match="bad signature"):
        make_service().verify_token(token)


def test_expired_token_is_refused_at_exactly_exp():
    wall = Clock()
    svc = make_service(wall=wall)
    token, ttl = svc.issue_token("vera", "viewer")
    wall.advance(ttl - 1)
    svc.verify_token(token)
    wall.advance(1)
    with pytest.raises(auth.TokenError, match="expired"):
        svc.verify_token(token)


def test_revoked_token_is_refused_and_revocations_are_pruned():
    wall = Clock()
    svc = make_service(wall=wall)
    token, ttl = svc.issue_token("vera", "viewer")
    p = svc.verify_token(token)
    svc.revoke(p.jti, p.exp)
    with pytest.raises(auth.TokenError, match="revoked"):
        svc.verify_token(token)
    wall.advance(ttl + 1)
    other, _ = svc.issue_token("vera", "viewer")
    q = svc.verify_token(other)
    svc.revoke(q.jti, q.exp)  # pruning happens on revoke: the expired entry is gone
    assert len(svc._revoked) == 1


def test_unknown_user_token_is_refused():
    svc = make_service()
    token, _ = svc.issue_token("mallory", "admin")
    with pytest.raises(auth.TokenError, match="unknown user"):
        svc.verify_token(token)


def test_demoted_user_gets_the_lower_role():
    users = auth.UserStore(mapping={"oscar": {"pw_hash": user_mapping()["oscar"]["pw_hash"], "role": "viewer"}})
    svc = make_service(users=users)
    token, _ = svc.issue_token("oscar", "admin")   # token minted before the demotion
    assert svc.verify_token(token).role == "viewer"


def test_header_parsing():
    svc = make_service()
    token, _ = svc.issue_token("oscar", "operator")
    ok = svc.principal_from_headers({"authorization": f"Bearer {token}"})
    assert ok and ok.username == "oscar"
    assert svc.principal_from_headers({"authorization": f"bearer {token}"}).username == "oscar"
    assert svc.principal_from_headers({"authorization": f"Basic {token}"}) is None
    assert svc.principal_from_headers({"authorization": "Bearer "}) is None
    assert svc.principal_from_headers({"authorization": "Bearer nope"}) is None
    key = svc.principal_from_headers({"x-api-key": svc.config.api_key})
    assert (key.username, key.role, key.method) == (auth.API_KEY_USERNAME, "operator", "api_key")
    assert svc.principal_from_headers({"x-api-key": "wrong"}) is None
    assert svc.principal_from_headers({}) is None
    # A bad bearer is not rescued by a good API key: the request is refused.
    assert svc.principal_from_headers({"authorization": "Bearer nope", "x-api-key": svc.config.api_key}) is None


def test_api_key_never_grants_admin():
    svc = make_service()
    principal = svc.principal_from_headers({"x-api-key": svc.config.api_key})
    assert auth.role_rank(principal.role) < auth.role_rank("admin")


def test_api_key_not_configured_means_header_is_ignored():
    svc = make_service(api_key="")
    assert svc.principal_from_headers({"x-api-key": ""}) is None
    assert svc.principal_from_headers({"x-api-key": "anything"}) is None


# ---------------------------------------------------------------- users file

def test_user_store_skips_bad_entries_and_never_grants_them(tmp_path):
    good = user_mapping()["oscar"]["pw_hash"]
    path = tmp_path / "users.json"
    path.write_text(json.dumps({
        "ok": {"pw_hash": good, "role": "operator"},
        "bad_role": {"pw_hash": good, "role": "root"},
        "bad_hash": {"pw_hash": "plaintext", "role": "viewer"},
        "not_obj": "x",
        "": {"pw_hash": good, "role": "viewer"},
    }))
    store = auth.UserStore(str(path))
    assert store.usernames() == ["ok"]
    assert len(store.problems) == 4
    assert store.get("bad_role") is None and store.get("bad_hash") is None


def test_user_store_reloads_on_change_and_keeps_last_good_on_corruption(tmp_path):
    mono = Clock(0.0)
    path = tmp_path / "users.json"
    h = user_mapping()["vera"]["pw_hash"]
    path.write_text(json.dumps({"vera": {"pw_hash": h, "role": "viewer"}}))
    store = auth.UserStore(str(path), clock=mono)
    assert store.get("vera") is not None
    path.write_text(json.dumps({"vera": {"pw_hash": h, "role": "viewer"}, "zed": {"pw_hash": h, "role": "admin"}}))
    assert store.get("zed") is None          # re-check is rate limited to once a second
    mono.advance(1.5)
    assert store.get("zed") is not None
    path.write_text("{ this is not json")
    mono.advance(1.5)
    assert store.get("zed") is not None      # last good set stays in force
    path.write_text(json.dumps({"zed": {"pw_hash": h, "role": "admin"}}))
    mono.advance(1.5)
    assert store.get("vera") is None and store.get("zed") is not None


def test_user_store_missing_file_is_empty_not_a_crash(tmp_path):
    store = auth.UserStore(str(tmp_path / "nope.json"))
    assert len(store) == 0 and store.get("x") is None and store.problems


# ----------------------------------------------------------- rate-limit primitives

def test_token_bucket_burst_then_refill():
    clk = Clock(0.0)
    b = KeyedTokenBucket(capacity=3, refill_per_second=1.0, clock=clk)
    assert [b.allow("k")[0] for _ in range(3)] == [True, True, True]
    ok, retry = b.allow("k")
    assert not ok and retry == 1
    assert b.allow("other")[0]                 # keys are independent
    clk.advance(1.0)
    assert b.allow("k")[0] and not b.allow("k")[0]
    clk.advance(100)
    assert [b.allow("k")[0] for _ in range(4)] == [True, True, True, False]   # never above capacity


def test_token_bucket_retry_after_reflects_slow_refill():
    clk = Clock(0.0)
    b = KeyedTokenBucket(capacity=1, refill_per_second=1 / 30, clock=clk)
    assert b.allow("k")[0]
    ok, retry = b.allow("k")
    assert not ok and retry == 30


def test_token_bucket_memory_is_bounded():
    b = KeyedTokenBucket(capacity=2, refill_per_second=1.0, clock=Clock(0.0), max_keys=100)
    for i in range(1000):
        b.allow(f"ip-{i}")
    assert len(b) <= 100


def test_failure_throttle_blocks_then_expires_and_hammering_does_not_extend_it():
    clk = Clock(0.0)
    t = FailureThrottle(max_failures=3, window_seconds=60, clock=clk)
    key = ("alice", "10.0.0.1")
    for _ in range(3):
        assert t.check(key) == (False, 0)
        t.record_failure(key)
        clk.advance(1)
    blocked, retry = t.check(key)
    assert blocked and 55 <= retry <= 60
    for _ in range(50):                        # attempts while blocked are not recorded by callers
        assert t.check(key)[0]
    clk.advance(retry)
    assert t.check(key) == (False, 0)


def test_failure_throttle_reset_and_independent_keys_and_bound():
    clk = Clock(0.0)
    t = FailureThrottle(max_failures=2, window_seconds=60, clock=clk, max_keys=50)
    t.record_failure("a"); t.record_failure("a")
    assert t.check("a")[0] and not t.check("b")[0]
    t.reset("a")
    assert not t.check("a")[0]
    for i in range(500):
        t.record_failure(f"k{i}")
    assert len(t) <= 50


@pytest.mark.parametrize("bad", [dict(capacity=0, refill_per_second=1), dict(capacity=1, refill_per_second=0)])
def test_bucket_rejects_nonsense_parameters(bad):
    with pytest.raises(ValueError):
        KeyedTokenBucket(**bad)


# ------------------------------------------------------------------- config

def test_auth_enabled_rule():
    assert not auth.AuthConfig.from_env({}).enabled
    assert auth.AuthConfig.from_env({"PULSEAI_API_KEY": "k"}).enabled
    assert auth.AuthConfig.from_env({"PULSEAI_USERS_FILE": "/x"}).enabled
    assert auth.AuthConfig.from_env({"PULSEAI_DEPLOYMENT_ENV": "production"}).enabled
    assert not auth.AuthConfig.from_env({"PULSEAI_DEPLOYMENT_ENV": "development"}).enabled


def test_rate_limit_follows_auth_unless_forced():
    assert not auth.AuthConfig.from_env({}).rate_limit
    assert auth.AuthConfig.from_env({"PULSEAI_API_KEY": "k"}).rate_limit
    assert auth.AuthConfig.from_env({"PULSEAI_RATE_LIMIT": "1"}).rate_limit
    assert not auth.AuthConfig.from_env({"PULSEAI_API_KEY": "k", "PULSEAI_RATE_LIMIT": "off"}).rate_limit


def test_config_knobs_are_parsed_clamped_and_forgiving():
    cfg = auth.AuthConfig.from_env({
        "PULSEAI_TOKEN_TTL_SECONDS": "1", "PULSEAI_MAX_BODY_BYTES": "banana", "PULSEAI_PREDICT_BURST": "7",
        "PULSEAI_LOGIN_MAX_FAILURES": "99999", "PULSEAI_WS_AUTH_TIMEOUT_SECONDS": "nan",
        "PULSEAI_TRUSTED_PROXY_HOPS": "2", "PULSEAI_TOKEN_SECRET": "  " + "q" * 40 + "  "})
    assert cfg.token_ttl_seconds == 60                       # clamped up
    assert cfg.max_body_bytes == 2 * 1024 * 1024             # unparsable -> default
    assert cfg.predict_burst == 7 and cfg.login_max_failures == 1000
    assert cfg.ws_auth_timeout_seconds == 5.0                # NaN -> default
    assert cfg.trusted_proxy_hops == 2
    assert cfg.token_secret == b"q" * 40 and not cfg.token_secret_generated


def test_missing_secret_generates_an_ephemeral_one():
    a, b = auth.AuthConfig.from_env({}), auth.AuthConfig.from_env({})
    assert a.token_secret_generated and len(a.token_secret) == 32 and a.token_secret != b.token_secret


def test_docs_are_off_in_production_only():
    assert auth.fastapi_kwargs({"PULSEAI_DEPLOYMENT_ENV": "production"}) == {"docs_url": None, "redoc_url": None, "openapi_url": None}
    assert auth.fastapi_kwargs({}) == {}


# ---------------------------------------------------------- production checks

def _good_prod_env(tmp_path):
    users_file = tmp_path / "users.json"
    users_file.write_text(json.dumps({u: {"pw_hash": auth.hash_password(p, n=2 ** 14), "role": ROLE_OF[u]}
                                      for u, p in PASSWORDS.items()}))
    os.chmod(users_file, 0o600)
    env = {"PULSEAI_DEPLOYMENT_ENV": "production", "PULSEAI_TOKEN_SECRET": "t" * 40,
           "PULSEAI_USERS_FILE": str(users_file), "PULSEAI_API_KEY": "m" * 24}
    cfg = auth.AuthConfig.from_env(env)
    return env, cfg, auth.UserStore(str(users_file))


def test_production_checks_pass_for_a_good_config(tmp_path):
    env, cfg, users = _good_prod_env(tmp_path)
    assert auth.production_problems(cfg, users, ["https://dash.example"], env) == []


def test_production_refuses_a_value_that_is_the_comment_after_it(tmp_path):
    """`NAME=   # text` in a Docker env file gives the value `# text`: a public string as a secret."""
    env, cfg, users = _good_prod_env(tmp_path)
    env["PULSEAI_MQTT_PASSWORD"] = "# broker password of the backend"
    (problem,) = auth.production_problems(cfg, users, ["https://dash.example"], env)
    assert "PULSEAI_MQTT_PASSWORD" in problem and "broker password" not in problem


@pytest.mark.skipif(os.name != "posix", reason="POSIX modes")
@pytest.mark.parametrize("mode,warns", [(0o600, False), (0o640, False), (0o644, True), (0o660, True)])
def test_users_file_mode_warning(tmp_path, caplog, mode, warns):
    env, cfg, users = _good_prod_env(tmp_path)
    os.chmod(cfg.users_file, mode)
    auth.production_problems(cfg, users, ["https://dash.example"], env)
    assert ("too open" in caplog.text) is warns


def test_production_checks_are_off_in_development():
    cfg = auth.AuthConfig.from_env({})
    assert auth.production_problems(cfg, None, ["*"], {}) == []


@pytest.mark.parametrize("change,expect", [
    ({"PULSEAI_TOKEN_SECRET": ""}, "PULSEAI_TOKEN_SECRET"),
    ({"PULSEAI_TOKEN_SECRET": "t" * 31}, "PULSEAI_TOKEN_SECRET"),
    ({"PULSEAI_TOKEN_SECRET": "m" * 24 + "mmmmmmmm"}, None),        # 32 bytes: fine on its own
    ({"PULSEAI_API_KEY": "short"}, "at least 16"),
    ({"PULSEAI_API_KEY": "t" * 40}, "must differ"),
    ({"PULSEAI_USERS_FILE": "", "PULSEAI_API_KEY": ""}, "PULSEAI_USERS_FILE"),
    ({"WEB_CONCURRENCY": "4"}, "one worker"),
])
def test_production_refuses_unsafe_settings(tmp_path, change, expect):
    env, _, _ = _good_prod_env(tmp_path)
    env.update(change)
    cfg = auth.AuthConfig.from_env(env)
    users = auth.UserStore(cfg.users_file) if cfg.users_file else None
    problems = auth.production_problems(cfg, users, ["https://dash.example"], env)
    if expect is None:
        assert problems == []
    else:
        assert any(expect in p for p in problems), problems


def test_production_refuses_wildcard_cors_empty_users_and_weak_hashes(tmp_path):
    env, cfg, users = _good_prod_env(tmp_path)
    assert any("CORS" in p for p in auth.production_problems(cfg, users, ["*"], env))
    empty = tmp_path / "empty.json"
    empty.write_text("{}")
    env2 = {**env, "PULSEAI_USERS_FILE": str(empty)}
    cfg2 = auth.AuthConfig.from_env(env2)
    assert any("no valid users" in p for p in auth.production_problems(cfg2, auth.UserStore(str(empty)), ["https://x"], env2))
    weak = tmp_path / "weak.json"
    weak.write_text(json.dumps(user_mapping()))   # N=2**10
    env3 = {**env, "PULSEAI_USERS_FILE": str(weak)}
    cfg3 = auth.AuthConfig.from_env(env3)
    assert any("2**14" in p for p in auth.production_problems(cfg3, auth.UserStore(str(weak)), ["https://x"], env3))
    missing = {**env, "PULSEAI_USERS_FILE": str(tmp_path / "gone.json")}
    cfg4 = auth.AuthConfig.from_env(missing)
    assert any("no valid users" in p for p in auth.production_problems(cfg4, auth.UserStore(cfg4.users_file), ["https://x"], missing))


def test_secret_constant_is_long_enough_for_the_helpers():
    assert len(SECRET) >= 32
