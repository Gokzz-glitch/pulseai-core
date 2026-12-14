"""No external dependencies except the demo gateway's aiohttp package."""
import asyncio
import http.client
from pathlib import Path
import socket
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import remote_sender
import replay_gateway
from replay_gateway import session, origin
from aiohttp import ClientSession, web


class TestLocalSession(unittest.TestCase):
    def test_windows_disconnect_and_shutdown_five_runs(self):
        policy = asyncio.get_event_loop_policy()
        selector = asyncio.SelectorEventLoop
        setup, cleanup = web.AppRunner.setup, web.AppRunner.cleanup
        loops, tasks, cancelled, errors, backends = [], [], [], [], []

        async def echo(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            async for msg in ws:
                await ws.send_str(msg.data)
            return ws

        async def pending():
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.append(True)

        async def setup_with_backend(runner):
            await setup(runner)
            loop = asyncio.get_running_loop()
            loops.append(loop)
            loop.set_exception_handler(lambda loop, context: errors.append(context))
            tasks.append(asyncio.create_task(pending()))
            app = web.Application()
            app.router.add_get('/ws', echo)
            backend = web.AppRunner(app, access_log=None, shutdown_timeout=0.1)
            await setup(backend)
            backends.append(backend)
            await web.TCPSite(backend, '127.0.0.1', backend_port).start()

        async def cleanup_with_backend(runner):
            try:
                await cleanup(runner)
            finally:
                await cleanup(backends.pop())

        async def connect(client, options, token):
            ws = await client.ws_connect(options.dashboard + '/ws', headers={
                'Origin': options.dashboard, 'Cookie': 'private-replay=' + token})
            await ws.send_str('synthetic')
            self.assertEqual((await ws.receive(timeout=3)).data, 'synthetic')
            return ws

        with patch.object(replay_gateway, 'sys', SimpleNamespace(platform='win32')), \
                patch.object(asyncio, 'SelectorEventLoop', wraps=selector) as create, \
                patch.object(web.AppRunner, 'setup', setup_with_backend), \
                patch.object(web.AppRunner, 'cleanup', cleanup_with_backend):
            for run in range(5):
                with self.subTest(run=run + 1):
                    with socket.socket() as front, socket.socket() as backend:
                        front.bind(('127.0.0.1', 0))
                        backend.bind(('127.0.0.1', 0))
                        port = front.getsockname()[1]
                        backend_port = backend.getsockname()[1]
                    options = SimpleNamespace(dashboard=f'http://127.0.0.1:{port}',
                                              backend=f'http://127.0.0.1:{backend_port}',
                                              ui='http://127.0.0.1:2', api_key='test-only')
                    async def exercise():
                        async with ClientSession(trust_env=False) as client:
                            with session(options) as token:
                                ws = await connect(client, options, token)
                                ws._writer.transport.abort()  # abrupt browser disconnect
                                live = await connect(client, options, token)
                            await live.close()

                    asyncio.run(exercise())
                    self.assertTrue(loops[-1].is_closed())
                    self.assertIsInstance(loops[-1], selector)
                    self.assertFalse(asyncio.all_tasks(loops[-1]))
            self.assertEqual(create.call_count, 5)
        self.assertIs(asyncio.get_event_loop_policy(), policy)
        self.assertEqual(len(cancelled), 5)
        self.assertTrue(all(task.cancelled() for task in tasks))
        self.assertEqual(errors, [])
        self.assertEqual(backends, [])

    def test_startup_failure_closes_loop(self):
        loops = []
        factory = asyncio.new_event_loop

        def create_loop():
            loop = factory()
            loops.append(loop)
            return loop

        with socket.socket() as occupied:
            occupied.bind(('127.0.0.1', 0))
            occupied.listen()
            options = SimpleNamespace(dashboard=f'http://127.0.0.1:{occupied.getsockname()[1]}',
                                      backend='http://127.0.0.1:1', ui='http://127.0.0.1:2',
                                      api_key='test-only')
            with patch.object(replay_gateway, 'sys', SimpleNamespace(platform='linux')), \
                    patch.object(asyncio, 'new_event_loop', side_effect=create_loop):
                with self.assertRaises(OSError):
                    with session(options):
                        self.fail('An occupied port must fail startup')
        self.assertEqual(len(loops), 1)
        self.assertTrue(loops[0].is_closed())

    def test_explicit_loopback(self):
        for url in ['http://example.invalid:8000', 'http://localhost:8080/other',
                    'http://user@localhost:8123', 'http://127.0.0.1:8000?value=foo',
                    'http://127.0.0.1']:
            with self.assertRaises(ValueError):
                origin(url)

    def test_private_routes(self):
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            port = s.getsockname()[1]
        options = SimpleNamespace(dashboard=f'http://127.0.0.1:{port}', backend='http://127.0.0.1:1',
                                  ui='http://127.0.0.1:2', api_key='test-only')
        def status(path, headers=None, method='GET'):
            client = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
            try:
                client.request(method, path, headers=headers or {})
                return client.getresponse().status
            finally:
                client.close()
        with session(options) as token:
            cookie = {'Cookie': 'private-replay=' + token}
            self.assertEqual(status('/api/replay'), 401)
            self.assertEqual(status('/ws'), 401)
            self.assertEqual(status('/api/upload', cookie, 'POST'), 403)
            self.assertEqual(status('/api/source', cookie, 'POST'), 403)
            self.assertEqual(status('/api/replay/start', cookie, 'POST'), 403)
            self.assertEqual(status('/api/replay', dict(cookie, Origin='https://example.invalid')), 403)
            self.assertEqual(status('/api/replay', dict(cookie, Host='example.invalid')), 401)

    def test_synthetic_sender(self):
        with patch.object(http.client, 'HTTPConnection') as create:
            for url, count in [('http://other.invalid:9999/api/ingest', 1),
                               ('http://127.0.0.1:9999/api/ingest', 65),
                               ('http://127.0.0.1:9999/api/ingest?x=y', 1)]:
                with self.assertRaises(ValueError):
                    remote_sender.check(url, count, 'test-only')
            create.assert_not_called()
            create.return_value.getresponse.return_value.status = 200
            remote_sender.check('http://127.0.0.1:2222/api/ingest', 2, 'test-only')
            self.assertEqual(create.return_value.request.call_count, 2)
            create.return_value.close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
