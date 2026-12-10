import asyncio
import json
from pathlib import Path
import struct
import unittest
from unittest.mock import patch
from aiohttp.test_utils import TestClient, TestServer
from mac_remote.gateway import BrowserFiles, Gate, create_app
from mac_remote.native import packet
from mac_remote.background import control, next_cutoff, InstanceLock, BridgeRuntime
from datetime import datetime
import tempfile
import hashlib
import logging
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
class Backend:
    @staticmethod
    async def status(root): return {'ready': False, 'message': 'Screen Recording permission required; no prompt opened.'}

class GateTests(unittest.TestCase):
    def test_tampering(self):
        gate = Gate('abcdefgh'); token = gate.issue()
        self.assertTrue(gate.session(token)); self.assertIsNone(gate.session(token + 'a'))
    def test_old_session_revoked(self):
        gate = Gate('abcdefgh'); token = gate.issue(); gate.issue()
        self.assertIsNone(gate.session(token))
    def test_expiry(self):
        gate = Gate('abcdefgh'); token = gate.issue()
        with patch('time.monotonic', return_value=10**12): self.assertIsNone(gate.session(token))
    def test_rate_limit_expiry(self):
        gate = Gate('abcdefgh'); gate.attempts('a').extend([0, 0, 0])
        self.assertEqual(len(gate.attempts('a')), 0)
    def test_cutoff(self):
        self.assertEqual(next_cutoff(datetime(2026, 10, 19, 14, 44)), datetime(2026, 10, 19, 14, 45))
        self.assertEqual(next_cutoff(datetime(2026, 10, 19, 14, 45)), datetime(2026, 10, 20, 14, 45))
    def test_single_instance_lock(self):
        with tempfile.TemporaryDirectory() as temporary:
            a, b = InstanceLock(Path(temporary)), InstanceLock(Path(temporary))
            self.assertTrue(a.acquire()); self.assertFalse(b.acquire()); a.close()
            self.assertTrue(b.acquire()); b.close()

class HTTPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = TestClient(TestServer(create_app(ROOT, 'abcdefgh', backend=Backend)))
        await self.client.start_server()
        self.origin = str(self.client.make_url('')).rstrip('/')
    async def asyncTearDown(self): await self.client.close()
    async def login(self, password='abcdefgh', origin=None):
        return await self.client.post('/login', data={'password': password},
            headers={'Origin': origin or self.origin}, allow_redirects=False)
    async def test_gate(self):
        response = await self.client.get('/desktop', allow_redirects=False)
        self.assertEqual(response.status, 302)

    async def test_login_accepts_matching_https_origin_on_port_80(self):
        host = 'mac.personal.serverregister.link:80'
        for origin, expected in (('http://' + host, 403),
                                 ('https://' + host.removesuffix(':80'), 403),
                                 ('https://' + host, 302)):
            response = await self.client.post('/login', data={'password': 'abcdefgh'},
                headers={'Host': host, 'Origin': origin}, allow_redirects=False)
            self.assertEqual(response.status, expected)
        self.assertTrue(response.cookies['__Host-mac-remote']['secure'])

    async def test_live_browser_update_preserves_auth_and_url(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        browser = root / 'web'
        browser.mkdir()
        (browser / 'login.html').write_text('<form>{{ERROR}}</form>')
        page = browser / 'desktop.html'
        page.write_text('before')
        files = BrowserFiles(root)
        runtime = BridgeRuntime(root)
        self.assertTrue(await runtime.open())
        self.addAsyncCleanup(runtime.close)
        runtime.reload_web = files.reload
        runtime.publish(live_updates=True)
        runtime.ready('https://fixture.invalid')
        async with TestClient(TestServer(create_app(root, 'abcdefgh', backend=Backend, browser_files=files))) as client:
            login = await client.post('/login', data={'password': 'abcdefgh'},
                headers={'Origin': str(client.make_url('')).rstrip('/')}, allow_redirects=False)
            self.assertEqual(login.status, 302)
            page.write_text('after')
            self.assertEqual(await (await client.get('/desktop')).text(), 'before')
            result = await asyncio.to_thread(control, root, 'update')
            self.assertEqual(result['update_state'], 'applied')
            self.assertEqual(result['url'], 'https://fixture.invalid')
            self.assertEqual(await (await client.get('/desktop')).text(), 'after')
            page.unlink()
            result = await asyncio.to_thread(control, root, 'update')
            self.assertEqual(result['update_state'], 'failed')
            self.assertEqual(await (await client.get('/desktop')).text(), 'after')
    async def test_three_attempts_keep_form(self):
        for expected in [401, 401, 429]:
            response = await self.login('wrong')
            self.assertEqual(response.status, expected)
            self.assertIn('<form', await response.text())
        self.assertEqual((await self.login()).status, 429)
    async def test_thirty_second_rate_limit_reset(self):
        now = [1000.0]
        with patch('mac_remote.gateway.time', SimpleNamespace(monotonic=lambda: now[0])):
            for expected in [401, 401, 429]:
                response = await self.login('wrong')
                self.assertEqual(response.status, expected)
            self.assertIn('30 seconds', await response.text())
            self.assertIn('<form', await response.text())
            now[0] = 1029.99
            self.assertEqual((await self.login()).status, 429)
            response = await self.client.post('/login', data={'password': 'abcdefgh'},
                headers={'Origin': self.origin, 'CF-Connecting-IP': '192.0.2.5'}, allow_redirects=False)
            self.assertEqual(response.status, 302)
            now[0] = 1030.0
            self.assertEqual((await self.login()).status, 302)
    async def test_direct_lockout_uses_proxy_supplied_address(self):
        host = 'k7f2q9xam4vz.personal.serverregister.link'
        app = create_app(ROOT, 'abcdefgh', backend=Backend, tunnel='direct')
        async with TestClient(TestServer(app)) as client:
            async def login(password, forwarded):
                return await client.post('/login', data={'password': password}, allow_redirects=False,
                    headers={'Host': host, 'Origin': 'https://' + host, 'X-Forwarded-For': forwarded})

            for attempt, status in enumerate((401, 401, 429)):
                response = await login('wrong', f'192.0.2.{attempt}, 198.51.100.1')
                self.assertEqual(response.status, status)
            self.assertEqual((await login('abcdefgh', '198.51.100.1')).status, 429)
            response = await login('abcdefgh', '198.51.100.2')
            self.assertEqual(response.status, 302)
            self.assertTrue(response.cookies['__Host-mac-remote']['secure'])
    async def test_origin(self):
        self.assertEqual((await self.login(origin='https://attacker.invalid')).status, 403)
    async def test_direct_origin_includes_the_port(self):
        hostname = 'desktop.personal.serverregister.link'
        host = hostname + ':8443'
        app = create_app(ROOT, 'abcdefgh', backend=Backend, tunnel='direct')
        async with TestClient(TestServer(app)) as client:
            for origin, expected in ((f'https://{hostname}', 403),
                                     (f'https://{host}', 302)):
                response = await client.post('/login', data={'password': 'abcdefgh'},
                    headers={'Host': host, 'Origin': origin}, allow_redirects=False)
                self.assertEqual(response.status, expected)
            self.assertTrue(response.cookies['__Host-mac-remote']['secure'])
    async def test_auth_and_permissions(self):
        response = await self.login()
        self.assertEqual(response.status, 302)
        self.assertTrue(response.cookies['mac-remote-local']['httponly'])
        self.assertEqual(response.cookies['mac-remote-local']['samesite'], 'Strict')
        response = await self.client.get('/api/status')
        self.assertFalse((await response.json())['ready'])
        self.assertEqual((await self.client.get('/desktop')).status, 200)
    async def test_ws_origin(self):
        await self.login()
        response = await self.client.get('/stream', headers={'Origin': 'https://attacker.invalid'})
        self.assertEqual(response.status, 403)
    async def test_static_auth(self):
        self.assertEqual((await self.client.get('/assets/desktop.js', allow_redirects=False)).status, 302)
        self.assertEqual((await self.client.get('/public/login.css')).status, 200)
    async def test_diagnostics_require_login_and_origin(self):
        response = await self.client.post('/api/diagnostics', json={'event':'ws-open'}, allow_redirects=False)
        self.assertEqual(response.status, 302)
        await self.login()
        response = await self.client.post('/api/diagnostics', json={'event':'ws-open'},
            headers={'Origin':'https://attacker.invalid'})
        self.assertEqual(response.status, 403)
    async def test_diagnostics_allowlist_and_redaction(self):
        await self.login()
        logger_name = 'mac_remote.connections.' + hashlib.sha256(str(ROOT).encode()).hexdigest()[:12]
        with self.assertLogs(logger_name, level=logging.INFO) as logs:
            response = await self.client.post('/api/diagnostics', headers={'Origin':self.origin},
                json={'event':'stalled','frames':0,'videoPackets':25,'decoderState':'closed',
                    'password':'never-store-this','screen':'never-store-this','input':'never-store-this'})
        self.assertEqual(response.status, 204)
        self.assertIn('client.stalled', logs.output[0])
        self.assertIn('videoPackets', logs.output[0])
        self.assertNotIn('never-store-this', logs.output[0])
    async def test_diagnostics_bounded_and_malformed(self):
        await self.login()
        headers = {'Origin':self.origin}
        response = await self.client.post('/api/diagnostics', headers=headers, data='{')
        self.assertEqual(response.status, 400)
        for _ in range(119):
            response = await self.client.post('/api/diagnostics', headers=headers, json={'event':'progress','frames':1})
            self.assertEqual(response.status, 204)
        response = await self.client.post('/api/diagnostics', headers=headers, json={'event':'progress'})
        self.assertEqual(response.status, 429)
    async def test_oversize_packet(self):
        reader = asyncio.StreamReader(); reader.feed_data(struct.pack('!I', 100_000_000))
        with self.assertRaises(ValueError): await packet(reader)
    async def test_eof(self):
        reader = asyncio.StreamReader(); reader.feed_data(struct.pack('!I', 10) + b'abc'); reader.feed_eof()
        with self.assertRaises(asyncio.IncompleteReadError): await packet(reader)
    async def test_public_readiness_requires_our_login_page(self):
        from aiohttp import TCPConnector
        from mac_remote.resolver import wait_for_login
        await wait_for_login(self.origin, connector=TCPConnector(), timeout=1)
    async def test_daily_cutoff_cancels_worker(self):
        with tempfile.TemporaryDirectory() as temporary:
            current=[datetime(2026,10,19,14,44)]
            runtime=BridgeRuntime(Path(temporary),now=lambda:current[0])
            self.assertTrue(await runtime.open())
            stopped=[]
            async def operation():
                try: await asyncio.Future()
                finally: stopped.append(True)
            current[0]=datetime(2026,10,19,14,46)
            await runtime.supervise(operation())
            self.assertTrue(stopped)
            self.assertIn('2:45',runtime.state['reason'])
            await runtime.close()

if __name__ == '__main__': unittest.main()
