import type { Refusal } from './types';

/** Any non-2xx answer, or status 0 when the request never got an answer (backend down, timeout). */
export class ApiError extends Error {
  readonly status: number;
  readonly body: unknown;
  readonly retryAfterS?: number;

  constructor(status: number, body: unknown, retryAfterS?: number) {
    super(`HTTP ${status}`);
    this.name = 'ApiError';
    this.status = status;
    this.body = body;
    this.retryAfterS = retryAfterS;
  }

  get isNetwork(): boolean { return this.status === 0; }

  /** FastAPI puts the message in `detail`; the contract also allows a top-level object. */
  get detail(): string | undefined {
    const b = this.body as { detail?: unknown } | null;
    if (b && typeof b.detail === 'string') return b.detail;
    return undefined;
  }
}

export const isConsentRequired = (e: unknown): boolean =>
  e instanceof ApiError && e.status === 403 && e.detail === 'consent_required';

/** The 422 refusal, whether the body is the object itself or wrapped in FastAPI's `detail`. */
export function refusalFrom(e: unknown): Refusal | null {
  if (!(e instanceof ApiError) || e.status !== 422) return null;
  const b = e.body as Record<string, unknown> | null;
  const candidate = b && typeof b.detail === 'object' && b.detail ? (b.detail as Record<string, unknown>) : b;
  if (candidate && candidate.status === 'not_analysed') {
    return {
      status: 'not_analysed',
      reason: typeof candidate.reason === 'string' ? candidate.reason : 'population_not_evaluated',
      detail: typeof candidate.detail === 'string' ? candidate.detail : undefined,
    };
  }
  return null;
}
