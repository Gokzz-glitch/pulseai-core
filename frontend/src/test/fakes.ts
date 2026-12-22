import { vi } from 'vitest';

/** Minimal controllable WebSocket for tests. Instances are collected in FakeWebSocket.instances. */
export class FakeWebSocket {
  static instances: FakeWebSocket[] = [];
  static reset(): void { FakeWebSocket.instances = []; }
  static get last(): FakeWebSocket { return FakeWebSocket.instances[FakeWebSocket.instances.length - 1]; }

  readyState = 0;
  sent: string[] = [];
  closed = false;
  onopen: ((e?: unknown) => void) | null = null;
  onmessage: ((e: { data: string }) => void) | null = null;
  onerror: ((e?: unknown) => void) | null = null;
  onclose: ((e: { code: number }) => void) | null = null;
  constructor(public url: string) { FakeWebSocket.instances.push(this); }

  send(data: string): void { this.sent.push(data); }
  close(): void { this.closed = true; this.readyState = 3; }

  // test helpers
  open(): void { this.readyState = 1; this.onopen?.(); }
  receive(obj: unknown): void { this.onmessage?.({ data: typeof obj === 'string' ? obj : JSON.stringify(obj) }); }
  serverClose(code = 1006): void { this.readyState = 3; this.onclose?.({ code }); }
}

export interface RouteReply { status?: number; body?: unknown; headers?: Record<string, string> }
export type Route = RouteReply | ((req: { url: string; method: string; headers: Headers; json: unknown }) => RouteReply | Promise<RouteReply>);

/** fetch double keyed by "METHOD /path" (query string ignored). Records every call. */
export function fakeFetch(routes: Record<string, Route | Route[]>) {
  const calls: Array<{ key: string; url: string; method: string; headers: Headers; json: unknown }> = [];
  const queues = new Map<string, Route[]>();
  for (const [k, v] of Object.entries(routes)) queues.set(k, Array.isArray(v) ? [...v] : [v]);
  const impl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method || 'GET').toUpperCase();
    const key = `${method} ${new URL(url).pathname}`;
    const headers = new Headers(init?.headers);
    let json: unknown = undefined;
    if (typeof init?.body === 'string') { try { json = JSON.parse(init.body); } catch { json = init.body; } }
    calls.push({ key, url, method, headers, json });
    const q = queues.get(key);
    if (!q || q.length === 0) return new Response(JSON.stringify({ detail: 'not routed in test' }), { status: 404 });
    const route = q.length > 1 ? q.shift()! : q[0];
    const r = typeof route === 'function' ? await route({ url, method, headers, json }) : route;
    const body = r.body === undefined ? null : JSON.stringify(r.body);
    return new Response(body, { status: r.status ?? 200, headers: r.headers });
  });
  return { fetch: impl as unknown as typeof fetch, calls, impl };
}
