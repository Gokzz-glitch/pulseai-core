# PulseAI API: authentication, authorization and request limits

Status: implemented in software (branch prod/A01-api-auth). **Not pen-tested, no MFA, no SSO, no password-reset UI.**
This document covers GAP-07 (shared API key embedded in the dashboard bundle). Claims here are limited to what the
tests under `tests/test_auth_*.py` exercise; nothing has been reviewed by an external security assessor.

Code: `backend/auth.py` (policy, passwords, tokens, WebSocket handshake, production checks), `backend/ratelimit.py`
(token bucket, failure throttle), `backend/http_limits.py` (security headers, body cap), `scripts/pulseai_users.py`
(users CLI), hunks in `backend/main.py`.

## Model

- **Dashboard users** sign in with `POST /api/auth/login` (`{"username","password"}`). Passwords are stored as scrypt
  hashes (N=2^17, r=8, p=1, 16-byte salt) in the JSON users file named by `PULSEAI_USERS_FILE`. The reply carries a
  bearer token `<payload>.<HMAC-SHA256>` (claims: sub, role, iat, exp, jti), sent as `Authorization: Bearer <token>`.
  Unknown user and wrong password return the same 401 body, and an unknown user still costs one scrypt run.
- **Machines** (device bridge, scripts) send `X-API-Key: <PULSEAI_API_KEY>`. That principal is role `operator`, never
  `admin`, and cannot refresh or hold a session. The key is compared in constant time.
- **WebSocket `/ws`**: the socket is accepted, then the first message must be `{"type":"auth","token":"..."}` within
  `PULSEAI_WS_AUTH_TIMEOUT_SECONDS` (default 5). Timeout, malformed message, bad/expired/revoked token: close code
  **4401**. The session is closed when its token expires or is revoked. No credential is read from the URL; the old
  `api_key` query parameter is gone, and URL credentials are ignored (tested).
- **Dev mode**: with none of `PULSEAI_API_KEY`, `PULSEAI_USERS_FILE`, `PULSEAI_DEPLOYMENT_ENV=production` set, auth is
  off, every caller is `admin`, rate limits are off. This is for local development only; the startup log says so.
- **Fail closed**: one application-level dependency (`auth.enforce_policy`) checks every HTTP route against
  `auth.ROUTE_POLICY`. A route missing from the table needs `admin`. A test asserts every route in the app has an
  expected level.

## Role matrix (viewer < operator < admin)

| Route | Minimum role |
|---|---|
| `GET /health`, `GET /api/health` | public (anonymous gets a minimal body; signed-in callers get the full body) |
| `POST /api/auth/login` | public |
| `GET /api/auth/me`, `POST /api/auth/refresh`, `POST /api/auth/logout` | viewer |
| `GET /api/ecg`, `GET /api/diagnostic`, `GET /api/privacy/notice` | viewer |
| `POST /api/predict`, `POST /api/patient`, `/api/consent*`, `POST /api/source`, `/api/replay*`, `/api/config/*`, `POST /api/simulation/mode`, `POST /api/ingest` | operator |
| `GET /api/audit/recent`, `POST /api/privacy/erase`, `POST /api/firebase/publish-benchmark` | admin |
| `/ws` | any valid token (first-message auth) |

Source of the assignments: CONTRACTS C1 in the readiness-round briefs. Privacy and consent routes belong to other
workstreams; they have levels here so they are protected as soon as they exist.

## Limits and protections

- **Login throttle**: 5 failures per minute per (username, client IP) -> 429 with `Retry-After`; throttled attempts do
  not extend the block. Separate per-IP token bucket on login (burst 10, 20/min).
- **Predict token bucket** per principal (burst 10, 30/min) on `POST /api/predict`; unauthenticated calls do not
  consume it. Follows authentication by default (`PULSEAI_RATE_LIMIT=auto`).
- **Body cap**: default 2 MiB (`PULSEAI_MAX_BODY_BYTES`), 8 KiB on `/api/auth/*`; enforced on declared
  `Content-Length` and on chunked bodies while reading -> 413 (400 for a malformed length).
- **Consent** on `/api/predict`: production needs a `consent_id` from `POST /api/consent`; without a valid one the call is refused (403
  `consent_required`) before the strip is read. If the consent is withdrawn during analysis the result is dropped. Development accepts
  calls without a consent id (synthetic and public strips only) but refuses a bad one.
- **Input bounds** on `/api/predict`: at most `PULSEAI_MAX_PREDICT_SAMPLES` (default 240000), `fs` 100-2000 Hz, at most
  120 s of signal.
- **Response headers**: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`;
  on `/api/*` also `Cache-Control: no-store`, `Pragma: no-cache` and a `default-src 'none'` CSP; HSTS in production only.
- **Tokens**: TTL `PULSEAI_TOKEN_TTL_SECONDS` (default 900 s, clamped 60-86400); refresh retires the old token; logout
  revokes the jti; a removed or demoted user loses access on the next request (users file is re-read when it changes).
- **Audit**: login success/failure, forbidden, logout are written to the existing audit log (known users by name, unknown names only as a keyed hash reference)
  ; passwords, tokens and raw unknown usernames are not logged (tested).
- **Production startup checks** (`PULSEAI_DEPLOYMENT_ENV=production`): refuse to start without `PULSEAI_TOKEN_SECRET`
  (>= 32 bytes, different from the API key), without a users file or an API key (>= 16 chars), with an empty/unreadable
  users file, with scrypt N below 2^14, with a CORS wildcard, or with `WEB_CONCURRENCY > 1`. OpenAPI/docs pages are off
  in production.

## Environment variables

`PULSEAI_API_KEY`, `PULSEAI_USERS_FILE`, `PULSEAI_TOKEN_SECRET`, `PULSEAI_TOKEN_TTL_SECONDS`, `PULSEAI_MAX_BODY_BYTES`,
`PULSEAI_MAX_PREDICT_SAMPLES`, `PULSEAI_RATE_LIMIT` (auto|on|off), `PULSEAI_PREDICT_BURST`, `PULSEAI_PREDICT_PER_MINUTE`,
`PULSEAI_LOGIN_IP_BURST`, `PULSEAI_LOGIN_IP_PER_MINUTE`, `PULSEAI_LOGIN_MAX_FAILURES`,
`PULSEAI_LOGIN_FAILURE_WINDOW_SECONDS`, `PULSEAI_WS_AUTH_TIMEOUT_SECONDS`, `PULSEAI_TRUSTED_PROXY_HOPS`
(client IP from X-Forwarded-For; default 0 = ignore the header), `PULSEAI_DEPLOYMENT_ENV`.

## Operating the users file

```
python scripts/pulseai_users.py --file users.json add alice --role operator   # prompts twice, no echo
python scripts/pulseai_users.py --file users.json list
python scripts/pulseai_users.py --file users.json remove alice
```
Passwords need >= 12 characters and must differ from the username. The file is written 0600 via atomic rename; a file that is already 0640 keeps that mode and its group.
With the Docker stack use `deploy/scripts/users.sh add|list|remove` instead: it runs the same tool in the backend image on
`deploy/secrets/api/users.json`, and a removal takes effect on the next request without a restart.

## What this does NOT do (honest limits)

- **Single process only.** Token revocation, login throttles and rate-limit buckets live in memory: they reset on
  restart and are not shared between workers (production start refuses `WEB_CONCURRENCY > 1`).
- **Revocation is in-memory**: a restart forgets revoked tokens until they expire (max TTL 24 h; default 15 min).
- **No MFA, no SSO/OIDC, no password-reset or self-service password-change UI**, no account lockout beyond the throttle,
  no password-breach check, no password rotation policy.
- **Bearer tokens in browser storage** are exposed to any XSS in the dashboard; the dashboard side is outside this
  workstream. The dashboard must stop embedding `PULSEAI_API_KEY` in its bundle (frontend change, not done here).
- **TLS is not terminated here**; HSTS only helps behind HTTPS. Reverse-proxy configuration belongs to deployment.
- scrypt parameters follow general OWASP guidance as recalled by the author; they were not re-checked against the
  current OWASP text in this round. Not pen-tested; no external review.
- Rate limiting by client IP trusts `X-Forwarded-For` only when `PULSEAI_TRUSTED_PROXY_HOPS` > 0.
