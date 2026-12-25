# PulseAI dashboard (frontend)

React 19 + TypeScript + Vite. Research prototype for a single-lead AF spot-check: every screen carries the
"not a licensed medical device / clinician review required / not for emergencies" banner.

## Run

```
npm ci
npm run dev        # needs a backend; VITE_BACKEND_URL (default http://localhost:8000 here; a build uses the address it is served from)
npm run lint && npm run build && npm run notices -- --check && npm test
```

No secret is built into the bundle. The old `VITE_PULSEAI_API_KEY` build argument is gone: users sign in
(`POST /api/auth/login`) and the 15-minute bearer token is kept in memory only (never localStorage, sessionStorage,
cookies or the URL). It is refreshed before it expires (`/api/auth/refresh`); a 401 returns to the sign-in screen.
The WebSocket carries no secret in its URL: the first message is `{"type":"auth","token":...}`; reconnects use
exponential backoff (1 s doubling to 30 s, jittered). When `GET /api/health` says `auth_required: false`
(development) sign-in is skipped.

## Screens (CONTRACTS C1/C3)

sign-in -> consent (notice fetched from `/api/privacy/notice`, explicit tick) -> person details (age, implanted
device, optional pseudonym label; there is no name field) -> dashboard. Viewers go straight to a read-only dashboard.
Refusals (client-side pre-check and `422 {"status":"not_analysed"}`, also live stream messages that carry `status`
but no `category`) show the server's `detail` and never a rhythm label. `403 consent_required` returns to consent.
Stale data ("last updated N s ago"), a dropped WebSocket and an unreachable backend each have their own state.

## Layout

`src/api/` typed client, auth session (refresh), WebSocket with backoff. `src/lib/wording.ts` holds every safety
string. `src/components/`, `src/hooks/`. Tests sit next to the code (`*.test.ts[x]`).

`public/licences.txt` holds the licence texts of everything the build sends to a browser; the footer links to it. After a
package change run `npm run notices` and commit the file; the check fails otherwise (docs/LICENCES.md).

## What the tests check, and what they do not

Checked in CI-style runs (jsdom): auth client and token storage, token refresh, socket auth and backoff, consent gate,
patient/eligibility refusals, `not_analysed` live messages, stale/disconnect/backend-down views, sign-in and session
loss, axe-core rules that need no layout, a static scan of the source for banned claim and clearance wording, and the
WCAG contrast ratios computed from the CSS tokens (`src/styles/contrast.test.ts`, text 4.5:1, focus ring 3:1).

Checked in Chromium, Firefox and WebKit by `scripts/compose_smoke.sh`: sign-in, consent, person details, the recorded
strips with the category expected for each, no script error, and nothing that violates the content policy.

Not verified (needs a person): how it looks and its layout, keyboard-only walk-through, screen-reader
output (NVDA, VoiceOver), contrast over the decorative 3D background, 200 % zoom and reflow, touch target size, and
that the backend answers exactly as CONTRACTS C1/C3 describe. The accessibility work is aimed at WCAG 2.2 AA; no
audit has been done and no conformance is claimed.
