// The dashboard bundle carries no secret: the old VITE_PULSEAI_API_KEY is gone (CONTRACTS C1). Users
// sign in and get a short-lived token.

/**
 * Where the API is. Our nginx serves the API on the dashboard's own address, so a normal build talks to
 * whatever address the page was loaded from: http or https, any name, without a rebuild. A build for an
 * API somewhere else names it in VITE_BACKEND_URL (scripts/run_local.sh), and `npm run dev`, where
 * nothing proxies the API, expects it on port 8000.
 */
export function backendUrl(configured: string | undefined, dev: boolean, pageOrigin: string): string {
  return (configured?.trim() || (dev ? 'http://localhost:8000' : pageOrigin)).replace(/\/+$/, '');
}

export function wsUrl(backend: string): string {
  return `${backend.replace(/^http/, 'ws')}/ws`;
}

export const BACKEND: string = backendUrl(import.meta.env.VITE_BACKEND_URL, import.meta.env.DEV, window.location.origin);
export const WS_URL: string = wsUrl(BACKEND);

/** Poll period for /api/ecg, /api/diagnostic and /api/health. */
export const POLL_MS = 2000;
/** The live view is called stale when nothing new has arrived for this long (UI constant, not validated). */
export const STALE_AFTER_MS = 10_000;
/** A result older than this is labelled "previous result" (UI constant, not validated). */
export const RESULT_STALE_AFTER_MS = 90_000;
