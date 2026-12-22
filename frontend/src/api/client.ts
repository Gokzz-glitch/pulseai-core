import { ApiError } from './errors';
import type {
  ConsentResponse, EcgResponse, HealthInfo, LoginResponse, MeResponse, PatientRequest,
  PredictionPayload, PrivacyNotice, ReplayCatalogue,
} from './types';

export interface ApiClientOptions {
  baseUrl: string;
  fetchImpl?: typeof fetch;
  timeoutMs?: number;
  /** Called when a request got 401: the token (if any) is gone, show sign-in. */
  onUnauthorized?: () => void;
  /** Called when any request got 403 consent_required: back to the consent step. */
  onConsentRequired?: () => void;
}

/**
 * Small typed REST client. The bearer token lives ONLY in this object's memory: it is never
 * written to localStorage, sessionStorage, cookies or the URL (a reload signs the user out, on purpose).
 */
export class ApiClient {
  private token: string | null = null;
  private readonly opts: ApiClientOptions;

  constructor(opts: ApiClientOptions) { this.opts = opts; }

  setToken(token: string | null): void { this.token = token; }
  getToken(): string | null { return this.token; }
  get baseUrl(): string { return this.opts.baseUrl; }

  async request<T>(path: string, init: RequestInit & { json?: unknown; skipAuthHandling?: boolean } = {}): Promise<T> {
    const { json, skipAuthHandling, ...rest } = init;
    const headers = new Headers(rest.headers);
    headers.set('Accept', 'application/json');
    if (json !== undefined) headers.set('Content-Type', 'application/json');
    const sentToken = this.token;
    if (sentToken) headers.set('Authorization', `Bearer ${sentToken}`);

    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), this.opts.timeoutMs ?? 10_000);
    let res: Response;
    try {
      res = await (this.opts.fetchImpl ?? fetch)(`${this.opts.baseUrl}${path}`, {
        ...rest,
        headers,
        body: json !== undefined ? JSON.stringify(json) : rest.body,
        signal: ctrl.signal,
        credentials: 'omit',
      });
    } catch {
      throw new ApiError(0, null);
    } finally {
      clearTimeout(timer);
    }

    let body: unknown = null;
    const text = await res.text().catch(() => '');
    if (text) { try { body = JSON.parse(text); } catch { body = { detail: text.slice(0, 200) }; } }

    if (!res.ok) {
      const ra = Number(res.headers.get('Retry-After'));
      const err = new ApiError(res.status, body, Number.isFinite(ra) && ra > 0 ? ra : undefined);
      // A 401 on any call except sign-in itself means credentials are needed (or the token we sent is no
      // longer good): drop it and let the app show sign-in. A 401 from /api/auth/login is just "wrong password".
      if (res.status === 401 && !skipAuthHandling) {
        if (sentToken && this.token === sentToken) this.token = null;
        this.opts.onUnauthorized?.();
      }
      if (res.status === 403 && err.detail === 'consent_required') this.opts.onConsentRequired?.();
      throw err;
    }
    return body as T;
  }

  // --- open endpoint -------------------------------------------------------------------------
  health(): Promise<HealthInfo> { return this.request('/api/health'); }

  // --- C1 auth -------------------------------------------------------------------------------
  login(username: string, password: string): Promise<LoginResponse> {
    return this.request('/api/auth/login', { method: 'POST', json: { username, password }, skipAuthHandling: true });
  }
  me(): Promise<MeResponse> { return this.request('/api/auth/me'); }
  refresh(): Promise<LoginResponse> { return this.request('/api/auth/refresh', { method: 'POST' }); }
  logout(): Promise<unknown> { return this.request('/api/auth/logout', { method: 'POST', skipAuthHandling: true }); }

  // --- C3 consent and patient ---------------------------------------------------------------
  async privacyNotice(): Promise<PrivacyNotice> { return normaliseNotice(await this.request('/api/privacy/notice')); }
  createConsent(noticeVersion: string, optionalPurposes: string[] = []): Promise<ConsentResponse> {
    return this.request('/api/consent', {
      method: 'POST',
      json: { notice_version: noticeVersion, purposes: ['screening', ...optionalPurposes], accepted: true },
    });
  }
  withdrawConsent(consentId: string): Promise<unknown> {
    return this.request(`/api/consent/${encodeURIComponent(consentId)}`, { method: 'DELETE' });
  }
  registerPatient(req: PatientRequest): Promise<{ eligibility_confirmed?: boolean } & Record<string, unknown>> {
    return this.request('/api/patient', { method: 'POST', json: req });
  }

  // --- data -----------------------------------------------------------------------------------
  ecg(): Promise<EcgResponse> { return this.request('/api/ecg'); }
  diagnostic(): Promise<Record<string, unknown> & { last_prediction?: PredictionPayload }> { return this.request('/api/diagnostic'); }
  replayCatalogue(): Promise<ReplayCatalogue> { return this.request('/api/replay'); }
  startReplay(record: string, speed: number): Promise<Record<string, unknown>> {
    return this.request(`/api/replay/start?record=${encodeURIComponent(record)}&speed=${encodeURIComponent(String(speed))}`, { method: 'POST' });
  }
  setSource(source: string): Promise<unknown> {
    return this.request(`/api/source?source=${encodeURIComponent(source)}`, { method: 'POST' });
  }
}

/**
 * The contract says the notice endpoint returns "the notice text and version" without naming the
 * fields, so accept the plausible spellings. UNVERIFIED against the real backend.
 */
export function normaliseNotice(raw: unknown): PrivacyNotice {
  const o = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>;
  const version = [o.notice_version, o.version].find((v) => typeof v === 'string' || typeof v === 'number');
  const textRaw = [o.text, o.notice, o.notice_text, o.body, o.content].find((v) => typeof v === 'string' || Array.isArray(v));
  const paragraphs = (Array.isArray(textRaw) ? textRaw : typeof textRaw === 'string' ? textRaw.split(/\n{2,}/) : [])
    .map((p) => String(p).trim()).filter(Boolean);
  if (version === undefined || paragraphs.length === 0) throw new ApiError(502, { detail: 'notice_malformed' });
  const optionalPurposes = (Array.isArray(o.purposes) ? o.purposes : [])
    .filter((p): p is { id: string; required: false; description: string } => !!p && typeof p === 'object'
      && p.required === false && typeof p.id === 'string' && typeof p.description === 'string')
    .map(({ id, description }) => ({ id, description }));
  return { version: String(version), paragraphs, optionalPurposes };
}
