"""Inspect the standard controls on a new disposable GitHub macOS console."""

import getpass
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile
import time

from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader


PROBE = Path(__file__).resolve().parent
loader = SourceFileLoader('rd_preflight', str(PROBE/'hosted-mac-preflight.py'))
spec = spec_from_loader(loader.name, loader)
preflight = module_from_spec(spec)
loader.exec_module(preflight)
TEST_ACCOUNT = preflight.TEST_ACCOUNT


def run_step(keyboard, step, *labels, timeout=24):
    try:
        result = subprocess.run([str(keyboard), step, *labels], timeout=timeout,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print(f'{step} {", ".join(labels)} status {result.returncode}', flush=True)
        return result.returncode
    except subprocess.TimeoutExpired:
        print(f'{step} timed out after {timeout}s', flush=True)
        return 1


def encrypted_snapshot(stage, scratch, artifact):
    path = scratch/f'{stage}.png'
    cert = PROBE/'visual-artifact-cert.pem'
    try:
        preflight.checked(['/usr/sbin/screencapture', '-x', '-m', str(path)],
                          timeout=7, stage=f'Screen snapshot {stage}')
        preflight.checked(['/usr/bin/openssl', 'smime', '-encrypt', '-binary', '-aes256',
                          '-outform', 'DER', '-in', str(path),
                          '-out', str(artifact/f'{stage}.png.p7m'), str(cert)],
                          timeout=8, stage=f'Encrypt snapshot {stage}')
        print(f'Encrypted pre-credential screenshot {stage}', flush=True)
    except RuntimeError as error:
        print(str(error), flush=True)
    finally:
        path.unlink(missing_ok=True)


def main():
    os.umask(0o077)
    if (os.environ.get('RD_QA_DISPOSABLE') != 'github-hosted' or os.environ.get('RUNNER_OS') != 'macOS'
            or os.environ.get('GITHUB_ACTIONS') != 'true'):
        raise RuntimeError('This visual probe requires a fresh GitHub-hosted macOS runner')
    console = preflight.console_owner()
    if console != getpass.getuser() or not re.fullmatch(r'runner[a-z0-9_-]*', console):
        raise RuntimeError('There is no active disposable runner console')
    system = preflight.checked(['/usr/bin/sw_vers', '-productVersion'], timeout=5).strip()
    print(f'Hosted macOS {system}', flush=True)
    if subprocess.run(['/usr/bin/id', '-u', TEST_ACCOUNT], capture_output=True, timeout=6).returncode != 1:
        raise RuntimeError('The reserved disposable test account already exists')
    credential = ''.join(secrets.choice('abcdefghijklmnopqrstuvwxyz23456789') for _ in range(20))
    preflight.private_directory_command('Create independent standard test account',
        ['/usr/bin/sudo', '-n', '/usr/sbin/sysadminctl', '-addUser', TEST_ACCOUNT,
         '-fullName', 'Remote Desktop Cursor QA', '-password', credential])
    preflight.private_directory_command('Verify the fresh account credential',
        ['/usr/bin/dscl', '.', '-authonly', TEST_ACCOUNT, credential])
    del credential
    artifact = Path(os.environ['RUNNER_TEMP'])/'rd-visual-artifact'
    artifact.mkdir()
    with tempfile.TemporaryDirectory(prefix='rd-visual-', dir=os.environ['RUNNER_TEMP']) as directory:
        scratch = Path(directory)
        keyboard = preflight.hosted_keyboard(scratch)
        run_step(keyboard, 'open-menu-bar')
        time.sleep(1)
        encrypted_snapshot('01-menu-bar', scratch, artifact)
        def capture(stage):
            time.sleep(1.1)
            encrypted_snapshot(stage, scratch, artifact)

        if run_step(keyboard, 'visual-click', 'Add Controls…', 'Add Controls...', 'Add Controls'):
            return
        capture('02-control-gallery')
        if run_step(keyboard, 'visual-click', 'Fast User Switching'):
            return
        capture('03-fast-user-switching')
        if run_step(keyboard, 'visual-click', 'Add to Control Center', 'Add to Control Centre'):
            return
        capture('04-control-added')
        run_step(keyboard, 'visual-click', 'Done')
        if run_step(keyboard, 'click-control-center-icon'):
            run_step(keyboard, 'open-control-center')
        capture('05-control-center')
        if run_step(keyboard, 'visual-click', 'Fast User Switching', 'User Switching'):
            return
        capture('06-account-picker')
        if run_step(keyboard, 'visual-click', 'Remote Desktop Cursor QA', TEST_ACCOUNT):
            return
        capture('07-test-account-password-prompt')


if __name__ == '__main__':
    try:
        main()
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print(str(error) if type(error) is RuntimeError else type(error).__name__, flush=True)
        raise SystemExit(1) from None
