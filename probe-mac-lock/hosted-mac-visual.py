"""Drive the stock account selector on a new disposable GitHub macOS console."""

import getpass
import os
from pathlib import Path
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


def run_step(keyboard, step, *labels, env, timeout=24):
    try:
        result = subprocess.run([str(keyboard), step, *labels], env=env, timeout=timeout,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print(f'{step} {", ".join(labels)} status {result.returncode}', flush=True)
        return result.returncode == 0
    except subprocess.TimeoutExpired:
        print(f'{step} timed out after {timeout}s', flush=True)
        return False


def encrypted_snapshot(stage, scratch, artifact):
    path = scratch/f'{stage}.png'
    cert = PROBE/'visual-artifact-cert.pem'
    try:
        for attempt, display_args in enumerate((['-m'], ['-D', '1'])):
            try:
                preflight.checked(['/usr/sbin/screencapture', '-x', *display_args, str(path)],
                                  timeout=8, stage=f'Screen snapshot {stage}')
                break
            except RuntimeError:
                if attempt:
                    raise
                time.sleep(1)
        preflight.checked(['/usr/bin/openssl', 'smime', '-encrypt', '-binary', '-aes256',
                          '-outform', 'DER', '-in', str(path),
                          '-out', str(artifact/f'{stage}.png.p7m'), str(cert)],
                          timeout=8, stage=f'Encrypt snapshot {stage}')
        print(f'Encrypted pre-credential screenshot {stage}', flush=True)
    except RuntimeError as error:
        print(str(error), flush=True)
    finally:
        path.unlink(missing_ok=True)


def select_account(keyboard, env):
    artifact = Path(os.environ['RUNNER_TEMP'])/'rd-visual-artifact'
    artifact.mkdir()
    with tempfile.TemporaryDirectory(prefix='rd-visual-', dir=os.environ['RUNNER_TEMP']) as directory:
        scratch = Path(directory)

        def capture(stage):
            time.sleep(1.1)
            encrypted_snapshot(stage, scratch, artifact)

        def action(step, *labels, timeout=24):
            return run_step(keyboard, step, *labels, env=env, timeout=timeout)

        def click(*labels):
            return action('visual-click', *labels)

        def choose_test_account():
            if click('Remote Desktop Cursor QA', TEST_ACCOUNT):
                return True
            entries = preflight.checked(['/usr/bin/dscl', '.', '-list', '/Users', 'RealName'],
                                        timeout=8, stage='Verify unique truncated test account label')
            matches = [entry.split(maxsplit=1) for entry in entries.splitlines()
                       if len(entry.split(maxsplit=1)) == 2
                       and entry.split(maxsplit=1)[1].startswith('Remote Desktop C')]
            if matches != [[TEST_ACCOUNT, 'Remote Desktop Cursor QA']]:
                return False
            return action('select-truncated-test-account')

        def wait_for_test_password_prompt(stage):
            previous_owner = env['RD_QA_INITIAL_CONSOLE']
            for attempt in range(1, 4):
                time.sleep(3)
                console = preflight.console_owner()
                print(f'{stage} sample {attempt} initialOwner={console == previous_owner} '
                      f'testOwner={console == TEST_ACCOUNT} loginwindowOwner={console == "root"}', flush=True)
                capture(f'{stage}-{attempt}')
                if action('confirm-test-account-prompt', timeout=21):
                    return True
            return False

        def verify_or_open_login_window():
            if wait_for_test_password_prompt('12-after-named-tile'):
                return True
            if not action('menu-bar-switch'):
                raise RuntimeError('The secure test-account prompt did not appear after the named tile')
            capture('13-stock-account-menu')
            if not click('Login Window…', 'Login Window...', 'Login Window'):
                raise RuntimeError('The secure test-account prompt and stock Login Window control were unavailable')
            time.sleep(5)
            capture('14-stock-login-window')
            if action('confirm-test-account-prompt', timeout=21):
                return True
            if not click('Remote Desktop Cursor QA', TEST_ACCOUNT):
                raise RuntimeError('The stock Login Window did not expose the exact disposable account')
            if not wait_for_test_password_prompt('15-after-login-window-selection'):
                raise RuntimeError('The exact disposable account never showed a recognized secure password field')
            return True

        def open_control_center_gallery():
            capture('01-before-stock-control-center')
            if not action('click-control-center-icon'):
                action('open-control-center')
            capture('02-stock-control-center')
            edit = ('Edit Controls', 'Edit Controls...', 'Edit Controls…')
            if not action('click-stock-edit-controls') and not click(*edit) and not action('choose-gallery-label', *edit):
                raise RuntimeError('The stock Control Center menu did not expose Edit Controls')

        if os.environ.get('RD_QA_USE_CONTROL_CENTER_MENU') == '1':
            open_control_center_gallery()
            select_from_gallery(action, click, capture, choose_test_account)
            return verify_or_open_login_window()

        preflight.checked(['/usr/bin/open', '-a', 'System Settings'],
                          timeout=12, stage='Launch stock System Settings')
        print('Opened System Settings through the standard application launcher.', flush=True)
        time.sleep(3)
        capture('00-system-settings-initial')
        if not action('select-visible-menu-bar'):
            settings_url = 'x-apple.systempreferences:com.apple.ControlCenter-Settings.extension'
            try:
                preflight.checked(['/usr/bin/open', settings_url], timeout=12, stage='Open Menu Bar pane URL')
                print('Opened the stock Control Center Settings extension URL.', flush=True)
            except RuntimeError as error:
                print(str(error), flush=True)
            time.sleep(3)
            capture('00b-system-settings-pane-url')
            if not action('select-visible-menu-bar') and not action('open-menu-bar', timeout=55):
                capture('00c-system-settings-after-ax-fallback')
                raise RuntimeError('The stock Menu Bar sidebar control did not open')
        deadline = time.monotonic() + 55
        while not action('menu-bar-content-ready', timeout=8):
            if time.monotonic() >= deadline:
                capture('00d-menu-bar-content-still-loading')
                raise RuntimeError('The selected Menu Bar pane did not render its stock controls')
            time.sleep(2)
        capture('01-menu-bar')
        if action('scroll-menu-bar', 'bottom'):
            capture('02-direct-menu-bar-rows')
            if action('toggle-user-switch-checkbox'):
                capture('03-direct-fast-user-switching-enabled')
                if action('open-user-switch-display-popup'):
                    capture('04-direct-fast-user-switching-display-popup')
                    click('Full Name')
                action('menu-bar-switch')
                capture('05-direct-account-picker')
                if choose_test_account():
                    capture('05b-direct-test-account-password-prompt')
                    return verify_or_open_login_window()
        action('scroll-menu-bar', 'top')
        if not click('Add Controls…', 'Add Controls...', 'Add Controls'):
            raise RuntimeError('The normal Add Controls button was unavailable')
        select_from_gallery(action, click, capture, choose_test_account)
        return verify_or_open_login_window()


def select_from_gallery(action, click, capture, choose_test_account):
    capture('06-control-gallery')
    switching = ('Fast User Switching', 'User Switching')
    if (not action('search-gallery-fast-switch') and not action('choose-gallery-label', *switching)
            and not click(*switching)):
        raise RuntimeError('The Control Gallery did not expose its Fast User Switching control')
    time.sleep(4)
    capture('07-gallery-fast-user-switching')
    add_control = ('Add to Menu Bar', 'Add to Control Center', 'Add to Control Centre')
    if (not action('drag-gallery-user-switch') and not click(*add_control)
            and not action('choose-gallery-label', *add_control)):
        raise RuntimeError('The Fast User Switching choice had no available Add action')
    capture('08-control-added')
    click('Done')
    capture('08b-menu-bar-after-drag')
    if not action('menu-bar-switch'):
        if not action('click-control-center-icon'):
            action('open-control-center')
        capture('09-control-center')
        if not click(*switching):
            action('choose-gallery-label', *switching)
    capture('10-account-picker')
    if not choose_test_account():
        raise RuntimeError('The normal account picker did not list the named test account')
    capture('11-test-account-password-prompt')


def main():
    os.umask(0o077)
    if (os.environ.get('RD_QA_DISPOSABLE') != 'github-hosted' or os.environ.get('RUNNER_OS') != 'macOS'
            or os.environ.get('GITHUB_ACTIONS') != 'true'):
        raise RuntimeError('This visual probe requires a fresh GitHub-hosted macOS runner')
    console = preflight.console_owner()
    if console != getpass.getuser():
        raise RuntimeError('There is no active disposable runner console')
    system = preflight.checked(['/usr/bin/sw_vers', '-productVersion'], timeout=5).strip()
    print(f'Hosted macOS {system}', flush=True)
    preflight.fresh_account_driver(console, select_account=select_account)


if __name__ == '__main__':
    try:
        main()
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print(str(error) if type(error) is RuntimeError else type(error).__name__, flush=True)
        raise SystemExit(1) from None
