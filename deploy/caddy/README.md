# HTTPS entrance (Caddy)

The stack publishes the dashboard on `127.0.0.1:8080`, so only the host itself can open it. The profile
`with-tls` adds a container that serves it to other machines over HTTPS on ports 80 (redirect) and 443.
Two lines in `.env` configure it:

| `.env` | Network without a public name (clinic LAN, lab) | Host on the internet |
|---|---|---|
| `PULSEAI_DOMAIN` | `pulseai.lan`, or any name your router's DNS leads to this host | `pulseai.example.org` |
| `PULSEAI_TLS` | `internal`: Caddy's own certificate authority | an e-mail address: certificate from Let's Encrypt, renewed by itself |
| Needed outside this host | install one root certificate on each client (below) | a DNS A record that leads here; ports 80 and 443 open to the internet |

    docker compose -f docker-compose.prod.yml --profile with-tls up -d --build
    docker compose -f docker-compose.prod.yml logs tls        # says which setting is missing or wrong

`PULSEAI_TLS_BIND_ADDR`, `PULSEAI_HTTP_PUBLISHED_PORT` and `PULSEAI_HTTPS_PUBLISHED_PORT` move the address and the
ports. Let's Encrypt always connects to 80 or 443, so those two must reach the container. Publish no AAAA record:
the stack listens on IPv4. The dashboard needs no other setting, because it uses the address it was opened with.

**Checked** by `scripts/compose_smoke.sh`, with `internal`: redirect, certificate, headers, the API, the 1 MB limit, that
a client cannot fake its address, that the root certificate survives an update, and the whole dashboard over HTTPS in
Chromium, Firefox and WebKit. **Not checked:** a certificate from Let's Encrypt (that needs a public name and a host on
the internet), certificate renewal, a phone.

## Root certificate for `internal`

Browsers warn until the client trusts this stack's authority. Copy its certificate out once and install it as a trusted
root on every client that opens the dashboard:

    docker compose -f docker-compose.prod.yml cp tls:/data/caddy/pki/authorities/local/root.crt pulseai-root.crt

`root.crt` is public. The matching key stays in the volume `pulseai-tls`: whoever reads it can make certificates for any
site that those clients accept. So install the root only on machines that belong to this deployment, and never copy that
volume around. The backup script leaves it out. If the volume is lost, Caddy makes a new authority and every client has to
install the new root.

## What is in the image

Caddy 2 compiled by `Dockerfile` from `program/`: only the modules that `Caddyfile` uses, with checksums for every library in
`go.sum`. The official image is built once per release and not again; on 2026-12-24 its newest version (2.11.9) held 8 high
findings that newer libraries or Go fix, and `scripts/scan_images.sh` refuses that. Ours has none. `scripts/deps/update_caddy.sh`
moves Caddy and its libraries. The container runs as user 10002 without any capability and on a read-only file system; it
has no admin interface.

## What it does not do

- No rate limiting of its own. The sign-in and request limits of nginx and the API see the real client address.
- No WAF, no IP allow-list, no client certificates. Add them if your threat model needs them.
- It does not carry MQTT. Devices talk to the broker over TLS on 8883 (`deploy/mosquitto/`).

With your own proxy instead, leave the profile out and forward to `127.0.0.1:8080`. It has to overwrite `X-Forwarded-For` and
set `X-Forwarded-Proto`, and `PULSEAI_TRUSTED_PROXY` (default `172.16.0.0/12`) has to contain the address that nginx sees.
