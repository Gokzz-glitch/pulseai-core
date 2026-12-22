// WebSocket client for /ws (CONTRACTS C1): no secret in the URL. When a token exists the FIRST text
// message is {"type":"auth","token":...} and the server answers {"type":"auth_ok","role":...}; the
// server closes with 4401 if that does not happen within 5 s. Reconnects use exponential backoff.

export type SocketStatus = 'idle' | 'connecting' | 'authenticating' | 'live' | 'reconnecting' | 'auth_failed' | 'stopped';

export interface SocketState {
  status: SocketStatus;
  /** Consecutive failed attempts since the last good connection. */
  attempt: number;
  /** Epoch ms of the next attempt while status is 'reconnecting'. */
  retryAt?: number;
}

export interface LiveSocketOptions {
  url: string;
  getToken: () => string | null;
  /** Called once when the server rejects the token (4401). Resolve true when a fresh token is in place. */
  refreshToken?: () => Promise<boolean>;
  onMessage: (data: unknown) => void;
  onState: (s: SocketState) => void;
  /** Called when the session cannot be repaired: show sign-in. */
  onAuthFailure?: () => void;
  WebSocketImpl?: typeof WebSocket;
  random?: () => number;
  now?: () => number;
  baseDelayMs?: number;
  maxDelayMs?: number;
  pingMs?: number;
  authTimeoutMs?: number;
}

export const AUTH_CLOSE_CODE = 4401;
const POLICY_CLOSE_CODE = 1008; // what the pre-C1 backend sent for a bad api_key

/** 1 s, 2 s, 4 s ... capped at 30 s, then scaled by a random factor in [0.5, 1] so clients do not reconnect in lockstep. */
export function backoffDelay(attempt: number, random: () => number, base = 1000, max = 30_000): number {
  const raw = Math.min(max, base * 2 ** Math.max(0, attempt));
  return Math.round(raw * (0.5 + 0.5 * random()));
}

export class LiveSocket {
  private ws: WebSocket | null = null;
  private stopped = true;
  private attempt = 0;
  private authRetried = false;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private pingTimer: ReturnType<typeof setInterval> | null = null;
  private authTimer: ReturnType<typeof setTimeout> | null = null;
  private status: SocketStatus = 'idle';

  constructor(private readonly o: LiveSocketOptions) {}

  start(): void {
    if (!this.stopped) return;
    this.stopped = false;
    this.attempt = 0;
    this.authRetried = false;
    this.open();
  }

  stop(): void {
    this.stopped = true;
    this.clearTimers();
    const ws = this.ws;
    this.ws = null;
    if (ws) { ws.onopen = ws.onmessage = ws.onerror = ws.onclose = null; try { ws.close(); } catch { /* already closed */ } }
    this.set('stopped');
  }

  private set(status: SocketStatus, retryAt?: number): void {
    this.status = status;
    this.o.onState({ status, attempt: this.attempt, retryAt });
  }

  private clearTimers(): void {
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
    if (this.pingTimer) clearInterval(this.pingTimer);
    if (this.authTimer) clearTimeout(this.authTimer);
    this.reconnectTimer = this.pingTimer = this.authTimer = null;
  }

  private open(): void {
    this.set('connecting');
    const Impl = this.o.WebSocketImpl ?? WebSocket;
    let ws: WebSocket;
    try { ws = new Impl(this.o.url); } catch { this.scheduleReconnect(); return; }
    this.ws = ws;

    ws.onopen = () => {
      const token = this.o.getToken();
      if (token) {
        ws.send(JSON.stringify({ type: 'auth', token }));
        this.set('authenticating');
        // The server drops us after 5 s without auth; if it never answers, do not sit here forever.
        this.authTimer = setTimeout(() => { try { ws.close(); } catch { /* ignore */ } }, this.o.authTimeoutMs ?? 7000);
      } else {
        this.goLive(ws);
      }
    };

    ws.onmessage = (ev: MessageEvent) => {
      let data: unknown;
      try { data = JSON.parse(String(ev.data)); } catch { return; } // e.g. a plain-text pong
      const type = (data as { type?: string } | null)?.type;
      if (this.status === 'authenticating') {
        if (type === 'auth_ok') this.goLive(ws);
        return; // nothing else counts until the server has accepted the token
      }
      if (type === 'auth_ok') return;
      this.o.onMessage(data);
    };

    ws.onerror = () => { /* the close event that follows drives reconnection */ };

    ws.onclose = (ev: CloseEvent) => {
      if (this.ws !== ws) return;
      this.ws = null;
      this.clearTimers();
      if (this.stopped) return;
      const hadToken = !!this.o.getToken();
      if (ev.code === AUTH_CLOSE_CODE || (ev.code === POLICY_CLOSE_CODE && hadToken)) {
        void this.handleAuthClose();
        return;
      }
      this.scheduleReconnect();
    };
  }

  private goLive(ws: WebSocket): void {
    if (this.authTimer) { clearTimeout(this.authTimer); this.authTimer = null; }
    this.attempt = 0;
    this.authRetried = false;
    this.set('live');
    if (this.pingTimer) clearInterval(this.pingTimer);
    this.pingTimer = setInterval(() => { if (ws.readyState === 1) ws.send('ping'); }, this.o.pingMs ?? 15_000);
  }

  private async handleAuthClose(): Promise<void> {
    if (!this.authRetried && this.o.refreshToken) {
      this.authRetried = true; // one repair attempt, then give up: no reconnect loop on a dead session
      let ok = false;
      try { ok = await this.o.refreshToken(); } catch { ok = false; }
      if (this.stopped) return;
      if (ok) { this.open(); return; }
    }
    if (this.stopped) return;
    this.stopped = true;
    this.set('auth_failed');
    this.o.onAuthFailure?.();
  }

  private scheduleReconnect(): void {
    const delay = backoffDelay(this.attempt, this.o.random ?? Math.random, this.o.baseDelayMs ?? 1000, this.o.maxDelayMs ?? 30_000);
    this.attempt += 1;
    const retryAt = (this.o.now ?? Date.now)() + delay;
    this.set('reconnecting', retryAt);
    this.reconnectTimer = setTimeout(() => { this.reconnectTimer = null; if (!this.stopped) this.open(); }, delay);
  }
}
