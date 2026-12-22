import { ApiClient } from './client';
import { BACKEND } from './config';
import { AuthSession } from './session';

export type HookEvent = 'consentRequired' | 'authNeeded';

/** Tiny event bus so the UI can react to what the client sees. consentRequired: a request got 403 consent_required.
 *  authNeeded: a request got 401 even though /api/health said no sign-in was needed. */
export class ApiHooks {
  private readonly handlers: Record<HookEvent, Set<() => void>> = { consentRequired: new Set(), authNeeded: new Set() };
  on(event: HookEvent, fn: () => void): () => void {
    this.handlers[event].add(fn);
    return () => { this.handlers[event].delete(fn); };
  }
  emit(event: HookEvent): void { for (const fn of [...this.handlers[event]]) fn(); }
}

export interface Api { client: ApiClient; session: AuthSession; hooks: ApiHooks }

/** Wires the client, the session and the hook bus together. */
export function createApi(opts: { baseUrl?: string; fetchImpl?: typeof fetch } = {}): Api {
  const hooks = new ApiHooks();
  const client: ApiClient = new ApiClient({
    baseUrl: opts.baseUrl ?? BACKEND,
    fetchImpl: opts.fetchImpl,
    onUnauthorized: () => { session.expire('unauthorized'); hooks.emit('authNeeded'); },
    onConsentRequired: () => hooks.emit('consentRequired'),
  });
  const session = new AuthSession(client);
  return { client, session, hooks };
}
