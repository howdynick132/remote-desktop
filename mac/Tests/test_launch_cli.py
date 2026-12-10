import asyncio
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import launch
from mac_remote import background, direct

SERVEO_URL = 'https://test.serveousercontent.com'


class LaunchPythonTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(launch, 'ROOT', self.root))
        self.enterContext(patch.object(sys, 'argv', ['launch.py', '--status']))
        self.enterContext(patch.dict(launch.os.environ, {}, clear=True))
        self.exec_private = self.enterContext(patch.object(launch.os, 'execv'))
        self.exec_fallback = self.enterContext(patch.object(launch.os, 'execve'))

    def test_prefers_executable_private_python(self):
        venv = self.root / '.venv'
        python = venv / 'bin/python'
        python.parent.mkdir(parents=True)
        python.touch(mode=0o755)
        launch.reexec_python()
        self.exec_private.assert_called_once_with(str(python), [str(python), str(self.root / 'launch.py'), '--status'])
        self.exec_fallback.assert_not_called()
        with patch.object(sys, 'prefix', str(venv)):
            launch.reexec_python()
        self.exec_private.assert_called_once()

    def test_missing_venv_uses_path_python3_once(self):
        python = str(self.root / 'path/python3')
        with patch.object(launch.shutil, 'which', return_value=python) as which:
            launch.reexec_python()
            which.assert_called_once_with('python3')
            executable, argv, environment = self.exec_fallback.call_args.args
            self.assertEqual(executable, python)
            self.assertEqual(argv, [python, str(self.root / 'launch.py'), '--status'])
            with patch.dict(launch.os.environ, environment):
                launch.reexec_python()
            self.exec_fallback.assert_called_once()
        self.exec_private.assert_not_called()


class LaunchMenuTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(launch, 'ROOT', Path(directory)))
        self.enterContext(patch.object(launch.os, 'umask'))
        self.enterContext(patch.object(launch.logging, 'basicConfig'))

    def test_default_only_opens_menu(self):
        with patch('sys.argv', ['launch.py']), patch.object(launch, 'run_menu') as menu, \
                patch.object(launch, 'spawn_detached') as spawn:
            self.assertEqual(launch.main(), 0)
            self.assertEqual(menu.call_args.args[0], 'Mac Remote Desktop')
            spawn.assert_not_called()

    def test_version_reads_installed_project_metadata(self):
        (launch.ROOT / 'project.json').write_text(
            '{"name": "Mac Remote Desktop", "version": "1.2.3"}')
        with patch('sys.argv', ['launch.py', '--version']), \
                patch.object(launch, 'control') as control, redirect_stdout(StringIO()) as output:
            self.assertEqual(launch.main(), 0)
        self.assertEqual(output.getvalue().strip(), 'Mac Remote Desktop 1.2.3')
        control.assert_not_called()

    def test_explicit_start(self):
        with patch('sys.argv', ['launch.py', '--start']), patch.object(launch, 'start_background') as start:
            self.assertEqual(launch.main(), 0)
            start.assert_called_once_with('direct')

    def test_running_direct_session_displays_the_current_url(self):
        saved = 'https://desktop.personal.serverregister.link'
        advertised = saved + ':8443'
        state = {'phase': 'running', 'tunnel': 'direct', 'url': saved}
        for args in ('--start', '--status'):
            with self.subTest(args=args), patch('sys.argv', ['launch.py', args]), \
                    patch.object(launch, 'control', return_value=state), \
                    patch.object(launch, 'current_url', new_callable=AsyncMock, return_value=advertised) as lookup, \
                    patch.object(launch, 'native_status', new_callable=AsyncMock, return_value={'ready': True}), \
                    patch.object(launch, 'spawn_detached') as spawn, redirect_stdout(StringIO()) as output:
                self.assertEqual(launch.main(), 0)
                lookup.assert_awaited_once_with(saved)
                self.assertIn(f'Url: {advertised}\n', output.getvalue())
                spawn.assert_not_called()
        self.assertEqual(state['url'], saved)

    def test_explicit_serveo_start(self):
        with patch('sys.argv', ['launch.py', '--start', '--serveo']), \
                patch.object(launch, 'start_background') as start:
            self.assertEqual(launch.main(), 0)
            start.assert_called_once_with('serveo')

    def test_explicit_cloudflare_start(self):
        with patch('sys.argv', ['launch.py', '--start', '--cloudflare']), \
                patch.object(launch, 'start_background') as start:
            self.assertEqual(launch.main(), 0)
            start.assert_called_once_with('cloudflare')

    def test_explicit_direct_start(self):
        with patch('sys.argv', ['launch.py', '--start', '--direct']), \
                patch.object(launch, 'start_background') as start:
            self.assertEqual(launch.main(), 0)
            start.assert_called_once_with('direct')

    def test_direct_alias_does_not_override_serveo(self):
        with patch('sys.argv', ['launch.py', '--start', '--serveo', '--direct']), \
                patch.object(launch, 'start_background') as start:
            self.assertEqual(launch.main(), 0)
            start.assert_called_once_with('serveo')

    def test_restart_waits_for_stop(self):
        calls = []
        with patch('sys.argv', ['launch.py', '--restart']), \
                patch.object(launch, 'stop_background', side_effect=lambda: calls.append('stop')), \
                patch.object(launch, 'start_background', side_effect=lambda mode: calls.append(mode)):
            self.assertEqual(launch.main(), 0)
            self.assertEqual(calls, ['stop', 'direct'])

    def test_failed_cleanup_prevents_restart(self):
        with patch('sys.argv', ['launch.py', '--restart']), \
                patch.object(launch, 'stop_background', side_effect=RuntimeError('cleanup pending')), \
                patch.object(launch, 'start_background') as start:
            with self.assertRaisesRegex(RuntimeError, 'cleanup pending'):
                launch.main()
            start.assert_not_called()

    def test_diagnostics_only_returns_shareable_fields(self):
        root = launch.ROOT
        (root / 'logs').mkdir()
        (root / 'logs/connection-diagnostics.log').write_text(
            '2026-12-10 01:02:03 {"event":"client.decoder-error","message":"private.example"}\n')
        with patch.object(launch, 'control', return_value={
            'phase': 'running', 'tunnel': 'direct', 'url': 'https://private.example',
        }), patch.object(launch, 'native_status', new_callable=AsyncMock, return_value={
            'ready': False, 'screenRecording': True, 'message': 'private.example',
        }), patch('sys.argv', ['launch.py', '--diagnose']), redirect_stdout(StringIO()) as output:
            self.assertEqual(launch.main(), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result['recentVideoEvents'], ['client.decoder-error'])
        self.assertEqual(result['native'], {'ready': False, 'screenRecording': True})
        self.assertNotIn('private.example', output.getvalue())

    def test_set_password_preserves_other_settings_and_uses_owner_permissions(self):
        config = launch.ROOT / 'config/private.txt'
        config.parent.mkdir()
        config.write_text('# keep\nother=value\ngateway_password=old-password\n')
        config.chmod(0o644)
        launch.set_password(lambda: ('new=password', 'new=password'))
        self.assertEqual(config.read_text(), '# keep\nother=value\ngateway_password=new=password\n')
        self.assertEqual(stat.S_IMODE(config.stat().st_mode), 0o600)
        self.assertEqual(launch.password(), 'new=password')
        with self.assertRaisesRegex(RuntimeError, 'did not match'):
            launch.set_password(lambda: ('one-password', 'other-password'))
        self.assertEqual(launch.password(), 'new=password')

    def test_set_password_refuses_while_bridge_lock_is_held(self):
        lock = background.InstanceLock(launch.ROOT)
        self.assertTrue(lock.acquire())
        self.addCleanup(lock.close)
        with self.assertRaisesRegex(RuntimeError, 'Stop the bridge first'):
            launch.set_password(lambda: self.fail('Password input should not be requested'))

    def test_port_preference_is_opt_in_and_saved_privately(self):
        self.assertIsNone(launch.preferred_port())
        path = launch.ROOT / launch.SETTINGS_FILE
        self.assertFalse(path.exists())
        for port in (80, 443):
            launch.save_port(port)
            self.assertEqual(launch.preferred_port(), port)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        with self.assertRaises(ValueError):
            launch.save_port(8443)
        self.assertEqual(launch.preferred_port(), 443)
        path.write_text('{"port": 80.0}')
        self.assertIsNone(launch.preferred_port())

    def test_managed_url_is_preserved_in_status(self):
        status = {'tunnel': 'direct', 'url': 'https://mac.example:80', 'preferred_port': 80}
        with patch.object(launch, 'current_url') as lookup:
            self.assertEqual(launch.refresh_direct_url(status), status)
            lookup.assert_not_called()

    def test_old_session_is_left_running_without_sending_an_update(self):
        with patch.object(launch, 'control', return_value={'phase': 'running'}) as request:
            with self.assertRaisesRegex(RuntimeError, 'predates live updates'):
                launch.update_background()
            request.assert_called_once_with(launch.ROOT)


class StartupFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        root = Path(directory)
        (root / 'web').symlink_to(launch.ROOT / 'web')
        self.runtime = background.BridgeRuntime(root)
        self.enterContext(patch.object(launch, 'ROOT', root))
        self.enterContext(patch.object(launch, 'GATEWAY_PORT', 0))
        self.enterContext(patch.object(launch, 'password', return_value='abcdefgh'))
        self.enterContext(patch.object(launch, 'ensure_host', return_value={'ready': True}))
        self.enterContext(patch.object(direct, 'ensure_host', return_value={'ready': True}))
        self.executable = self.enterContext(patch.object(direct.shutil, 'which', return_value='tunnelrunner'))
        self.cli = self.enterContext(patch.object(direct.asyncio, 'create_subprocess_exec'))
        self.serveo = self.enterContext(patch.object(launch, 'run_tunnel', side_effect=self.simulate_serveo))

    async def simulate_serveo(self, tunnel, port, ready):
        self.assertEqual(tunnel, 'serveo')
        ready(SERVEO_URL)

    async def assert_fallback(self, reason):
        output = StringIO()
        with self.assertLogs(level='WARNING'), redirect_stdout(output):
            await asyncio.wait_for(launch.operation(self.runtime, 'direct', verbose=True), 5)
        notice, = output.getvalue().splitlines()
        self.assertIn(reason, notice)
        self.assertIn('Falling back to Serveo.', notice)
        self.assertEqual(self.runtime.state['fallback_notice'], notice)
        self.assertEqual(self.runtime.state['tunnel'], 'serveo')
        self.assertEqual(self.runtime.state['url'], SERVEO_URL)

    async def test_missing_tunnelrunner_falls_back(self):
        self.executable.return_value = None
        await self.assert_fallback('TunnelRunner is not installed')
        self.cli.assert_not_awaited()

    async def test_failed_up_reports_reason_and_falls_back(self):
        for reason in (
            'Public up requires a DNS token in mode-600 config.json',
            'Public DNS does not resolve directly to the home IPv4',
            'Failed\nto start the proxy',
        ):
            with self.subTest(reason=reason):
                communicate = AsyncMock(return_value=(json.dumps({'error': reason}).encode(), None))
                self.cli.return_value = SimpleNamespace(returncode=1, communicate=communicate)
                await self.assert_fallback(' '.join(reason.split()))
                self.assertEqual(self.cli.await_args.args[1], 'up')

    async def test_forced_serveo_skips_tunnelrunner(self):
        await asyncio.wait_for(launch.operation(self.runtime, 'serveo'), 5)
        self.executable.assert_not_called()
        self.assertEqual(self.runtime.state['url'], SERVEO_URL)


class WaitReadyTests(unittest.TestCase):
    def test_reports_fallback_once_before_returning_url(self):
        notice = 'Direct mode unavailable (TunnelRunner is not installed.) Falling back to Serveo.'
        starting = {'instance': 'test', 'phase': 'starting', 'fallback_notice': notice}
        running = {**starting, 'phase': 'running', 'url': SERVEO_URL}
        output = StringIO()
        with patch.object(background, 'control', side_effect=[starting, starting, running]), \
                patch.object(background.time, 'sleep'), redirect_stdout(output):
            status = background.wait_ready(Path('/unused'), None, timeout=1)
        self.assertEqual(status['url'], SERVEO_URL)
        self.assertEqual(output.getvalue().splitlines(), [notice])


if __name__ == '__main__':
    unittest.main()
