import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from script import pi_remote


class PiRemoteTests(unittest.TestCase):
    def test_mac_cli_and_menu_use_the_same_tty_command_without_waking(self):
        for args in (['mac'], []):
            with self.subTest(args=args), \
                    patch.object(pi_remote, 'choose_target', return_value='mac'), \
                    patch.object(pi_remote, 'wait_for_mac', return_value=True), \
                    patch.object(pi_remote, 'send_wol') as wake, \
                    patch.object(pi_remote.os, 'execv') as execute:
                pi_remote.main(args)
                command = pi_remote.mac_ssh_command()
                self.assertIn('-t', command)
                self.assertIn('StrictHostKeyChecking=yes', command)
                self.assertIn('UserKnownHostsFile=' + pi_remote.MAC_KNOWN_HOSTS, command)
                self.assertEqual(command[-2], f'{pi_remote.MAC_USER}@{pi_remote.MAC_HOST}')
                execute.assert_called_once_with(pi_remote.REAL_SSH, command)
                wake.assert_not_called()

    @unittest.skipUnless(Path('/bin/zsh').is_file(), 'requires zsh')
    def test_mac_command_resolves_split_checkout_and_returns_to_login_shell(self):
        with tempfile.TemporaryDirectory() as directory:
            outside = Path(directory).resolve()
            checkout = outside / "Nick's checkout"
            private = checkout / 'mac/.venv/bin/python'
            private.parent.mkdir(parents=True)
            fallback = outside / 'python3'
            for name, path in (('venv', private), ('fallback', fallback)):
                path.write_text(f'#!/bin/sh\nprintf "{name} %s\\n" "$1"\n', encoding='utf-8')
                path.chmod(0o755)
            with patch.object(pi_remote, 'MAC_DIR', str(checkout)):
                command = pi_remote.mac_ssh_command()[-1]
            self.assertTrue(command.endswith('; exec /bin/zsh -l'))
            self.assertNotIn('&& .venv/bin/python', command)
            env = {**os.environ, 'PATH': f'{outside}{os.pathsep}{os.environ["PATH"]}', 'ZDOTDIR': str(outside)}
            for expected in ('venv', 'fallback'):
                with self.subTest(interpreter=expected):
                    result = subprocess.run(['/bin/zsh', '-f', '-c', command], cwd=outside, env=env,
                                            text=True, capture_output=True, timeout=10,
                                            input='print -r -- "login shell: $PWD"\n')
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.splitlines(),
                                     [f'{expected} mac/launch.py', f'login shell: {checkout}'])
                private.unlink(missing_ok=True)
