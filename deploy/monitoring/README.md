# Monitoring: who notices when PULSEAI stops working

Two programs next to the Docker stack. Prometheus reads the backend's `/metrics` every 15 seconds, keeps the numbers for
30 days and checks the 16 rules in `deploy/alerts/prometheus-rules.yml`. Alertmanager sends a message when a rule is
broken. Both are free and run on this machine. Nothing leaves it except the messages you set up below.

These messages are for the person who looks after the server. They are **not clinical alarms**: PULSEAI is a spot check
and raises none. No message holds a person, a device or a result.

## Turn it on

    deploy/scripts/init-secrets.sh        # again, also on a running system: makes the token and deploy/secrets/{prometheus,alertmanager}
    docker compose -f docker-compose.prod.yml -f deploy/compose.monitoring.yml up -d --build

Write both files in every later command, or once in `.env`:
`COMPOSE_FILE=docker-compose.prod.yml:deploy/compose.monitoring.yml` (then plain `docker compose up -d`).

- <http://localhost:9090/alerts>: every rule and its state. <http://localhost:9090/targets>: both lines must be UP.
- <http://localhost:9093>: what is being sent, and the place to silence something.

Neither page has a sign-in, so both only listen on the machine itself. From another one:
`ssh -L 9090:localhost:9090 -L 9093:localhost:9093 <server>`, then the same addresses.

## Say who is told

**Until you do this nobody is told.** Edit `deploy/secrets/alertmanager/alertmanager.yml` (git ignores it). Its comments hold
finished examples for a Telegram bot, for mail and for clinic hours. A password or bot token goes into its own file in the
same folder, with the group and mode of the file you edit. Then check it, load it and send yourself a test:

    cd deploy/secrets/alertmanager && chgrp --reference=alertmanager.yml telegram_token && chmod --reference=alertmanager.yml telegram_token
    docker exec pulseai-alertmanager amtool check-config /run/pulseai/alertmanager.yml
    docker kill --signal=HUP pulseai-alertmanager
    docker exec pulseai-alertmanager amtool --alertmanager.url=http://localhost:9093 \
        alert add PulseaiTest severity=page --annotation=summary=Test

The test message comes after about 30 seconds. If it does not: `docs/ops/runbook.md`, section 11.

`PulseaiDataStale` fires whenever no device has sent anything for two and a half minutes, so also every evening. Use the
clinic-hours example, or silence it on port 9093.

## Change a rule

Edit `deploy/alerts/prometheus-rules.yml`, add a case to `prometheus-rules.test.yml` next to it, then:

    docker exec pulseai-prometheus promtool test rules /etc/prometheus/alerts/prometheus-rules.test.yml
    docker kill --signal=HUP pulseai-prometheus

The thresholds are proposals. None comes from real traffic.

## What nobody notices

- **The whole machine is off**, or Docker is: Prometheus runs on it. Only something outside can see that. Point a free
  uptime service or a second machine at `https://<your name>/api/health`.
- The dashboard's web server or the HTTPS entrance is down while the backend runs. The same outside check sees it.
- The broker's certificate ends (397 days after `init-secrets.sh` made it). `PulseaiBrokerDisconnected` fires on that day, not before.
- The disk of the machine fills up. `/ready` watches only the space for the audit log (`PulseaiNotReady`).
- A wrong result. There is no ground truth to compare with (`docs/ops/observability.md`).

## Why it is compiled here

On 25 December 2026 the official images failed `scripts/scan_images.sh`: 6 high findings with a fix in
`prom/prometheus:v3.13.7-distroless`, 7 in `prom/alertmanager:v0.35.1-distroless`, all in Go libraries that are older than
their fixes. `Dockerfile` compiles the same two releases with current libraries (`program/`, checksums in `go.sum`) and the
unchanged web pages of the releases (`program/web-pages.sha256`). The search for targets in some two dozen cloud services is left out
(`remove_all_sd`): the stack names its two targets itself.

Prometheus 3.13 is the release with long-term support, until 31 July 2027. `scripts/deps/update_monitoring.sh` moves both programs
to their newest releases and stays on that line. Do it when `scan_images.sh` fails, and about every
two weeks. Prometheus and Alertmanager are Apache-2.0. The licence texts of both and of every library in them are in the image under
`/usr/share/licenses` ([docs/LICENCES.md](../../docs/LICENCES.md)).
