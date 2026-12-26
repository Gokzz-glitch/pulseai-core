# Observability (A12)

Scope: what the PULSEAI backend exposes so an operator can tell whether it is working. This is
operations telemetry for an AF spot-check screen. It is NOT a clinical alarm path: PULSEAI raises no
patient alarms, and nothing here should be wired to one.

Implementation: `backend/observability.py` (hooks in `backend/main.py` between the `# --- A12 ---`
markers). Tests: `tests/test_observability_*.py`. Alert rules: `deploy/alerts/prometheus-rules.yml`.
Prometheus and Alertmanager for the Docker stack: `deploy/monitoring/README.md`. Response procedures: `docs/ops/runbook.md`.

## Endpoints

| Endpoint | Purpose | Access |
|---|---|---|
| `GET /health`, `GET /api/health` | Liveness. Contract unchanged by A12. | open |
| `GET /ready` | Readiness: 200 `ready` or 503 `not_ready` with per-check detail. | open, no paths or secrets in the body |
| `GET /metrics` | Prometheus text format 0.0.4, hand-rolled, no new dependency. | see below |

`/ready` gating checks: `ingestion` (engine running, no dead task), `analysis` (no cycle stuck over 30 s;
cycles continue while samples arrive and the buffer is full), `audit` (file opens for append, at least
`PULSEAI_READY_MIN_FREE_MB` free, no append failure in the last 60 s), `config` (production safety checks
re-run, fitted rhythm parameters loaded). `data_flowing` is informational only: a switched-off device is a
data-stale alert, not an unready server.

`/metrics` access: direct loopback callers; a Bearer token equal to `PULSEAI_METRICS_TOKEN`; the admin role
(when the auth module marks `request.state.role == "admin"` or registers a checker via
`observability.set_admin_checker`); or everyone if `PULSEAI_METRICS_PUBLIC=1`. A request carrying proxy headers
(`X-Forwarded-For` and similar) is never treated as loopback, so a reverse proxy on the same host does not
open the endpoint. Default is closed (403).

Docker stack: the backend publishes no port and nginx passes on only `/api` and `/ws`, so `/ready` and `/metrics` cannot be
reached from the host. `deploy/compose.monitoring.yml` adds a Prometheus on the `app` network that reads them with the token
(`deploy/scripts/init-secrets.sh` makes it and gives Prometheus a copy) and an Alertmanager that sends the messages. It is a
separate file and off until you name it. Without it: `docker exec` (`docs/ops/runbook.md`).

## Request IDs and logs

- `X-Request-ID`: a sane inbound value (short, restricted charset) is kept, anything else is replaced by a
  generated id; the id is echoed in the response and attached to every log line emitted while handling it.
- Access log (logger `pulseai.access`): method, route TEMPLATE (never raw path values), status, duration, response
  size. No bodies, no query strings, no headers.
- Format: one JSON object per line (`PULSEAI_LOG_FORMAT=json`, default) or text; level `PULSEAI_LOG_LEVEL`.
- Redaction filter on every record (message, arguments, extras, tracebacks): ADC/sample arrays, patient ids,
  labels, ages, tokens, API keys, `Authorization` values and `api_key=`/`token=` query strings. Newlines in
  untrusted input cannot forge a second log line. Messages are capped at 2000 characters.
- Volume is bounded: repeated messages are rate limited per logger and level class, and the number of
  suppressed records is exported as `log_records_suppressed_total`. No per-sample logging at INFO.
- Redaction is pattern based. It is tested with hostile inputs but it is a safety net, not a licence to log
  identifiers: do not add new log statements that include patient data.

## Metric series

Label values are drawn from closed sets (route templates, status codes, fixed category and reason lists); each
metric folds new label values into `overflow` after 200 series.

| Metric | Type | Labels |
|---|---|---|
| `http_requests_total` | counter | route, method, status |
| `http_request_duration_seconds` | histogram | route |
| `http_requests_in_flight` | gauge | |
| `ws_clients`, `ws_clients_max` | gauge | (the cap is `PULSEAI_MAX_WS_CLIENTS`) |
| `ws_connections_total` | counter | outcome: accepted (signed in, got a place), rejected (sign-in refused, cap reached) |
| `analysis_total` | counter | category (result categories plus `not_analysed`) |
| `analysis_duration_seconds` | histogram | |
| `analysis_errors_total` | counter | (also counts a crash that the input guard turned into "poor recording") |
| `analysis_inflight` | gauge | |
| `seconds_since_last_analysis` | gauge | |
| `strips_rejected_total` | counter | reason (closed list in `observability.REJECT_REASONS`) |
| `leads_off`, `leads_off_events_total` | gauge, counter | |
| `seconds_since_last_sample` | gauge | (single samples and accepted device frames; a refused frame does not count) |
| `mqtt_connected` | gauge | |
| `ingest_source_info` | gauge | source |
| `audit_chain_ok`, `audit_chain_age_seconds`, `audit_records` | gauge | |
| `audit_writable`, `audit_append_failures_total` | gauge, counter | |
| `ready` | gauge | |
| `build_info` | gauge | version, algorithm_version, environment |
| `log_records_suppressed_total` | counter | |
| `process_*` | gauge/counter | resident memory, CPU seconds, start time |

`audit_chain_ok` re-verifies the hash chain at most once per 60 s (more for large files), so a scrape does not
re-read the log each time. A chain break can therefore take up to that long to show.

Measured scrape cost: 0.28 ms per render (300-record audit log, cached; printed by
`pytest -s tests/test_observability_metrics.py::test_audit_check_is_cached_and_scrape_is_cheap`, one machine, one run;
the test asserts under 25 ms).

## SLO suggestions (proposals, not measured commitments)

These are starting points for the owner to accept or change. None was derived from production traffic.

- Readiness: `ready == 1` for 99 % of minutes over 30 days.
- Data freshness while a device is meant to be streaming: `seconds_since_last_sample < 30` for 99 % of that time.
- Analysis latency: p95 of `analysis_duration_seconds` under 2 s.
- API: p95 request latency under 1.5 s (excluding `/ws` and `/metrics`); 5xx share under 1 %.
- Audit: `audit_chain_ok == 1` always; any `audit_append_failures_total` increase is investigated the same day.

## What is NOT monitored

- No clinical correctness signal. Metrics count categories, not whether a result was right; there is no ground truth
  in production. Drift in `analysis_total{category=...}` proportions is a hint to look, not proof.
- No end-to-end check from electrode to dashboard. Device firmware, the AD8232 front end and the broker's health
  beyond `mqtt_connected` are not observed. Sample clock drift on the device is not measured here.
- No browser or frontend errors, no WebSocket message latency, no dashboard render time.
- Nothing notices that the whole machine is off, because Prometheus runs on it, or that the dashboard's web server or the
  HTTPS entrance is down while the backend runs. Point something outside at `/api/health`.
- The broker's certificate (397 days) is not watched; its end shows as `PulseaiBrokerDisconnected`.
- No host metrics (disk, CPU, memory of the machine) except `process_*`; use node_exporter or the platform's own
  monitoring. `/ready` checks only free space on the audit volume.
- No log shipping, retention or tamper protection for application logs (the audit chain is separate and has its own
  integrity check). No tracing.
- Nobody is told about an alert until the owner names a receiver (`deploy/monitoring/README.md`). `scripts/compose_smoke.sh` runs
  every rule on made-up measurements with promtool, loads them in a running Prometheus and waits for one real alert
  (`PulseaiDataStale`) to arrive at a test receiver. Delivery to Telegram or a mail server was not tried (UNVERIFIED), and no
  threshold comes from real traffic.
- No synthetic probe of `/api/predict` accuracy.

## Environment variables

| Name | Default | Meaning |
|---|---|---|
| `PULSEAI_LOG_LEVEL` | `INFO` | Root log level. |
| `PULSEAI_LOG_FORMAT` | `json` | `json` or `text`. |
| `PULSEAI_METRICS_PUBLIC` | `0` | `1` lets any caller read `/metrics`. Leave at 0 unless the port is network-restricted. |
| `PULSEAI_METRICS_TOKEN` | unset; `init-secrets.sh` makes one | If set, `Authorization: Bearer <token>` unlocks `/metrics` for a scraper. |
| `PULSEAI_READY_MIN_FREE_MB` | `20` | Free space on the audit volume below which `/ready` fails. |
