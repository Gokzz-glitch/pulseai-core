# Run PULSEAI on one machine without Docker

For a laptop demo, a judge's machine, or a developer who has no Docker. One command starts the backend (one
uvicorn worker) and the built dashboard, both on `127.0.0.1`, and stops both on Ctrl-C.

```
bash scripts/demo/preflight.sh        # go / no-go list: python, node, Chromium, disk, ports, replay-pack hash
bash scripts/run_local.sh --check     # dry run: shows the plan, changes nothing
bash scripts/run_local.sh             # build if needed, start, stay up until Ctrl-C
bash scripts/run_local.sh --smoke     # start, check /health and the dashboard, stop (exit 0 = works)
NO_DOCKER=1 bash scripts/demo/run_demo.sh   # the scripted four-recording demo in headless Chromium
```

## What you need

| Item | Version | Notes |
|---|---|---|
| Python | 3.10 or newer | `PYTHON=python3.11 bash scripts/run_local.sh` to pick one |
| Node + npm | Node 20.19 or newer | only to build the dashboard once; not needed with `--dist DIR` (a prebuilt dashboard) |
| Network | first run only | `pip install -r backend/requirements.txt` and `npm ci`; afterwards fully offline |
| Disk | about 2 GiB | `.venv-local`, `frontend/node_modules`, the build |
| Chrome/Chromium | optional | only for `scripts/demo/replay_demo.py`; set `PULSEAI_CHROMIUM=/path/to/chrome` |

## Per system

- **Linux, macOS, WSL2:** the commands above. Use the Linux file system inside WSL2 (`~/pulseai-core`), not `/mnt/c`, or npm is slow.
- **Windows 11 (PowerShell):** `powershell -ExecutionPolicy Bypass -File scripts\run_local.ps1` (`-Check`, `-Smoke`,
  `-ApiPort`, `-UiPort`, `-Mode`). The PowerShell twin was not run on Windows when it was written: if it fails, use WSL2.

## What it does

First run: creates `.venv-local` (uv if installed, else `python -m venv`), installs the backend requirements, runs `npm ci` and
`vite build` into `.local-run/dist` with the backend address baked in, creates a throwaway user `demo` (role operator) with a random
password in `.local-run/credentials.txt` (mode 0600), random token secret and id key, starts uvicorn and a small static server
(`scripts/demo/static_server.py`), waits for `/health` (default 90 s, `--timeout`), writes `.local-run/ready.env`.
Later runs reuse everything and rebuild only when the lock file, the front-end source or the port changes.

Open the printed dashboard URL, sign in as `demo`, accept the consent notice, enter the person's age and implanted device,
then use **Replay a public recording** (or "Use public recordings only" to skip the details). Ports: 8000 (API) and 8080
(dashboard) by default; if one is busy the next free one is used and printed (`PULSEAI_API_PORT`, `PULSEAI_UI_PORT`).
`--mode production` turns on the backend's production checks (no root, explicit CORS origin, token secret, users file) and
needs `PULSEAI_FIDUCIARY_NAME` and `PULSEAI_GRIEVANCE_CONTACT` or every consent is refused with HTTP 503.

## Troubleshooting

| Symptom | Fix |
|---|---|
| "Python 3.10 or newer not found" | install it, or `PYTHON=/path/to/python3.10+` |
| "node/npm not found" | install Node 20.19+, or build elsewhere and pass `--dist DIR` (built with `VITE_BACKEND_URL=http://127.0.0.1:<api port>`) |
| port in use | nothing to do, the next free port is used; `--api-port` / `--ui-port` choose the start |
| "process exited early" | read `.local-run/backend.log` (JSON lines) and `.local-run/dashboard.log` |
| dashboard loads but sign-in says the backend is unreachable | the dashboard was built for another API port: delete `.local-run/dist.stamp` and run again |
| pip fails offline | the first run needs the network once; copy `.venv-local` from a machine that has it or set `PULSEAI_VENV` |
| sign-in rejected | the password is in `.local-run/credentials.txt`; delete `.local-run/users.json` to create a new user |

## What is NOT secure about the local mode

- It is for one person on one machine. Both servers bind to `127.0.0.1`; do not publish the ports, forward them, or bind
  `0.0.0.0` (there is no TLS, no reverse proxy, no HSTS, no content-security-policy header).
- The dashboard is served by a static file server, not the nginx front door in `frontend/`: that config is not exercised here.
- `development` mode (the default) does not enforce the production start-up checks. `.local-run/` holds the password, token
  secret and audit/consent files in plain files; protect or delete it.
- The throwaway user has no password policy beyond the users tool; sessions are 15 minutes and kept in memory by the backend, so a
  restart signs everyone out.
- Not tested: Windows (PowerShell), macOS, Docker. Tested on Linux only: the script ran under Python 3.12 with the backend in a Python 3.10 virtualenv (`PULSEAI_VENV`) and Node 22; a fresh `.venv-local` pip install was not exercised.
