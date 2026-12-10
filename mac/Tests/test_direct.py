import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, call, patch

from aiohttp import TCPConnector

from mac_remote.direct import TunnelRunnerError, choose_public_url, run_direct
from mac_remote.resolver import wait_for_login


ROOT = Path(__file__).resolve().parents[1]
NAME = 'k7f2q9xam4vz'
URL = f'https://{NAME}.personal.serverregister.link'


class DirectTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / 'web').symlink_to(ROOT / 'web')
        self.runtime = Mock(previous_state={'tunnel': 'direct', 'url': URL})
        self.ready = asyncio.Event()
        self.runtime.ready.side_effect = lambda url: self.ready.set()
        self.command = self.enterContext(patch('mac_remote.direct.tunnelrunner', side_effect=self.register))
        self.enterContext(patch('mac_remote.direct.shutil.which', return_value='tunnelrunner'))
        self.enterContext(patch('mac_remote.direct.ensure_host', return_value={'ready': True}))

    async def register(self, executable, operation, *args):
        if operation == 'up':
            port, flag, name = args
            self.assertEqual(flag, '--name')
            return {'name': name, 'port': int(port), 'created': True}
        return {'removed': [args[0]]}

    async def test_recovers_stale_owned_route_and_reuses_old_link(self):
        marker = self.root / 'logs/runtime/tunnelrunner-route.json'
        marker.parent.mkdir(parents=True)
        marker.write_text(f'"{NAME}"')
        with patch('mac_remote.direct.choose_public_url', return_value=URL) as probe:
            worker = asyncio.create_task(run_direct(self.root, self.runtime, 'abcdefgh'))
            try:
                await asyncio.wait_for(self.ready.wait(), 5)
                self.runtime.ready.assert_called_once_with(URL)
                self.assertEqual(self.command.await_args_list[0], call('tunnelrunner', 'down', NAME))
                _, operation, port, flag, name = self.command.await_args.args
                self.assertEqual((operation, flag, name), ('up', '--name', NAME))
                gateway_id = probe.await_args.args[-1]
                local_url = f'http://127.0.0.1:{port}'
                await wait_for_login(local_url, connector=TCPConnector(), timeout=1,
                                     expected_gateway=gateway_id)
                with self.assertRaisesRegex(TimeoutError, 'different gateway'):
                    await wait_for_login(local_url, connector=TCPConnector(), timeout=.1,
                                         expected_gateway='other-session')
            finally:
                worker.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(worker, 5)
        self.assertEqual(self.command.await_args, call('tunnelrunner', 'down', NAME))

    async def test_stop_during_registration_waits_and_cleans_up(self):
        started = asyncio.Event()
        finish = asyncio.Event()

        async def register(executable, operation, *args):
            if operation == 'up':
                started.set()
                await finish.wait()
            return await self.register(executable, operation, *args)

        self.command.side_effect = register
        worker = asyncio.create_task(run_direct(self.root, self.runtime, 'abcdefgh'))
        try:
            await asyncio.wait_for(started.wait(), 5)
        finally:
            worker.cancel()
            finish.set()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(worker, 5)
        self.runtime.ready.assert_not_called()
        self.assertEqual(self.command.await_args, call('tunnelrunner', 'down', NAME))

    async def test_existing_route_is_left_to_its_owner(self):
        self.command.side_effect = None
        self.command.return_value = {'created': False}
        with self.assertRaisesRegex(TunnelRunnerError, 'owned by another session'):
            await asyncio.wait_for(run_direct(self.root, self.runtime, 'abcdefgh'), 5)
        self.runtime.ready.assert_not_called()
        self.command.assert_awaited_once()

    async def test_running_route_is_retried_once_without_changing_the_mac_link(self):
        responses = iter((200, 404, 200, 404, 404, 404, 200, 404, 404, 404))

        async def verify(url, *, connector, expected_gateway, timeout):
            await connector.close()
            if url == URL and next(responses) == 404:
                raise TimeoutError('HTTP 404 from the public login')

        with patch('mac_remote.direct.wait_for_login', side_effect=verify), \
                patch('mac_remote.direct.HEALTH_CHECK_INTERVAL', 0):
            with self.assertRaisesRegex(TunnelRunnerError, 'running TunnelRunner route stopped responding.*404'):
                await asyncio.wait_for(run_direct(self.root, self.runtime, 'abcdefgh'), 5)

        first, down, retry, final_down = self.command.await_args_list
        self.assertEqual(first, retry)
        self.assertEqual(down, call('tunnelrunner', 'down', NAME))
        self.assertEqual(final_down, down)
        self.assertEqual(self.runtime.ready.call_args_list, [call(URL), call(URL)])
        losses = [item for item in self.runtime.publish.call_args_list if item.kwargs.get('phase') == 'starting']
        self.assertEqual(losses, [call(phase='starting', url=None), call(phase='starting', url=None)])

    async def test_only_the_selected_public_port_can_be_advertised(self):
        async def verify(url, *, connector, expected_gateway, timeout):
            await connector.close()
            self.assertEqual(expected_gateway, 'bridge-identity')
            if url.endswith(':80'):
                raise TimeoutError('connection failed')

        with patch('mac_remote.direct.wait_for_login', side_effect=verify) as probe:
            self.assertEqual(await choose_public_url(NAME, 443, 'bridge-identity'), URL)
            with self.assertRaisesRegex(TunnelRunnerError, 'WAN TCP 80'):
                await choose_public_url(NAME, 80, 'bridge-identity')
        self.assertEqual([item.args[0] for item in probe.await_args_list], [URL, URL + ':80'])
