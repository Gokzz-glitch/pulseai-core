import type { ApiClient } from './client';
import { ApiError } from './errors';
import type { LoginResponse, Role } from './types';

export type SessionState =
  | { status: 'anonymous' }
  | { status: 'authenticated'; role: Role; username: string; expiresAt: number };

export type SignOutReason = 'user' | 'expired' | 'unauthorized';

/** Refresh this long before the token expires (a 15 min token is refreshed after 14 min). */
export const REFRESH_MARGIN_MS = 60_000;
const RETRY_MS = 5_000;

type Listener = (s: SessionState, reason?: SignOutReason) => void;

/**
 * Owns the sign-in state and the refresh timer. The token itself is held by the ApiClient (memory only).
 * Refresh uses POST /api/auth/refresh with the current token; a 401 there ends the session, a network
 * error or 5xx is retried every 5 s until the token would have expired anyway.
 */
export class AuthSession {
  private state: SessionState = { status: 'anonymous' };
  private timer: ReturnType<typeof setTimeout> | null = null;
  private inflight: Promise<boolean> | null = null;
  private readonly listeners = new Set<Listener>();
  private readonly now: () => number;

  constructor(private readonly client: ApiClient, now: () => number = () => Date.now()) { this.now = now; }

  get current(): SessionState { return this.state; }

  subscribe(fn: Listener): () => void {
    this.listeners.add(fn);
    return () => { this.listeners.delete(fn); };
  }

  async login(username: string, password: string): Promise<void> {
    const res = await this.client.login(username, password); // throws ApiError: 401 / 429 / 0
    this.accept(res, username);
  }

  /** Refresh now. Resolves true when a fresh token is in place, false when the session ended. */
  refreshNow(): Promise<boolean> {
    if (this.state.status !== 'authenticated') return Promise.resolve(false);
    if (!this.inflight) {
      this.inflight = this.doRefresh().finally(() => { this.inflight = null; });
    }
    return this.inflight;
  }

  async logout(): Promise<void> {
    if (this.state.status === 'authenticated') {
      try { await this.client.logout(); } catch { /* the token is dropped locally either way */ }
    }
    this.end('user');
  }

  /** Called when the client saw a 401 or the socket closed with 4401 and a refresh did not help. */
  expire(reason: SignOutReason = 'unauthorized'): void { this.end(reason); }

  dispose(): void { this.clearTimer(); this.listeners.clear(); }

  private async doRefresh(): Promise<boolean> {
    try {
      const res = await this.client.refresh();
      const username = this.state.status === 'authenticated' ? this.state.username : '';
      this.accept(res, username);
      return true;
    } catch (e) {
      if (e instanceof ApiError && (e.status === 401 || e.status === 403)) {
        this.end('expired');
        return false;
      }
      // Network trouble or 5xx: keep the (still valid) token and try again soon, until it expires.
      if (this.state.status === 'authenticated' && this.now() < this.state.expiresAt) {
        this.schedule(RETRY_MS);
        return true;
      }
      this.end('expired');
      return false;
    }
  }

  private accept(res: LoginResponse, username: string): void {
    this.client.setToken(res.access_token);
    const ttlMs = Math.max(1, Number(res.expires_in) || 0) * 1000;
    this.state = { status: 'authenticated', role: res.role, username, expiresAt: this.now() + ttlMs };
    this.schedule(Math.max(ttlMs - REFRESH_MARGIN_MS, ttlMs / 2));
    this.emit();
  }

  private schedule(delayMs: number): void {
    this.clearTimer();
    this.timer = setTimeout(() => { void this.refreshNow(); }, delayMs);
  }

  private clearTimer(): void {
    if (this.timer) { clearTimeout(this.timer); this.timer = null; }
  }

  private end(reason: SignOutReason): void {
    this.clearTimer();
    this.client.setToken(null);
    if (this.state.status === 'anonymous') return;
    this.state = { status: 'anonymous' };
    this.emit(reason);
  }

  private emit(reason?: SignOutReason): void {
    for (const fn of [...this.listeners]) fn(this.state, reason);
  }
}
