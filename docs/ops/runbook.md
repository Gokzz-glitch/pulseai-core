# Runbook (A12)

Symptom -> check -> fix for the most likely failures. Commands assume the backend answers at `$URL`
(for example `http://127.0.0.1:8000`). In the Docker stack the backend publishes no port and nginx passes on only `/api` and
`/ws`, so ask from inside the container:
`docker exec pulseai-backend python -c "import urllib.request as u; print(u.urlopen('http://127.0.0.1:8000/ready').read().decode())"`
(the same with `/metrics`; a 503 shows as an `HTTPError`). With `deploy/compose.monitoring.yml` running, the measurements and the state of
every alert are on `http://localhost:9090`, and the expressions below can be typed in there. The procedures were written from reading
the code; sections 1, 2 and 11 and the chain check of section 5 were tried on the test stack, the rest was not (UNVERIFIED). `/metrics` needs loopback, the admin role or `PULSEAI_METRICS_TOKEN`.
First move for any incident: `curl -s $URL/ready` shows which gating check failed. Use the `request_id` from a
failing response (`X-Request-ID` header) to find the matching log lines.
PULSEAI is a spot-check screen with no alarms: none of these incidents is a patient-safety page by itself, but a
silent failure can leave an operator believing a strip was analysed, so treat audit and data-stale alerts seriously.

## 1. Backend down or not ready
Symptom: `PulseaiBackendDown`, `PulseaiNotReady`, `PulseaiRestartLoop`, dashboard cannot connect.
Check: `curl -s -o /dev/null -w '%{http_code}\n' $URL/health`; then `curl -s $URL/ready`; read the process log for the
traceback printed at boot.
Fix: `/health` fails: restart the process and read the last log lines before the crash. `/ready` 503: go to the section
named by the failing check (`ingestion` -> 2, `analysis` -> 6, `audit` -> 5, `config` -> 9).
`PulseaiRestartLoop`: Docker starts a crashed backend again within seconds, so the page looks fine and the running strip is lost each time.
`docker inspect -f '{{.RestartCount}} {{.State.OOMKilled}}' pulseai-backend` tells a crash from a restart by hand; the reason is in the
last lines before each start: `docker logs pulseai-backend 2>&1 | grep -B 20 'Started server process'`. Killed for memory: raise
`mem_limit` in `docker-compose.prod.yml` and report the load.

## 2. No data: broker down or serial lost
Symptom: `PulseaiDataStale`, `PulseaiBrokerDisconnected`; `seconds_since_last_sample` climbs.
Check: `ingest_source_info` (which source is active); `mqtt_connected`; broker reachable from the backend host; for serial,
whether the device node exists and is not held by another process; whether the device is powered and in range.
Fix: restart the broker or the USB link, then confirm `seconds_since_last_sample` resets. If only one device is silent,
suspect that device (power, Wi-Fi) before the backend. A strip gap during the outage is expected to produce rejected strips,
not guessed results.

## 3. Leads-off storm
Symptom: `PulseaiLeadsOffStorm`; `leads_off_events_total` rising; results are rejected with reason `leads_off`.
Check: `leads_off` gauge; ask the operator whether electrodes are attached and the cable is seated.
Fix: re-prep skin, replace the electrode or cable. If it persists with good contact, suspect the AD8232 board or lead wires.
Do not lower any threshold to silence the alert.

## 4. High poor-recording or gap rate
Symptom: `PulseaiHighStripRejectRate`, `PulseaiTimingGapRate`.
Check: `sum by (reason) (rate(strips_rejected_total[10m]))`. `timing_gap`: lost batches (Wi-Fi, broker load).
`saturated` or `flat_signal`: front-end problem. `noisy`: movement or mains interference.
Fix: by reason: improve Wi-Fi or broker QoS for `timing_gap`; fix electrodes or gain for `saturated`/`flat_signal`; ask the
subject to stay still for `noisy`. Rejected strips are the safe outcome; do not relax rejection rules.

## 5. Audit log unwritable or chain broken
Symptom: `PulseaiAuditAppendFailing`, `PulseaiAuditChainBroken`; `/ready` check `audit` false.
Both together: the file can be neither written nor read, so nobody can say yet whether the chain is whole. Fix the
permissions or the disk first. Only if `PulseaiAuditChainBroken` is still there afterwards, or came alone, the chain is broken.
Check: path is `PULSEAI_AUDIT_LOG_PATH` (default `audit/pulseai_audit.log`): exists, owned by the service user, volume not full
(`df -h`), not read-only. Chain, reading only (in Docker; elsewhere the same Python line from `backend/` with your path):
`docker exec pulseai-backend python -c "from audit_log import verify_log; print(verify_log('/app/audit/pulseai_audit.log'))"`.
Fix: free space or fix permissions; `/ready` recovers on its own. If the chain is broken, do NOT edit or truncate the file:
copy it aside as evidence, record the incident, and start a new log file only after the owner decides how to handle the gap.
A broken chain means tampering or corruption and is an owner-level decision.

## 6. High analysis latency
Symptom: `PulseaiAnalysisSlow`, `PulseaiRequestsSlow`, `/ready` check `analysis` false ("cycle running for N s").
Check: `analysis_inflight`, `analysis_duration_seconds` buckets, `process_cpu_seconds_total`, other load on the host; very
long strips sent to `/api/predict` (limit 120 s).
Fix: reduce concurrent load or move the backend to a less busy host; restart if one cycle is stuck. Algorithm parameters are
frozen: never tune them to gain speed.

## 7. High 5xx or analysis errors
Symptom: `PulseaiHigh5xxRate`, `PulseaiAnalysisErrors`.
Check: `sum by (route,status) (rate(http_requests_total{status=~"5.."}[5m]))`; log lines at ERROR for that `route` and `request_id`
(tracebacks are scrubbed and bounded; client messages are generic).
Fix: roll back the last deploy if the errors began with it; otherwise fix the failing route. Report any analysis exception to the owner
with the request id: an analysis that raised produced no result and must not be retried silently.

## 8. WebSocket storm
Symptom: `PulseaiWebSocketStorm`; `ws_clients` equal to `ws_clients_max` (the next viewer is turned away with close code
1013) or `ws_connections_total{outcome="rejected"}` rising by more than one a second.
Check: `ws_clients`; source addresses in the reverse proxy log; whether a dashboard tab is reconnecting in a loop (expired token).
Fix: if the viewers are real people, raise `PULSEAI_MAX_WS_CLIENTS` in `.env` and recreate the backend. Otherwise close the
offending tabs or block the client at the proxy; rate limiting belongs at the proxy and in the auth layer (A01), not here.

## 9. Bad configuration at boot
Symptom: process exits at start, or `/ready` check `config` false.
Check: first lines of the log (the message names the failing setting, never its value); `PULSEAI_DEPLOYMENT_ENV`; required secrets in
production; presence of `backend/rhythm_params.json`.
Fix: correct the environment, restart. Never ship without the fitted rhythm parameters: the readiness check refuses on purpose.

## 10. Metrics scrape failing (403) or log flood
Symptom: Prometheus target down with 403, or `log_records_suppressed_total` rising fast, or disk filling from logs.
Check: 403 is the default. Scraper on the same host: connect directly, not through a proxy. Remote scraper: set `PULSEAI_METRICS_TOKEN` and
send `Authorization: Bearer <token>`. For a flood, find the noisy logger with `jq -r .logger | sort | uniq -c`.
Fix: configure the scraper as above; rotate logs at the platform level. Raise `PULSEAI_LOG_LEVEL` to `WARNING` temporarily if needed. Do not set
`PULSEAI_METRICS_PUBLIC=1` on an open network.

## 11. Alerts do not arrive
Symptom: `PulseaiAlertDeliveryFailing` on `http://localhost:9090/alerts`, or something broke and nobody was told. This one alert cannot
arrive over the way that is broken: look at the page now and then, or set up a second receiver.
Check, in this order:
1. `docker compose -f docker-compose.prod.yml -f deploy/compose.monitoring.yml ps`: `prometheus` and `alertmanager` healthy.
2. `http://localhost:9090/targets`: both lines UP. The backend with 403: its token differs from Prometheus's copy; run
   `deploy/scripts/init-secrets.sh` again and `up -d backend`.
3. `http://localhost:9093`: the alert is listed. If the receiver is `nobody`, nobody was ever set up (`deploy/monitoring/README.md`).
4. `docker logs --tail 20 pulseai-alertmanager`: `Notify for alerts failed` names the reason (wrong token, unknown chat, no route to the mail server).
Fix: correct `deploy/secrets/alertmanager/alertmanager.yml`, then check it, load it and send a test:
`docker exec pulseai-alertmanager amtool check-config /run/pulseai/alertmanager.yml`, `docker kill --signal=HUP pulseai-alertmanager`,
`docker exec pulseai-alertmanager amtool --alertmanager.url=http://localhost:9093 alert add PulseaiTest severity=page --annotation=summary=Test`.
A receiver that does not answer is tried again for `group_interval` (5 minutes) before it counts as failed.
Silence an alert for a while (planned work, no device tonight): `http://localhost:9093`, "Silence", with an end and a reason. Never delete
the rule for it.
