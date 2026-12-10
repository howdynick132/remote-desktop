import asyncio
from contextlib import redirect_stderr, redirect_stdout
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

    def test_dependency_update_stops_and_resumes_same_mode(self):
        current = {'phase': 'running', 'tunnel': 'serveo'}
        with patch.object(launch, 'control', return_value=current), \
                patch.object(launch.updater, 'update', side_effect=[
                    launch.updater.RestartRequired('test'), 'Installed Mac 0.1.5.']) as update, \
                patch.object(launch, 'stop_background') as stop, \
                patch.object(launch, 'start_background') as start:
            self.assertIn('Installed Mac 0.1.5.', launch.repository_update())
            self.assertTrue(update.call_args_list[0].kwargs['running'])
            self.assertFalse(update.call_args_list[1].kwargs['running'])
            stop.assert_called_once()
            start.assert_called_once_with('serveo', output=None)
            self.assertFalse((launch.ROOT / launch.RESTART_MARKER).exists())

    def test_explicit_start(self):
        with patch('sys.argv', ['launch.py', '--start']), patch.object(launch, 'start_background') as start:
            self.assertEqual(launch.main(), 0)
            start.assert_called_once_with('direct')

    def test_running_direct_session_displays_the_current_url(self):
        saved = 'https://desktop.personal.serverregister.link'
        state = {'phase': 'running', 'tunnel': 'direct', 'url': saved}
        for args in ('--start', '--status'):
            with self.subTest(args=args), patch('sys.argv', ['launch.py', args]), \
                    patch.object(launch, 'control', return_value=state), \
                    patch.object(launch, 'native_status', new_callable=AsyncMock, return_value={'ready': True}), \
                    patch.object(launch, 'spawn_detached') as spawn, redirect_stdout(StringIO()) as output:
                self.assertEqual(launch.main(), 0)
                self.assertIn(f'Url: {saved}\n', output.getvalue())
                spawn.assert_not_called()
        self.assertEqual(state['url'], saved)

    def test_explicit_serveo_start(self):
        with patch('sys.argv', ['launch.py', '--start', '--serveo']), \
                patch.object(launch, 'start_background') as start:
            self.assertEqual(launch.main(), 0)
            start.assert_called_once_with('serveo')

    def test_cloudflare_is_rejected(self):
        with patch('sys.argv', ['launch.py', '--start', '--cloudflare']), redirect_stderr(StringIO()), \
                patch.object(launch, 'start_background') as start, self.assertRaises(SystemExit):
            launch.main()
        start.assert_not_called()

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
        self.assertEqual(launch.preferred_port(), 443)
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
        self.assertEqual(launch.preferred_port(), 443)

    def test_old_session_is_left_running_without_sending_an_update(self):
        with patch.object(launch, 'control', return_value={'phase': 'running'}) as request:
            with self.assertRaisesRegex(RuntimeError, 'predates live updates'):
                launch.update_background()
            request.assert_called_once_with(launch.ROOT)


class WaitReadyTests(unittest.TestCase):
    def test_starting_worker_returns_only_after_a_url_is_available(self):
        starting = {'instance': 'test', 'phase': 'starting'}
        running = {**starting, 'phase': 'running', 'url': SERVEO_URL}
        with patch.object(background, 'control', side_effect=[starting, running]), \
                patch.object(background.time, 'sleep'):
            status = background.wait_ready(Path('/unused'), None, timeout=1)
        self.assertEqual(status['url'], SERVEO_URL)


if __name__ == '__main__':
    unittest.main()
