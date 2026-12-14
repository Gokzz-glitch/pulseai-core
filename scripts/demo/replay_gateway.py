"""Loopback-only, read-limited replay gateway. This is not a deployment server."""
import asyncio
from contextlib import contextmanager
from queue import Queue
import secrets
import sys
from threading import Thread
from urllib.parse import urlsplit

from aiohttp import ClientSession, WSMsgType, web

READS = frozenset(('/api/ecg', '/api/health', '/api/diagnostic', '/api/replay'))


def origin(value):
    url = urlsplit(value)
    if (url.scheme != 'http' or url.hostname not in {'localhost', '127.0.0.1'} or not url.port
            or value != f'http://{url.hostname}:{url.port}'):
        raise ValueError("Specify an exact loopback origin with an explicit port")
    return value


@contextmanager
def session(a):
    front, backend, ui = map(origin, (a.dashboard, a.backend, a.ui))
    if len({urlsplit(v).port for v in (front, backend, ui)}) != 3:
        raise ValueError('Demo ports must be distinct')
    if not a.api_key:
        raise ValueError('Provide PULSEAI_API_KEY in the local environment')
    ticket = secrets.token_urlsafe(32)
    key_headers = {'X-API-Key': a.api_key}

    async def dispatch(r):
        if (r.host != urlsplit(front).netloc or not secrets.compare_digest(
                r.cookies.get('private-replay', '').encode(), ticket.encode())):
            raise web.HTTPUnauthorized()
        if r.headers.get('Origin', front) != front:
            raise web.HTTPForbidden()
        async with ClientSession(trust_env=False) as client:
            if r.path == '/ws' and not r.query_string and r.headers.get('Origin') == front:
                async with client.ws_connect(backend + '/ws', headers=key_headers) as peer:
                    ws = web.WebSocketResponse()
                    await ws.prepare(r)

                    async def forward():
                        async for msg in peer:
                            if msg.type == WSMsgType.TEXT:
                                await ws.send_str(msg.data)
                        await ws.close()

                    task = asyncio.create_task(forward())
                    try:
                        async for msg in ws:
                            if msg.type == WSMsgType.TEXT:
                                await peer.send_str(msg.data)
                    finally:
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                    return ws
            if r.method == 'POST' and r.path == '/api/replay/start' and r.headers.get('Origin') == front:
                if set(r.query) != {'record', 'speed'}:
                    raise web.HTTPBadRequest()
                url, headers = backend + r.path, key_headers
            elif r.method == 'GET' and r.path in READS:
                url, headers = backend + r.path, key_headers
            elif r.method == 'GET' and (r.path in ('/', '/favicon.ico') or r.path.startswith('/assets/')):
                url, headers = ui + r.path, {}
            else:
                raise web.HTTPForbidden()
            async with client.request(r.method, url, headers=headers, params=r.query,
                                      allow_redirects=False) as res:
                return web.Response(status=res.status, body=await res.read(), content_type=res.content_type,
                                    headers={'Cache-Control': 'no-store', 'X-Frame-Options': 'DENY',
                                             'Referrer-Policy': 'no-referrer', 'X-Content-Type-Options': 'nosniff'})

    ready = Queue()

    async def serve():
        app = web.Application()
        app.router.add_route('*', '/{path:.*}', dispatch)
        runner = web.AppRunner(app, access_log=None, shutdown_timeout=2)
        try:
            await runner.setup()
            await web.TCPSite(runner, '127.0.0.1', urlsplit(front).port).start()
            end = asyncio.Event()
            ready.put((asyncio.get_running_loop(), end))
            await end.wait()
        except Exception as err:
            ready.put(err)
        finally:
            await runner.cleanup()

    def run():
        # Keep Windows loopback sockets off Proactor without changing process policy.
        factory = asyncio.SelectorEventLoop if sys.platform == 'win32' else asyncio.new_event_loop
        with asyncio.Runner(loop_factory=factory) as runner:
            runner.run(serve())

    thread = Thread(target=run, daemon=True)
    thread.start()
    state = ready.get(timeout=12)
    if isinstance(state, Exception):
        thread.join(timeout=8)
        raise state
    loop, end = state
    try:
        yield ticket
    finally:
        loop.call_soon_threadsafe(end.set)
        thread.join(timeout=8)
        if thread.is_alive():
            raise RuntimeError('Replay gateway did not shut down')
