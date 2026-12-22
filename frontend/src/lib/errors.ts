import { ApiError, refusalFrom } from '../api';

/** One-line text for a failed action. Refusals are handled separately by the caller. */
export function describeError(e: unknown, action: string): string {
  if (e instanceof ApiError) {
    if (e.isNetwork) return `${action} failed: cannot reach the backend.`;
    if (e.status === 403 && e.detail !== 'consent_required') return `${action} was not allowed for your role.`;
    if (e.status === 401) return `${action} failed: your session ended.`;
    if (refusalFrom(e)) return `${action} was refused: this screen was not evaluated for that situation.`;
    return `${action} failed (HTTP ${e.status}${e.detail ? `: ${e.detail}` : ''}).`;
  }
  return `${action} failed.`;
}

export function signInErrorText(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.status === 401) return 'Invalid username or password.';
    if (e.status === 429) return `Too many attempts. Wait ${e.retryAfterS ? `${e.retryAfterS} s` : 'a moment'} and try again.`;
    if (e.isNetwork) return 'Cannot reach the backend. Check that it is running, then try again.';
    return `Sign-in failed (HTTP ${e.status}). Try again.`;
  }
  return 'Sign-in failed. Try again.';
}

