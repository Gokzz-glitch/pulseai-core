import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiClient } from './client';
import { AuthSession, REFRESH_MARGIN_MS } from './session';
import { fakeFetch } from '../test/fakes';

const tokenReply = (n: number, role = 'operator') => ({ body: { access_token: `tok-${n}`, token_type: 'bearer', role, expires_in: 900 } });

function setup(routes: Parameters<typeof fakeFetch>[0]) {
  const f = fakeFetch(routes);
  const client = new ApiClient({ baseUrl: 'http://api.test', fetchImpl: f.fetch });
  const session = new AuthSession(client);
  const states: string[] = [];
  session.subscribe((s, reason) => states.push(`${s.status}${reason ? ':' + reason : ''}`));
  return { client, session, states, ...f };
}

describe('AuthSession', () => {
  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => { vi.useRealTimers(); });

  it('signs in, stores the token on the client and exposes role and username', async () => {
    const { session, client } = setup({ 'POST /api/auth/login': tokenReply(1, 'admin') });
    await session.login('gokul', 'pw');
    expect(client.getToken()).toBe('tok-1');
    expect(session.current).toMatchObject({ status: 'authenticated', role: 'admin', username: 'gokul' });
  });

  it('refreshes before the 900 s token expires and swaps the token', async () => {
    const { session, client, calls } = setup({
      'POST /api/auth/login': tokenReply(1),
      'POST /api/auth/refresh': tokenReply(2),
    });
    await session.login('anna', 'pw');
    await vi.advanceTimersByTimeAsync(900_000 - REFRESH_MARGIN_MS - 1_000);
    expect(calls.filter((c) => c.key === 'POST /api/auth/refresh')).toHaveLength(0);
    await vi.advanceTimersByTimeAsync(2_000);
    expect(calls.filter((c) => c.key === 'POST /api/auth/refresh')).toHaveLength(1);
    expect(calls.find((c) => c.key === 'POST /api/auth/refresh')!.headers.get('Authorization')).toBe('Bearer tok-1');
    expect(client.getToken()).toBe('tok-2');
    expect(session.current.status).toBe('authenticated');
  });

  it('keeps refreshing on a schedule (token 2 is refreshed too)', async () => {
    const { session, calls } = setup({
      'POST /api/auth/login': tokenReply(1),
      'POST /api/auth/refresh': [tokenReply(2), tokenReply(3)],
    });
    await session.login('anna', 'pw');
    await vi.advanceTimersByTimeAsync(2 * (900_000 - REFRESH_MARGIN_MS) + 5_000);
    expect(calls.filter((c) => c.key === 'POST /api/auth/refresh')).toHaveLength(2);
  });

  it('a rejected refresh (401) ends the session and clears the token', async () => {
    const { session, client, states } = setup({
      'POST /api/auth/login': tokenReply(1),
      'POST /api/auth/refresh': { status: 401, body: { detail: 'revoked' } },
    });
    await session.login('anna', 'pw');
    await vi.advanceTimersByTimeAsync(900_000);
    expect(session.current.status).toBe('anonymous');
    expect(client.getToken()).toBeNull();
    expect(states.at(-1)).toBe('anonymous:expired');
  });

  it('a network error on refresh keeps the valid token and retries; it signs out only once the token has expired', async () => {
    let fail = true;
    const { session, client, calls } = setup({
      'POST /api/auth/login': tokenReply(1),
      'POST /api/auth/refresh': () => (fail ? { status: 503, body: { detail: 'down' } } : tokenReply(2)),
    });
    await session.login('anna', 'pw');
    await vi.advanceTimersByTimeAsync(900_000 - REFRESH_MARGIN_MS + 100);
    expect(session.current.status).toBe('authenticated');
    expect(client.getToken()).toBe('tok-1');
    fail = false;
    await vi.advanceTimersByTimeAsync(6_000);
    expect(client.getToken()).toBe('tok-2');
    expect(calls.filter((c) => c.key === 'POST /api/auth/refresh').length).toBeGreaterThanOrEqual(2);
  });

  it('refreshNow shares one request between concurrent callers', async () => {
    const { session, calls } = setup({ 'POST /api/auth/login': tokenReply(1), 'POST /api/auth/refresh': tokenReply(2) });
    await session.login('anna', 'pw');
    const [a, b] = await Promise.all([session.refreshNow(), session.refreshNow()]);
    expect(a && b).toBe(true);
    expect(calls.filter((c) => c.key === 'POST /api/auth/refresh')).toHaveLength(1);
  });

  it('logout revokes server-side, clears the token and stops the refresh timer', async () => {
    const { session, client, calls, states } = setup({
      'POST /api/auth/login': tokenReply(1),
      'POST /api/auth/logout': { body: {} },
      'POST /api/auth/refresh': tokenReply(2),
    });
    await session.login('anna', 'pw');
    await session.logout();
    expect(calls.some((c) => c.key === 'POST /api/auth/logout')).toBe(true);
    expect(client.getToken()).toBeNull();
    expect(states.at(-1)).toBe('anonymous:user');
    await vi.advanceTimersByTimeAsync(1_000_000);
    expect(calls.some((c) => c.key === 'POST /api/auth/refresh')).toBe(false);
  });

  it('logout still signs out locally when the server cannot be reached', async () => {
    const { session, client } = setup({ 'POST /api/auth/login': tokenReply(1), 'POST /api/auth/logout': { status: 503 } });
    await session.login('anna', 'pw');
    await session.logout();
    expect(client.getToken()).toBeNull();
    expect(session.current.status).toBe('anonymous');
  });

  it('expire() (a 401 elsewhere) returns to anonymous with a reason', async () => {
    const { session, states } = setup({ 'POST /api/auth/login': tokenReply(1) });
    await session.login('anna', 'pw');
    session.expire('unauthorized');
    expect(states.at(-1)).toBe('anonymous:unauthorized');
  });

  it('a failed login leaves the session anonymous', async () => {
    const { session } = setup({ 'POST /api/auth/login': { status: 401, body: { detail: 'invalid credentials' } } });
    await expect(session.login('a', 'b')).rejects.toMatchObject({ status: 401 });
    expect(session.current.status).toBe('anonymous');
  });
});
