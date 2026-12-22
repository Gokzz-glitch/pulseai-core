import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { LiveSocket, backoffDelay, type SocketState } from './liveSocket';
import { FakeWebSocket } from '../test/fakes';

function setup(token: string | null = 'tok-1', extra: Partial<ConstructorParameters<typeof LiveSocket>[0]> = {}) {
  FakeWebSocket.reset();
  const messages: unknown[] = [];
  const states: SocketState[] = [];
  const onAuthFailure = vi.fn();
  const sock = new LiveSocket({
    url: 'ws://api.test/ws',
    getToken: () => token,
    onMessage: (m) => messages.push(m),
    onState: (s) => states.push(s),
    onAuthFailure,
    WebSocketImpl: FakeWebSocket as unknown as typeof WebSocket,
    random: () => 1, // no jitter reduction: delays are exactly 1 s, 2 s, 4 s ...
    ...extra,
  });
  return { sock, messages, states, onAuthFailure, last: () => states.at(-1)! };
}

describe('backoffDelay', () => {
  it('doubles from 1 s and caps at 30 s', () => {
    const d = [0, 1, 2, 3, 4, 5, 6, 10].map((a) => backoffDelay(a, () => 1));
    expect(d).toEqual([1000, 2000, 4000, 8000, 16000, 30000, 30000, 30000]);
  });
  it('jitter keeps the delay between half and full', () => {
    expect(backoffDelay(2, () => 0)).toBe(2000);
    expect(backoffDelay(2, () => 1)).toBe(4000);
  });
});

describe('LiveSocket', () => {
  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => { vi.useRealTimers(); });

  it('connects without a secret in the URL and sends the auth message FIRST', () => {
    const { sock, last } = setup();
    sock.start();
    const ws = FakeWebSocket.last;
    expect(ws.url).toBe('ws://api.test/ws');
    expect(ws.url).not.toMatch(/token|api_key|tok-1/);
    ws.open();
    expect(ws.sent).toEqual([JSON.stringify({ type: 'auth', token: 'tok-1' })]);
    expect(last().status).toBe('authenticating');
  });

  it('is not live until auth_ok, and passes nothing to the app before that', () => {
    const { sock, messages, last } = setup();
    sock.start();
    const ws = FakeWebSocket.last;
    ws.open();
    ws.receive({ type: 'snapshot', ecg_snapshot: [1, 2, 3] });
    expect(messages).toHaveLength(0);
    ws.receive({ type: 'auth_ok', role: 'operator' });
    expect(last().status).toBe('live');
    ws.receive({ type: 'prediction', category: 'POOR_RECORDING' });
    expect(messages).toEqual([{ type: 'prediction', category: 'POOR_RECORDING' }]);
  });

  it('development mode (no token): no auth message, live at once', () => {
    const { sock, last } = setup(null);
    sock.start();
    const ws = FakeWebSocket.last;
    ws.open();
    expect(ws.sent).toEqual([]);
    expect(last().status).toBe('live');
  });

  it('pings every 15 s while live', () => {
    const { sock } = setup(null);
    sock.start();
    const ws = FakeWebSocket.last;
    ws.open();
    vi.advanceTimersByTime(31_000);
    expect(ws.sent.filter((m) => m === 'ping')).toHaveLength(2);
  });

  it('reconnects with exponential backoff and resets the delay after a good connection', () => {
    const { sock, states } = setup(null);
    sock.start();
    FakeWebSocket.last.serverClose(1006);
    expect(states.at(-1)).toMatchObject({ status: 'reconnecting', attempt: 1 });
    vi.advanceTimersByTime(999);
    expect(FakeWebSocket.instances).toHaveLength(1);
    vi.advanceTimersByTime(2);
    expect(FakeWebSocket.instances).toHaveLength(2);
    FakeWebSocket.last.serverClose(1006); // second failure: 2 s
    vi.advanceTimersByTime(1_999);
    expect(FakeWebSocket.instances).toHaveLength(2);
    vi.advanceTimersByTime(2);
    expect(FakeWebSocket.instances).toHaveLength(3);
    FakeWebSocket.last.open(); // good connection
    expect(states.at(-1)).toMatchObject({ status: 'live', attempt: 0 });
    FakeWebSocket.last.serverClose(1006);
    vi.advanceTimersByTime(1_001); // back to 1 s
    expect(FakeWebSocket.instances).toHaveLength(4);
  });

  it('exposes when the next attempt happens, for a countdown', () => {
    const { sock, states } = setup(null, { now: () => 5_000 });
    sock.start();
    FakeWebSocket.last.serverClose(1006);
    expect(states.at(-1)?.retryAt).toBe(6_000);
  });

  it('close code 4401: refreshes the token once and reconnects with the new token', async () => {
    let token = 'old';
    const refreshToken = vi.fn(async () => { token = 'new'; return true; });
    const { sock, onAuthFailure } = setup(null, { getToken: () => token, refreshToken });
    sock.start();
    FakeWebSocket.last.open();
    FakeWebSocket.last.serverClose(4401);
    await vi.advanceTimersByTimeAsync(0);
    expect(refreshToken).toHaveBeenCalledTimes(1);
    expect(FakeWebSocket.instances).toHaveLength(2);
    FakeWebSocket.last.open();
    expect(FakeWebSocket.last.sent[0]).toBe(JSON.stringify({ type: 'auth', token: 'new' }));
    expect(onAuthFailure).not.toHaveBeenCalled();
  });

  it('close code 4401 and the refresh fails: stops, reports auth failure (back to sign-in), no reconnect loop', async () => {
    const { sock, onAuthFailure, last } = setup('old', { refreshToken: async () => false });
    sock.start();
    FakeWebSocket.last.open();
    FakeWebSocket.last.serverClose(4401);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(onAuthFailure).toHaveBeenCalledTimes(1);
    expect(last().status).toBe('auth_failed');
    expect(FakeWebSocket.instances).toHaveLength(1);
  });

  it('a second 4401 right after a successful refresh gives up instead of looping', async () => {
    const refreshToken = vi.fn(async () => true);
    const { sock, onAuthFailure } = setup('t', { refreshToken });
    sock.start();
    FakeWebSocket.last.open();
    FakeWebSocket.last.serverClose(4401);
    await vi.advanceTimersByTimeAsync(0);
    FakeWebSocket.last.open();
    FakeWebSocket.last.serverClose(4401);
    await vi.advanceTimersByTimeAsync(0);
    expect(refreshToken).toHaveBeenCalledTimes(1);
    expect(onAuthFailure).toHaveBeenCalledTimes(1);
  });

  it('closes and retries when the server never answers the auth message', () => {
    const { sock } = setup('t');
    sock.start();
    const ws = FakeWebSocket.last;
    ws.open();
    vi.advanceTimersByTime(7_100);
    expect(ws.closed).toBe(true);
  });

  it('stop() closes the socket and cancels any pending reconnect', () => {
    const { sock, last } = setup(null);
    sock.start();
    FakeWebSocket.last.serverClose(1006);
    sock.stop();
    vi.advanceTimersByTime(60_000);
    expect(FakeWebSocket.instances).toHaveLength(1);
    expect(last().status).toBe('stopped');
  });

  it('ignores non-JSON text such as a pong', () => {
    const { sock, messages } = setup(null);
    sock.start();
    FakeWebSocket.last.open();
    FakeWebSocket.last.receive('pong');
    expect(messages).toHaveLength(0);
  });
});
