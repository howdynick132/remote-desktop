from pathlib import Path
import signal
import tempfile
import unittest
from unittest.mock import patch

from mac_remote import public_https


class PortableHTTPSTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    async def test_stale_pid_for_another_process_is_left_alone(self):
        receipt = self.root/'caddy.pid.json'
        receipt.write_text('1234')
        config = self.root/'caddy.json'
        with patch.object(public_https, 'process_owns_config', return_value=False), \
                patch.object(public_https.os, 'kill') as kill:
            await public_https.recover_listener(config, receipt)
        kill.assert_not_called()
        self.assertFalse(receipt.exists())

    async def test_stale_owned_listener_is_stopped(self):
        receipt = self.root/'caddy.pid.json'
        receipt.write_text('1234')
        config = self.root/'caddy.json'
        with patch.object(public_https, 'process_owns_config', side_effect=[True, False]), \
                patch.object(public_https.os, 'kill') as kill:
            await public_https.recover_listener(config, receipt)
        kill.assert_called_once_with(1234, signal.SIGTERM)
        self.assertFalse(receipt.exists())

    def test_tls_listener_only_forwards_the_registered_hostname(self):
        domain = 'rd-0011223344556677.abcdefgh.personal.serverregister.link'
        config = public_https.portable_config(domain, 62340, self.root/'cert.pem', self.root/'key.pem')
        server = config['apps']['http']['servers']['direct']
        self.assertEqual(server['listen'], [':8443'])
        self.assertTrue(server['strict_sni_host'])
        route = server['routes'][0]
        self.assertEqual(route['match'][0]['host'], [domain])
        self.assertEqual(route['handle'][0]['upstreams'], [{'dial': '127.0.0.1:62340'}])
        self.assertEqual(server['routes'][1]['handle'][0]['status_code'], 404)
