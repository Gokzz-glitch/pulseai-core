# TLS front door (Caddy)

The compose stack publishes the dashboard on `127.0.0.1:8080` only. Caddy terminates TLS in
front of it. The dashboard container already serves the static files and proxies `/api` and
`/ws`, so Caddy needs a single upstream.

| File | Use it when |
| --- | --- |
| `Caddyfile` | The host has a public DNS name and ports 80 and 443 are reachable. Certificates are automatic. |
| `Caddyfile.lan` | LAN only. Caddy's internal CA signs the certificate; you must trust its root on each client. |

Neither file has been validated with Caddy (no binary was available when they were written).
Run `caddy validate --config <file> --adapter caddyfile` first.

## Public host

1. Point an A/AAAA record for your domain at the host. Open 80 and 443 (and nothing else) to the internet.
2. Set the CSP/CORS values for that origin in `.env` (see `docs/ops/deployment.md`):
   `CORS_ALLOW_ORIGINS=https://pulseai.example.org`,
   `VITE_BACKEND_URL=https://pulseai.example.org` (rebuild the frontend image after changing it),
   and, if a browser blocks the WebSocket, `PULSEAI_CSP_CONNECT_EXTRA=wss://pulseai.example.org`.
3. `PULSEAI_DOMAIN=pulseai.example.org caddy run --config deploy/caddy/Caddyfile --adapter caddyfile`
   (or install Caddy's systemd unit and put the variable in its environment file).
4. Check: `curl -sI https://pulseai.example.org/` should show `strict-transport-security`,
   `content-security-policy` and no `server` version.

## LAN

1. Give the host a name on your router (for example `pulseai.lan`).
2. `PULSEAI_LAN_NAME=pulseai.lan caddy run --config deploy/caddy/Caddyfile.lan --adapter caddyfile`.
3. `caddy trust` installs Caddy's root certificate on the host. For other computers and phones,
   copy the root certificate (`pki/authorities/local/root.crt` under Caddy's data directory) and
   install it as a trusted root there. Treat that file as sensitive: whoever holds the matching
   private key can mint certificates your devices will accept.

## What this does not do

- No rate limiting beyond what the dashboard's nginx and the API apply (stock Caddy has none).
- No WAF, no IP allow-list, no client certificates. Add them if your threat model needs them.
- It does not protect the MQTT path. Devices talk to the broker over TLS on 8883
  (`deploy/mosquitto/`), not through Caddy.
- Caddy runs on the host here, not in the compose file, so the stack has one more thing to keep updated.
