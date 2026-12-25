# 01. Data flow and trust boundaries

Status: DRAFT, written for the owner and for a future reviewer. Everything below describes the repository at the
head of `prod/readiness-2026-12-21` (commit e5b84ca) after the wave-1 hardening. "Implemented" means code exists and
a named automated test exercises it. It does not mean the control was reviewed by anyone outside the project, tested
on hardware, or run against a real deployment. The residual-risk list is in [04-residual-risk.md](04-residual-risk.md).

Product scope (decided by the owner, not re-opened here): single-lead ECG AF spot-check screen, no alarms, no
monitoring claim. See `docs/regulatory/intended-use.md`.

## 1. Data-flow diagram

```mermaid
flowchart LR
  subgraph TB1["TB1: radio and network between device and broker (untrusted)"]
    DEV["ESP32 + AD8232<br/>per-device HMAC key,<br/>MQTT user/password"]
    WIFI(("Wi-Fi / LAN / internet"))
  end
  subgraph HOST["Single Docker host (TB5 inside it: volumes and key files)"]
    BRK["Mosquitto broker<br/>TLS 8883, ACL"]
    subgraph BE["Backend process (single worker)"]
      ING["ingestion: frame parser,<br/>device_auth, timing"]
      RHY["rhythm analysis (frozen)"]
      API["FastAPI: REST + /ws<br/>auth, roles, limits"]
      AUD["audit chain, receipts,<br/>consent ledger"]
      REL["release manifest check"]
    end
    PRX["Caddy (TLS) -> nginx frontend<br/>same-origin /api and /ws"]
    VOL[("named volumes:<br/>audit, anchor, consent")]
    KEYS[["key files: users, device keys,<br/>token secret, receipt key"]]
  end
  BR["Browser: React dashboard<br/>token in memory only"]
  FB[("Firebase RTDB<br/>optional, off by default")]
  subgraph TB6["TB6: build and release path"]
    GIT["git + CI + lockfiles + SBOM job"]
    MAN["release/manifest.json<br/>(+ optional signature)"]
  end
  DEV -- "F1 MQTT/TLS, frame v2 + MAC" --> WIFI --> BRK
  BRK -- "F2 subscribe pulseai/+/ecg" --> ING --> RHY --> API
  BR -- "F4 HTTPS REST, bearer token" --> PRX --> API
  API -- "F5 WebSocket (first-message auth)" --> BR
  API -- "F6 append" --> AUD --> VOL
  KEYS -. "read at start / hot reload" .-> BE
  API -- "F7 summaries (consent + acknowledgement)" --> FB
  FB -. "F7b listener, log only" .-> API
  GIT --> MAN -. "F9 verified at startup" .-> REL
```

Reading the diagram: solid arrows carry ECG-derived data or requests; dashed arrows carry configuration, keys or
integrity evidence. Other ingress paths that are not drawn: `POST /api/ingest` and `POST /api/predict` (they enter
at TB3 and need role `operator`), a local serial source (physical USB, no network), and an offline replay pack
(`docs/adr/0002-offline-replay-demo.md`). Legacy unsequenced samples are accepted only in development.

## 2. Assets

| ID | Asset | Where it lives | Why it matters |
|---|---|---|---|
| A1 | ECG samples and strips (health data) | device RAM, MQTT in flight, backend memory; not persisted by the broker (`persistence false`); not written to the audit chain | confidentiality (DPDP personal data), integrity (wrong strip, wrong result) |
| A2 | Analysis result (closed category set, bpm, quality flag) | backend memory, `/ws`, `GET /api/ecg`, optional Firebase summary | integrity: a false result is a patient-safety issue (HAZ-002..005) |
| A3 | Per-device HMAC key (32 bytes) | device flash (`secrets.h`, gitignored), backend device key file | forging frames for that device; no secure element, so flash dump yields the key |
| A4 | User password hashes, token secret, machine API key | users file, environment | account takeover, token forgery |
| A5 | Audit chain, receipts, receipt HMAC key | audit volume, anchor volume or off-box sink | accountability; silent truncation is HAZ-029/HAZ-041 |
| A6 | Consent ledger | consent volume | proof of consent and withdrawal (DPDP) |
| A7 | Algorithm code, `backend/rhythm_params.json`, release manifest and signing key | image, `release/manifest.json`, owner's key | silent change of the algorithm (HAZ-014, HAZ-042) |
| A8 | Broker credentials, CA private key, broker password file | `deploy/mosquitto/` (gitignored), operator | broker takeover or rogue broker |
| A9 | Firebase service-account key and database | file path in `FIREBASE_KEY_PATH`, Google-hosted project | cloud copy of summaries; outside this repository's control |
| A10 | Source, lockfiles, CI workflow, container base images | git, registries | supply-chain compromise (HAZ-016, HAZ-051) |

## 3. Data flows

| Flow | From -> to | Protocol and data | Authentication | Integrity / confidentiality | Key files and tests |
|---|---|---|---|---|---|
| F1 | ESP32 -> broker | MQTT 3.1.1 over TLS on 8883, JSON frame v2 batch (up to 200 samples, 2048 byte cap), topic `pulseai/<dev>/ecg` | MQTT username/password per device; HMAC-SHA256 tag (16 bytes) in the payload | TLS (server CA pinned in firmware, source level only); MAC over every measured field | `docs/protocol/frame-v2.md`, `hardware/AD8232_ESP32_MQTT.ino`, `deploy/mosquitto/mosquitto.conf` |
| F2 | broker -> backend | MQTT subscribe `pulseai/+/ecg` as user `pulseai-backend` | broker ACL (backend read-only) | MAC re-verified in the backend, topic must equal `dev`, per-device rate cap, boot-replay check | `backend/ingestion.py`, `backend/device_auth.py`, `backend/frames.py` |
| F3 | local serial / `POST /api/ingest` / `POST /api/predict` -> backend | samples as JSON or serial lines | role `operator` (HTTP); physical access (serial) | body cap, sample and rate bounds; legacy path refused in production unless opted in | `backend/auth.py`, `backend/http_limits.py`, `backend/input_guard.py` |
| F4 | browser -> Caddy -> nginx -> backend | HTTPS REST, JSON | bearer token (scrypt login), roles viewer < operator < admin; machine `X-API-Key` is capped at operator | TLS at Caddy; security headers at nginx and at the API | `docs/security/authn-authz.md`, `deploy/caddy/README.md`, `frontend/nginx.conf` |
| F5 | backend -> browser | WebSocket `/ws`, results and snapshots | first message `{"type":"auth","token":...}` within 5 s, else close 4401 | same TLS as F4; session closed at token expiry or revocation | `backend/auth.py` |
| F6 | backend -> disk | append-only hash-chained audit log, HMAC receipts, consent ledger | local process | chain + receipts; ledger holds opaque fields only | `docs/ops/audit-log.md`, `backend/audit_log.py`, `backend/privacy.py` |
| F7 | backend -> Firebase (optional) | prediction summary events and a benchmark report via `firebase-admin` | service-account key | TLS by the SDK; no raw ECG, gated by consent and acknowledgement | `backend/firebase_service.py` |
| F8 | operator -> CLI | `scripts/pulseai_users.py`, `scripts/provision_device.py`, `scripts/audit_verify.py` | OS account on the host | files written 0600 (0640 with a dedicated group in the Docker stack) by atomic rename | `docs/ops/broker.md` |
| F9 | git -> CI -> image -> host | lockfiles with hashes, SBOM job, release manifest, optional Ed25519 signature | repository access; owner's signing key (not yet generated) | hash check at install; manifest check at backend start | `docs/security/dependency-management.md`, `scripts/release_manifest.py`, `backend/release.py` |
| F10 | Prometheus -> backend `/metrics` | text exposition | loopback only, or bearer metrics token | no identifiers in series (tested) | `docs/ops/observability.md` |
| F10b | Alertmanager -> the receiver the owner names (Telegram, mail, webhook) | HTTPS or SMTP with STARTTLS | the receiver's token or password from a file | alert names and fixed texts only: no person, device or result | `deploy/monitoring/README.md` |

## 4. Trust boundaries

| ID | Boundary | Untrusted side | Trusted side (by assumption) | What must hold when data crosses |
|---|---|---|---|---|
| TB1 | Device and radio link to the broker | the radio environment, the Wi-Fi network, the internet path, anything holding a stolen MQTT password, and a captured device | the broker's TLS endpoint, the device while its flash is intact | server identity checked by the device; only authorised devices publish, each only to its own topic |
| TB2 | Broker to backend ingestion | every payload delivered by the broker, including payloads that passed the broker ACL | backend code after parsing and device authentication | payload is parsed with fixed bounds, MAC verified, topic bound to `dev`, rate-capped, only then analysed |
| TB3 | Browser and clients to the API (via Caddy and nginx) | all HTTP and WebSocket clients, including valid low-role users and the dashboard's own JavaScript environment | authenticated principal with a role | authentication, role check, body and rate limits, input bounds, response headers, audit of failures |
| TB4 | Backend to Firebase (optional) | the Google-hosted project, anyone with write access to it, the network path | the backend process | no identifiers or raw ECG leave; consent and acknowledgement gate; inbound values are not acted on |
| TB5 | Backend to host storage and operator tooling | other local users, backups, other containers, a compromised container | the host account that runs the stack | audit chain and receipts verified at start; key files permissioned; volumes separate and read-only where possible |
| TB6 | Build and release path | third-party packages, base images, the CI runner, a modified working tree | the owner's signing key and the reviewed commit | exact hashes at install, manifest verified at start, signature checked when required |

## 5. Assumptions (each one is a risk if wrong)

1. The operator starts the HTTPS entrance (profile `with-tls`, off by default) and does not publish the plain HTTP
   port instead. With its own certificate authority, the operator installs the root certificate on every client.
2. The host OS, Docker Engine and the owner's workstation are not compromised. Nothing here detects that.
3. Exactly one backend worker runs. Revocation, throttles, rate buckets and boot history are per-process.
4. The owner generates and keeps the keys listed in [04-residual-risk.md](04-residual-risk.md) (OG-05).
5. Clinicians enter the session subject; the system does not verify who is wearing the device.
