import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, call, patch

from mac_remote.direct import TunnelRunnerError, current_url, run_direct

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
