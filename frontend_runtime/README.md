# PULSEAI research snapshot viewer

Production Compose uses the main frontend. This secondary client requires a same-origin research gateway exposing /api/health and /api/ecg. Serve the static container on internal port 8080. Keep credentials at the gateway. A standalone static server will show an unavailable state.

The viewer starts reading only when opened. Each trace is an entire backend buffer. It does not establish sample age, ongoing acquisition or a clinical finding. Closing the viewer discards the buffer and cancels outstanding requests. Only a returned report can supply a conclusion.

Run npm ci, npm run lint and npm run build. Serve the build locally with npm run preview -- --host 127.0.0.1 --port 4173. Install Playwright separately, expose it via NODE_PATH and run node tests/viewer.cjs with PW_CHROMIUM_PATH set to a Chromium executable. This test intercepts both endpoints with synthetic responses. It does not validate a device.
