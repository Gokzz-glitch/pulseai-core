import { describe, expect, it, vi } from 'vitest';
import { ApiClient, normaliseNotice } from './client';
import { ApiError, isConsentRequired, refusalFrom } from './errors';
import { fakeFetch } from '../test/fakes';

const make = (routes: Parameters<typeof fakeFetch>[0], extra: Partial<ConstructorParameters<typeof ApiClient>[0]> = {}) => {
  const f = fakeFetch(routes);
  const client = new ApiClient({ baseUrl: 'http://api.test', fetchImpl: f.fetch, ...extra });
  return { client, ...f };
};

describe('ApiClient auth header and token storage', () => {
  it('sends the bearer token on REST calls and never an X-API-Key', async () => {
    const { client, calls } = make({ 'GET /api/ecg': { body: { data: [1, 2] } } });
    client.setToken('tok-123');
    await client.ecg();
    expect(calls[0].headers.get('Authorization')).toBe('Bearer tok-123');
    expect(calls[0].headers.get('X-API-Key')).toBeNull();
  });

  it('sends no Authorization header before sign-in (development mode)', async () => {
    const { client, calls } = make({ 'GET /api/health': { body: { auth_required: false } } });
    expect((await client.health()).auth_required).toBe(false);
    expect(calls[0].headers.get('Authorization')).toBeNull();
  });

  it('keeps the token in memory only: nothing in localStorage, sessionStorage or cookies', async () => {
    const setItem = vi.spyOn(Storage.prototype, 'setItem');
    const { client } = make({
      'POST /api/auth/login': { body: { access_token: 'secret-token', token_type: 'bearer', role: 'operator', expires_in: 900 } },
    });
    const res = await client.login('anna', 'pw');
    client.setToken(res.access_token);
    expect(setItem).not.toHaveBeenCalled();
    expect(JSON.stringify({ ...localStorage })).not.toContain('secret-token');
    expect(JSON.stringify({ ...sessionStorage })).not.toContain('secret-token');
    expect(document.cookie).not.toContain('secret-token');
  });

  it('login posts the contract body and does not treat a 401 as an expired session', async () => {
    const onUnauthorized = vi.fn();
    const { client, calls } = make({ 'POST /api/auth/login': { status: 401, body: { detail: 'invalid credentials' } } }, { onUnauthorized });
    client.setToken('old');
    await expect(client.login('a', 'b')).rejects.toMatchObject({ status: 401, detail: 'invalid credentials' });
    expect(calls[0].json).toEqual({ username: 'a', password: 'b' });
    expect(onUnauthorized).not.toHaveBeenCalled();
  });

  it('a 401 with no token (backend needs auth, health said it did not) also tells the app', async () => {
    const onUnauthorized = vi.fn();
    const { client } = make({ 'GET /api/ecg': { status: 401, body: { detail: 'missing credentials' } } }, { onUnauthorized });
    await expect(client.ecg()).rejects.toBeInstanceOf(ApiError);
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
  });

  it('a 401 on an authenticated call drops the token and tells the app (back to sign-in)', async () => {
    const onUnauthorized = vi.fn();
    const { client } = make({ 'GET /api/ecg': { status: 401, body: { detail: 'token expired' } } }, { onUnauthorized });
    client.setToken('tok');
    await expect(client.ecg()).rejects.toBeInstanceOf(ApiError);
    expect(client.getToken()).toBeNull();
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
  });

  it('reports Retry-After on 429', async () => {
    const { client } = make({ 'POST /api/auth/login': { status: 429, body: { detail: 'slow down' }, headers: { 'Retry-After': '30' } } });
    await expect(client.login('a', 'b')).rejects.toMatchObject({ status: 429, retryAfterS: 30 });
  });

  it('maps a network failure to ApiError status 0', async () => {
    const client = new ApiClient({ baseUrl: 'http://api.test', fetchImpl: (async () => { throw new TypeError('down'); }) as unknown as typeof fetch });
    await expect(client.health()).rejects.toMatchObject({ status: 0, isNetwork: true });
  });
});

describe('consent and patient calls (C3)', () => {
  it('posts the consent body exactly as the contract says', async () => {
    const { client, calls } = make({ 'POST /api/consent': { body: { consent_id: 'c1', notice_version: '1' } } });
    expect(await client.createConsent('1')).toEqual({ consent_id: 'c1', notice_version: '1' });
    expect(calls[0].json).toEqual({ notice_version: '1', purposes: ['screening'], accepted: true });
  });

  it('adds only the optional purposes it is given', async () => {
    const { client, calls } = make({ 'POST /api/consent': { body: { consent_id: 'c1', notice_version: '2' } } });
    await client.createConsent('2', ['research_study']);
    expect(calls[0].json).toEqual({ notice_version: '2', purposes: ['screening', 'research_study'], accepted: true });
  });

  it('withdraws with DELETE /api/consent/{id}', async () => {
    const { client, calls } = make({ 'DELETE /api/consent/c%2F1': { status: 200, body: {} } });
    await client.withdrawConsent('c/1');
    expect(calls[0].method).toBe('DELETE');
  });

  it('403 consent_required calls the consent hook and is recognised', async () => {
    const onConsentRequired = vi.fn();
    const { client } = make({ 'POST /api/patient': { status: 403, body: { detail: 'consent_required' } } }, { onConsentRequired });
    const err = await client.registerPatient({ consent_id: 'x', age_years: 50, implanted_device: 'none', label: null }).catch((e) => e);
    expect(isConsentRequired(err)).toBe(true);
    expect(onConsentRequired).toHaveBeenCalledTimes(1);
  });

  it('a 403 with another detail is not consent_required', async () => {
    const onConsentRequired = vi.fn();
    const { client } = make({ 'POST /api/source': { status: 403, body: { detail: 'forbidden' } } }, { onConsentRequired });
    const err = await client.setSource('SERIAL').catch((e) => e);
    expect(isConsentRequired(err)).toBe(false);
    expect(onConsentRequired).not.toHaveBeenCalled();
  });
});

describe('refusalFrom (422 not_analysed)', () => {
  const refusal = { status: 'not_analysed', reason: 'population_not_evaluated', detail: 'Under 18.' };
  it('reads the contract body', () => {
    expect(refusalFrom(new ApiError(422, refusal))).toEqual(refusal);
  });
  it('reads a FastAPI-wrapped body', () => {
    expect(refusalFrom(new ApiError(422, { detail: refusal }))?.reason).toBe('population_not_evaluated');
  });
  it('ignores other 422 validation errors and other statuses', () => {
    expect(refusalFrom(new ApiError(422, { detail: [{ msg: 'field required' }] }))).toBeNull();
    expect(refusalFrom(new ApiError(400, refusal))).toBeNull();
    expect(refusalFrom(new Error('x'))).toBeNull();
  });
});

describe('normaliseNotice', () => {
  it('accepts text/version spellings and splits paragraphs', () => {
    expect(normaliseNotice({ notice_version: '1', text: 'A\n\nB' })).toEqual({ version: '1', paragraphs: ['A', 'B'], optionalPurposes: [] });
    expect(normaliseNotice({ version: 2, notice: ['A', 'B'] })).toEqual({ version: '2', paragraphs: ['A', 'B'], optionalPurposes: [] });
  });
  it('keeps only well-formed optional purposes', () => {
    const purposes = [
      { id: 'screening', required: true, description: 'S' }, { id: 'research_study', required: false, description: 'R' },
      { id: 'x', description: 'no required flag' }, null, 'y',
    ];
    expect(normaliseNotice({ version: '2', text: 'A', purposes }).optionalPurposes).toEqual([{ id: 'research_study', description: 'R' }]);
  });
  it('refuses a notice with no text or no version (consent must not be recorded against nothing)', () => {
    expect(() => normaliseNotice({ version: '1' })).toThrow(ApiError);
    expect(() => normaliseNotice({ text: 'x' })).toThrow(ApiError);
    expect(() => normaliseNotice(null)).toThrow(ApiError);
  });
});
