"""Access-key gate: the app refuses to start without a valid key from Nick."""
from contextlib import redirect_stdout
import importlib.util
from io import StringIO
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

import launch
from mac_remote import access

REPO = Path(__file__).resolve().parents[2]
SEED = bytes(range(32))
PUBLIC = access.public_key(SEED)
OTHER = bytes(range(1, 33))


def key(seed=SEED, **claims):
    base = {'v': 1, 'kid': 'abc123abc123', 'sub': 'Alex', 'iat': 1, 'exp': None}
    return access.issue_key(seed, {**base, **claims})


def offline(url, timeout):
    raise OSError('offline')


class Ed25519Tests(unittest.TestCase):
    def test_rfc8032_vector(self):
        seed = bytes.fromhex('9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60')
        self.assertEqual(access.public_key(seed).hex(),
            'd75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a')
        signature = access.sign(seed, b'')
        self.assertEqual(signature.hex(), 'e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065'
            '224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b')
        self.assertTrue(access.verify(access.public_key(seed), b'', signature))
        self.assertFalse(access.verify(access.public_key(seed), b'x', signature))


class GateTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'mac'
        (self.root / 'config').mkdir(parents=True)
        self.enterContext(patch.dict(os.environ, {access.KEY_ENV: ''}))

    def require(self, **kw):
        return access.require_access(self.root, issuer=PUBLIC, fetch=kw.pop('fetch', offline), **kw)

    def write(self, text):
        (self.root / access.KEY_FILE).write_text(text)

    def test_missing_key_refuses_with_clear_message(self):
        with self.assertRaisesRegex(access.AccessError, r'^Missing key\. Ask Nick for an access key\.'):
            self.require()

    def test_unconfigured_issuer_refuses(self):
        self.write(key())
        with patch.object(access, 'ISSUER_PUBLIC_KEY', None):
            with self.assertRaisesRegex(access.AccessError, 'not set up for access keys'):
                access.require_access(self.root, fetch=offline)

    def test_valid_key_from_file_or_environment(self):
        self.write(key())
        self.assertEqual(self.require()['sub'], 'Alex')
        (self.root / access.KEY_FILE).unlink()
        with patch.dict(os.environ, {access.KEY_ENV: key(kid='fromenv00000')}):
            self.assertEqual(self.require()['kid'], 'fromenv00000')

    def test_wrong_issuer_tampered_and_garbage_keys_are_invalid(self):
        good = key()
        prefix, body, signature = good.split('.')
        tampered = '.'.join((prefix, access._b64(access._unb64(body).replace(b'Alex', b'Mall')), signature))
        for bad in (key(seed=OTHER), tampered, 'RDK1.nope.nope', 'hello', good[:-4]):
            self.write(bad)
            with self.assertRaisesRegex(access.AccessError, 'not valid'):
                self.require()

    def test_expired_key(self):
        self.write(key(exp=100))
        with self.assertRaisesRegex(access.AccessError, 'expired'):
            self.require(now=101)
        self.assertEqual(self.require(now=99)['exp'], 100)

    def test_revoked_key_online_is_refused_and_cached(self):
        self.write(key())
        signed = access.sign_revocations(SEED, 2, ['abc123abc123'])
        with self.assertRaisesRegex(access.AccessError, 'revoked'):
            self.require(fetch=lambda url, timeout: signed)
        # Offline later: the cached list still applies.
        with self.assertRaisesRegex(access.AccessError, 'revoked'):
            self.require()

    def test_bundled_list_in_checkout_applies(self):
        self.write(key())
        (self.root.parent / 'access').mkdir()
        (self.root.parent / 'access/revocations.json').write_text(
            json.dumps(access.sign_revocations(SEED, 1, ['abc123abc123'])))
        with self.assertRaisesRegex(access.AccessError, 'revoked'):
            self.require()

    def test_older_or_forged_list_cannot_unrevoke(self):
        self.write(key())
        (self.root / access.REVOCATION_CACHE).write_text(
            json.dumps(access.sign_revocations(SEED, 5, ['abc123abc123'])))
        older = access.sign_revocations(SEED, 4, [])
        forged = {**access.sign_revocations(OTHER, 99, [])}
        for document in (older, forged):
            with self.assertRaisesRegex(access.AccessError, 'revoked'):
                self.require(fetch=lambda url, timeout, d=document: d)

    def test_unrelated_revocation_allows_start(self):
        self.write(key())
        signed = access.sign_revocations(SEED, 3, ['someoneelse0'])
        self.assertEqual(self.require(fetch=lambda u, t: signed)['kid'], 'abc123abc123')

    def test_save_key_validates_and_is_owner_only(self):
        with self.assertRaises(access.AccessError):
            access.save_key(self.root, 'garbage', issuer=PUBLIC)
        self.assertFalse((self.root / access.KEY_FILE).exists())
        text = key()
        claims = access.save_key(self.root, '  ' + text[:20] + '\n' + text[20:] + ' ', issuer=PUBLIC)
        self.assertEqual(claims['sub'], 'Alex')
        path = self.root / access.KEY_FILE
        self.assertEqual(path.read_text().strip(), text)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)


class LaunchGateTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / 'config').mkdir()
        self.enterContext(patch.object(launch, 'ROOT', self.root))
        self.enterContext(patch.object(launch.os, 'umask'))
        self.enterContext(patch.object(launch.logging, 'basicConfig'))
        self.enterContext(patch.object(access, 'ISSUER_PUBLIC_KEY', PUBLIC.hex()))
        self.enterContext(patch.object(access, '_fetch', offline))
        self.enterContext(patch.dict(os.environ, {access.KEY_ENV: ''}))

    def test_start_without_key_never_spawns_bridge(self):
        with patch.object(launch, 'spawn_detached') as spawn, patch.object(launch, 'control', return_value=None):
            with self.assertRaisesRegex(access.AccessError, 'Missing key'):
                launch.start_background('direct')
            spawn.assert_not_called()

    def test_worker_without_key_never_runs(self):
        with patch('sys.argv', ['launch.py', '--foreground']), patch.object(launch, 'worker') as worker:
            with self.assertRaisesRegex(access.AccessError, 'Missing key'):
                launch.main()
            worker.assert_not_called()

    def test_start_with_key_continues_to_password_check(self):
        (self.root / access.KEY_FILE).write_text(key())
        with patch.object(launch, 'spawn_detached') as spawn, patch.object(launch, 'control', return_value=None):
            with self.assertRaisesRegex(RuntimeError, 'gateway_password'):
                launch.start_background('direct')
            spawn.assert_not_called()

    def test_set_key_command(self):
        with patch('sys.argv', ['launch.py', '--set-key']), \
                patch('builtins.input', return_value=key()), redirect_stdout(StringIO()) as out:
            self.assertEqual(launch.main(), 0)
        self.assertIn('Access key saved for Alex', out.getvalue())

    def test_set_key_accepts_the_key_on_the_same_line(self):
        with patch('sys.argv', ['launch.py', '--set-key', key()]), \
                patch('builtins.input', side_effect=AssertionError('should not prompt')), \
                redirect_stdout(StringIO()) as out:
            self.assertEqual(launch.main(), 0)
        self.assertIn('Access key saved for Alex', out.getvalue())
        self.assertEqual((self.root / access.KEY_FILE).read_text().strip(), key())

    def test_set_key_strips_control_characters_and_whitespace(self):
        dirty = '\x16  \n' + key()[:20] + ' ' + key()[20:] + '\t\r\n'
        with patch('sys.argv', ['launch.py', '--set-key']), \
                patch('builtins.input', return_value=dirty), redirect_stdout(StringIO()):
            self.assertEqual(launch.main(), 0)
        self.assertEqual((self.root / access.KEY_FILE).read_text().strip(), key())
        self.assertEqual(access.normalize_key('\x16RDK1.abc.def\n'), 'RDK1.abc.def')

    def test_set_key_invalid_message_mentions_the_rdk1_line(self):
        with patch('sys.argv', ['launch.py', '--set-key', 'not-a-key']), \
                redirect_stdout(StringIO()), self.assertRaisesRegex(access.AccessError, 'RDK1'):
            launch.main()

    def test_status_and_stop_do_not_need_a_key(self):
        with patch('sys.argv', ['launch.py', '--status']), patch.object(launch, 'control', return_value=None), \
                redirect_stdout(StringIO()) as out:
            self.assertEqual(launch.main(), 0)
        self.assertIn('Not running', out.getvalue())


class SharedCopyTests(unittest.TestCase):
    def test_both_apps_ship_the_same_access_module(self):
        core = (REPO / 'tools/access_core.py').read_bytes()
        self.assertEqual((REPO / 'mac/mac_remote/access.py').read_bytes(), core)
        self.assertEqual((REPO / 'windows/pre_vnc/access.py').read_bytes(), core)


class IssuerToolTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location('rdkeys_test', REPO / 'tools/rdkeys.py')
        self.tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.tool)
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {'RDKEYS_HOME': str(self.dir / 'keys')}))
        self.enterContext(patch.object(self.tool, 'REVOCATIONS', self.dir / 'revocations.json'))
        self.enterContext(patch.object(self.tool, 'sync', lambda public_hex=None: None))

    def run_tool(self, *argv):
        with redirect_stdout(StringIO()) as out:
            self.tool.main(list(argv))
        return out.getvalue()

    def test_issue_list_revoke_round_trip(self):
        self.run_tool('init')
        home = self.dir / 'keys'
        self.assertEqual(stat.S_IMODE((home / 'issuer.seed').stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(home.stat().st_mode), 0o700)
        public = access.public_key(bytes.fromhex((home / 'issuer.seed').read_text().strip()))
        friend = self.run_tool('issue', 'Alex', '--days', '30').strip()
        claims = access.parse_key(friend, issuer=public)
        self.assertEqual(claims['sub'], 'Alex')
        self.assertIn('Alex', self.run_tool('list'))
        self.run_tool('revoke', 'Alex')
        seq, revoked = access.check_revocations(
            json.loads((self.dir / 'revocations.json').read_text()), public)
        self.assertIn(claims['kid'], revoked)
        self.assertGreaterEqual(seq, 2)
        self.assertIn('REVOKED', self.run_tool('list'))
        # The private seed never appears in the published list.
        self.assertNotIn((home / 'issuer.seed').read_text().strip(),
                         (self.dir / 'revocations.json').read_text())

    def test_init_never_replaces_an_existing_issuer(self):
        self.run_tool('init')
        before = (self.dir / 'keys/issuer.seed').read_text()
        self.assertIn('already exists', self.run_tool('init'))
        self.assertEqual((self.dir / 'keys/issuer.seed').read_text(), before)


if __name__ == '__main__':
    unittest.main()
