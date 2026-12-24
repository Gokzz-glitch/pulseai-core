# ADR-0002: Offline replay of public recordings for demos

- Status: proposed (draft PR)
- Date: 2026-12-09

## Context

A judge or a pilot partner needs to see the AF screen work end to end in three
minutes, on a laptop, without an ESP32 board, electrodes, a volunteer or the
internet. Before this change the dashboard had two sources: the board (MQTT or
serial) and a synthetic simulator that ADR-0001 blocks by default. A demo
therefore needed hardware on the table, and showed no strip whose label anyone
other than us had assigned.

Three bugs in the container setup also stopped a clean local demo:

- the backend ran `uvicorn --workers 2`, so the WebSocket, the source switch and
  the strip buffer lived in two processes that did not share state;
- the dashboard image was built without `VITE_PULSEAI_API_KEY`, so every call
  returned 401 once the backend had a key;
- the dashboard loaded its fonts from Google Fonts, so it made an outside
  request on every load and looked different offline.

## Decision

1. **Replay source.** A new source, `REPLAY`, feeds one 30 s recording into the
   same buffer and the same analysis cycle as live data (`backend/replay.py`,
   `POST /api/replay/start`, `GET /api/replay`). Nothing in `rhythm.py` changes.
   Recordings are resampled from 300 Hz to the backend's 500 Hz with
   `resample_poly(5, 3)` and streamed at 1 to 4 times real time. Switching
   source stops a replay. Each start is written to the audit log.
2. **A fixed pack of 8 public strips.** `scripts/build_replay_pack.py` picks
   records from the PhysioNet/CinC Challenge 2017 *held-out* half (the half the
   thresholds never saw) by a rule written before looking at results: exactly
   9000 samples (30 s), sorted by SHA-256 of the record name, then the first 2
   normal, 3 AF, 2 other rhythm and 1 noisy. The pack
   (`backend/replay_data/cinc2017-replay-pack.json`, 195 KB) stores the int16
   samples, the dataset label, the result `rhythm.py` gave when the pack was
   built, the licence (ODC-By 1.0) and the required attributions.
3. **Disagreements stay in.** With this rule the pack contains an AF record that
   the screen reports as inconclusive (rate over 120 bpm, by design) and an
   "other rhythm" record it reports as inconclusive. They are not swapped for
   cleaner ones. The dashboard shows the dataset label next to the screen result
   and says "agrees" or names the difference.
4. **No accuracy claim from the pack.** The panel and the docs say the 8 strips
   show behaviour; accuracy is the held-out report
   (`test_results/rhythm_eval_cinc2017.json`, 4,229 records). Tests check that
   each strip still gives its recorded result, that the selection rule holds and
   that the pack keeps its disagreements (REQ-017, HAZ-022).
5. **Container fixes.** One uvicorn worker (state is in memory); the dashboard
   image took `VITE_BACKEND_URL` and `VITE_PULSEAI_API_KEY` as build arguments
   from compose (superseded: the key is gone since sign-in exists, and since
   2026-12-24 the page uses the address it was loaded from); fonts are bundled with `@fontsource` (OFL-1.1). Host ports and
   container names can be moved with `PULSEAI_UI_PORT`, `PULSEAI_API_PORT` and
   `PULSEAI_NAME` when another stack already uses them.
6. **Dashboard clarity.** The ECG chart shows the last 4 s, auto-scaled; the
   decision panel shows a tick only for "no sign of AF" and a neutral icon for
   "not classified"; the decorative "anomaly detected" overlay on the chart is
   removed because it could be read as a result.
7. **One command.** `scripts/demo/run_demo.sh` creates local keys if `.env` is
   missing, starts the stack, runs `scripts/demo/replay_demo.py` in Chromium
   with every non-local request blocked, records each run and stops the stack.

## Consequences

- A demo needs only the laptop. The same pipeline as the sensor path is shown,
  on strips whose labels come from the dataset's annotators.
- The dashboard bundle contains the API key. That is acceptable only on
  localhost, which is how compose binds both ports; a hosted demo needs a
  proper session or a read-only demo key.
- One worker limits throughput. A single-patient spot check does not need more;
  a multi-device server would need shared state first.
- The pack must be rebuilt if `rhythm.py` changes its algorithm version; a test
  fails until it is.
- Not covered: the board-to-backend path (MQTT/serial) is not exercised by the
  replay demo, and no timing or memory figure here comes from the Acer Aspire 7
  yet.
