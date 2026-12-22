// Backend location is the only build-time setting. The dashboard bundle carries no secret:
// the old VITE_PULSEAI_API_KEY is gone (CONTRACTS C1). Users sign in and get a short-lived token.
const env = (import.meta.env ?? {}) as Record<string, string | undefined>;

export const BACKEND: string = (env.VITE_BACKEND_URL || 'http://localhost:8000').replace(/\/+$/, '');
export const WS_URL: string = `${BACKEND.replace(/^http/, 'ws')}/ws`;

/** Poll period for /api/ecg, /api/diagnostic and /api/health. */
export const POLL_MS = 2000;
/** The live view is called stale when nothing new has arrived for this long (UI constant, not validated). */
export const STALE_AFTER_MS = 10_000;
/** A result older than this is labelled "previous result" (UI constant, not validated). */
export const RESULT_STALE_AFTER_MS = 90_000;
