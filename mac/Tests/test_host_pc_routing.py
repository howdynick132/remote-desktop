from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from mac_remote import routing
from mac_remote.direct import verify_route
from mac_remote.terminal import render_settings

CODE = '28' * 16
NAME = 'fixture'


class HostPCRoutingTests(unittest.IsolatedAsyncioTestCase):
    def test_settings_uses_one_action_and_private_storage(self):
        frame = render_settings('Mac Remote Desktop', {}, '0.1.8', 443, 2, routing='Off')
        self.assertIn('Route through host PC', frame)
        self.assertIn('Host PC routing  Off', frame)

    async def test_pairing_failure_keeps_direct_session_available(self):
        with patch.object(routing, 'lease', new=AsyncMock(return_value=False)):
            async with routing.registered(('192.168.1.5', CODE), NAME, 8443, 'fixture-gateway') as routed:
                verify = AsyncMock(return_value='https://fixture.example:80')
                self.assertEqual(await verify_route(verify, NAME, 80, 'fixture-gateway', routed),
                                 'https://fixture.example:80')
                verify.assert_awaited_once_with(NAME, 80, 'fixture-gateway')

    async def test_paired_session_verifies_443_and_unregisters(self):
        with patch.object(routing, 'lease', new=AsyncMock(return_value=True)) as lease, patch.object(
                routing, 'wait_for_login', new=AsyncMock()):
            async with routing.registered(('192.168.1.5', CODE), NAME, 8443, 'fixture-gateway') as routed:
                verify = AsyncMock(return_value='https://fixture.example')
                await verify_route(verify, NAME, 80, 'fixture-gateway', routed)
                verify.assert_awaited_once_with(NAME, 443, 'fixture-gateway')
            calls = [call.args[-1] for call in lease.await_args_list]
            self.assertEqual([call[0] for call in calls], ['register', 'remove'])
            self.assertEqual(calls[0][1:], calls[1][1:])

    def test_malformed_preference_is_treated_as_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            routing.atomic_json(root / routing.PAIRING_FILE, {'address': '127.0.0.1', 'pairing_code': CODE})
            self.assertEqual(routing.routing_status(root), 'Off')
