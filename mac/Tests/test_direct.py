import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, call, patch

from aiohttp import TCPConnector

from mac_remote.direct import TunnelRunnerError, choose_public_url, current_url, run_direct
from mac_remote.resolver import wait_for_login

ROOT = Path(__file__).resolve().parents[1]
ROUTE = {
    'name': 'k7f2q9xam4vz',
    'url': 'https://k7f2q9xam4vz.personal.serverregister.link:8443',
    'created': True,
    'tls': 'ready',
}


class DirectTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        work = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(work)
        (self.root / 'web').symlink_to(ROOT / 'web')
        self.runtime = Mock()
        self.ready = asyncio.Event()
        self.runtime.ready.side_effect = lambda url: self.ready.set()
        self.command = self.enterContext(patch('mac_remote.direct.tunnelrunner'))
        self.enterContext(patch('mac_remote.direct.shutil.which', return_value='tunnelrunner'))
        self.enterContext(patch('mac_remote.direct.ensure_host', return_value={'ready': True}))

    async def stop(self, worker):
        worker.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(worker, 5)

    async def test_registers_loopback_gateway_and_removes_route_by_name(self):
        self.command.side_effect = [ROUTE, {'removed': [ROUTE['name']]}]
        worker = asyncio.create_task(run_direct(self.root, self.runtime, 'abcdefgh'))
        self.addAsyncCleanup(self.stop, worker)
        await asyncio.wait_for(self.ready.wait(), 5)
        self.runtime.ready.assert_called_once_with(ROUTE['url'])
        executable, command, port = self.command.await_args.args
        self.assertEqual((executable, command), ('tunnelrunner', 'up'))
        self.assertNotEqual(int(port), 8443)
        _, writer = await asyncio.wait_for(asyncio.open_connection('127.0.0.1', int(port)), 5)
        writer.close()
        await asyncio.wait_for(writer.wait_closed(), 5)
        await self.stop(worker)
        self.assertEqual(self.command.await_args_list, [
            call('tunnelrunner', 'up', port),
            call('tunnelrunner', 'down', ROUTE['name']),
        ])
        with self.assertRaises(ConnectionRefusedError):
            await asyncio.wait_for(asyncio.open_connection('127.0.0.1', int(port)), 5)

    async def test_stop_during_registration_waits_for_route_then_removes_it(self):
        started = asyncio.Event()
        finish = asyncio.Event()

        async def register(executable, action, target):
            if action == 'up':
                started.set()
                await finish.wait()
                return ROUTE
            return {'removed': [target]}

        self.command.side_effect = register
        worker = asyncio.create_task(run_direct(self.root, self.runtime, 'abcdefgh'))
        self.addAsyncCleanup(self.stop, worker)
        try:
            await asyncio.wait_for(started.wait(), 5)
        finally:
            worker.cancel()
            finish.set()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(worker, 5)
        self.runtime.ready.assert_not_called()
        self.assertEqual(self.command.await_args, call('tunnelrunner', 'down', ROUTE['name']))

    async def test_existing_route_is_left_to_its_owner(self):
        self.command.return_value = {**ROUTE, 'created': False}
        with self.assertRaisesRegex(RuntimeError, 'belongs to another session'):
            await asyncio.wait_for(run_direct(self.root, self.runtime, 'abcdefgh'), 5)
        self.runtime.ready.assert_not_called()
        self.command.assert_awaited_once()

    async def test_pending_tls_is_checked_before_publishing_url(self):
        self.command.side_effect = [
            {**ROUTE, 'tls': 'pending', 'url': ROUTE['url'].removesuffix(':8443')},
            {'tunnels': [ROUTE]}, {'removed': [ROUTE['name']]},
        ]
        worker = asyncio.create_task(run_direct(self.root, self.runtime, 'abcdefgh'))
        self.addAsyncCleanup(self.stop, worker)
        await asyncio.wait_for(self.ready.wait(), 5)
        self.assertEqual(self.command.await_args, call('tunnelrunner', 'status', ROUTE['name']))
        self.runtime.ready.assert_called_once_with(ROUTE['url'])

    async def test_refreshes_only_the_same_host_in_either_direction(self):
        portless = ROUTE['url'].removesuffix(':8443')
        other = {'url': 'https://other.personal.serverregister.link:8443'}
        self.command.return_value = {'tunnels': [other, ROUTE]}
        self.assertEqual(await current_url(portless), ROUTE['url'])
        self.command.assert_awaited_once_with('tunnelrunner', 'list')
        self.command.return_value = {'tunnels': [other, {**ROUTE, 'url': portless}]}
        self.assertEqual(await current_url(ROUTE['url']), portless)

    async def test_keeps_previous_url_when_the_route_cannot_be_read(self):
        self.command.return_value = {'tunnels': []}
        self.assertEqual(await current_url(ROUTE['url']), ROUTE['url'])
        self.command.side_effect = TunnelRunnerError('busy')
        self.assertEqual(await current_url(ROUTE['url']), ROUTE['url'])

    async def test_explicit_ports_verify_preferred_https_before_advertising(self):
        async def verify(url, *, connector, expected_gateway, timeout):
            await connector.close()
            self.assertEqual(expected_gateway, 'bridge-identity')

        with patch('mac_remote.direct.wait_for_login', side_effect=verify) as probe:
            portless = ROUTE['url'].removesuffix(':8443')
            for preference, expected in ((443, portless), (80, portless + ':80')):
                self.assertEqual(await choose_public_url(ROUTE['url'], preference, 'bridge-identity'), expected)
            self.assertEqual([item.args[0] for item in probe.await_args_list], [portless, portless + ':80'])

    async def test_failed_preferred_port_preserves_configured_url_only_if_verified(self):
        async def verify(url, *, connector, **kwargs):
            await connector.close()
            if url != ROUTE['url']:
                raise asyncio.TimeoutError

        with patch('mac_remote.direct.wait_for_login', side_effect=verify):
            self.assertEqual(await choose_public_url(ROUTE['url'], 80, 'bridge-identity'), ROUTE['url'])
            with self.assertRaises(TunnelRunnerError):
                await choose_public_url(ROUTE['url'].removesuffix(':8443'), 80, 'bridge-identity')

    async def test_managed_gateway_returns_a_unique_identity_required_by_the_probe(self):
        self.command.side_effect = [ROUTE, {'removed': [ROUTE['name']]}]
        with patch('mac_remote.direct.choose_public_url', return_value=ROUTE['url']) as choose:
            worker = asyncio.create_task(run_direct(self.root, self.runtime, 'abcdefgh', preferred_port=80))
            self.addAsyncCleanup(self.stop, worker)
            await asyncio.wait_for(self.ready.wait(), 5)
            self.runtime.publish.assert_any_call(preferred_port=80)
            local_port = self.command.await_args.args[-1]
            local_url = f'http://127.0.0.1:{local_port}/'
            await wait_for_login(local_url, connector=TCPConnector(), timeout=1,
                                 expected_gateway=choose.await_args.args[-1])
            with self.assertRaises(asyncio.TimeoutError):
                await wait_for_login(local_url, connector=TCPConnector(), timeout=.1,
                                     expected_gateway='different-session')
