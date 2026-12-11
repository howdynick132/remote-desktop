"""Inspect the disposable guest's stock Screen Sharing path behind a proven ingress filter."""

import getpass
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import json
import os
from pathlib import Path
import plistlib
import re
import socket
import subprocess
import tempfile
import time


PROBE = Path(__file__).resolve().parent
ANCHOR = 'com.apple/00.rd-qa-local-view'
TEST_V4 = '198.18.59.1'
TEST_V6 = 'fd42:5900::75'
FILTER = '''
block drop in quick on ! lo0 proto tcp from any to any port 5900 label "rd-qa-external"
block drop in quick inet proto tcp from ! 127.0.0.0/8 to any port 5900 label "rd-qa-v4"
block drop in quick inet6 proto tcp from ! ::1 to any port 5900 label "rd-qa-v6"
'''


def inspect(arguments, timeout=5):
    return subprocess.run(arguments, timeout=timeout, capture_output=True, text=True)


def admin(program, *arguments, data=None, include_stderr=False):
    try:
        result = subprocess.run(['/usr/bin/sudo', '-n', program, *arguments], input=data,
                                capture_output=True, text=True, timeout=6)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f'Administrative operation {Path(program).name} {arguments[0]} timed out') from None
    if result.returncode != 0:
        raise RuntimeError(f'Administrative operation {Path(program).name} {arguments[0]} failed')
    return result.stdout + result.stderr if include_stderr else result.stdout


def check_inert_listener(family, loopback, non_loopback):
    with (socket.socket(family, socket.SOCK_STREAM) as server,
          socket.socket(family, socket.SOCK_STREAM) as alias_server):
        server.bind((loopback, 5900))
        alias_server.bind((non_loopback, 5900))
        for listener in (server, alias_server):
            listener.settimeout(2)
            listener.listen(2)
        with socket.socket(family, socket.SOCK_STREAM) as local:
            local.settimeout(2)
            local.connect((loopback, 5900))
            accepted, _ = server.accept()
            accepted.close()
        with socket.socket(family, socket.SOCK_STREAM) as denied:
            denied.settimeout(1)
            denied.bind((non_loopback, 0))
            try:
                denied.connect((non_loopback, 5900))
            except TimeoutError:
                return
        raise RuntimeError('Non-loopback connection to the inert probe was not filtered')


def listeners_exist():
    result = inspect(['/usr/bin/sudo', '-n', '/usr/sbin/lsof', '-nP', '-iTCP:5900', '-sTCP:LISTEN'])
    if result.returncode not in (0, 1) or result.stderr.strip():
        raise RuntimeError('TCP listener state could not be proven')
    return result.returncode == 0


def release_stock_service():
    admin('/bin/launchctl', 'disable', 'system/com.apple.screensharing')
    status = inspect(['/usr/bin/sudo', '-n', '/bin/launchctl', 'bootout',
                      'system/com.apple.screensharing'])
    if status.returncode != 0 and listeners_exist():
        raise RuntimeError('The disposable stock service did not stop')
    if listeners_exist():
        raise RuntimeError('The disposable endpoint remained active')
    print('Verified the disposable stock endpoint is stopped.', flush=True)


def verify_firewall_guard(guarded_action):
    top = admin('/sbin/pfctl', '-sr')
    rules = [line.strip() for line in top.splitlines()
             if line.strip() and not line.strip().startswith('scrub-anchor ')]
    print('Effective top-level filter rule types:', ', '.join(line.split()[0] for line in rules), flush=True)
    if rules != ['anchor "com.apple/*" all']:
        raise RuntimeError('The stock packet-filter hook is not the sole top-level filter rule')
    if listeners_exist():
        raise RuntimeError('TCP 5900 was already occupied')
    addresses = admin('/sbin/ifconfig', 'lo0')
    if TEST_V4 in addresses or TEST_V6 in addresses:
        raise RuntimeError('Temporary filter-test addresses already exist')

    token = None
    added_v4 = False
    added_v6 = False
    installed = False
    action_started = False
    try:
        admin('/sbin/pfctl', '-n', '-a', ANCHOR, '-f', '-', data=FILTER)
        state = admin('/sbin/pfctl', '-E', include_stderr=True)
        match = re.search(r'^Token\s*:\s*(\d+)\s*$', state, re.MULTILINE)
        if not match:
            raise RuntimeError('The packet-filter reference was not returned')
        token = match[1]
        admin('/sbin/pfctl', '-a', ANCHOR, '-f', '-', data=FILTER)
        installed = True
        if 'Status: Enabled' not in admin('/sbin/pfctl', '-si'):
            raise RuntimeError('The packet filter never became active')
        admin('/sbin/ifconfig', 'lo0', 'inet', TEST_V4, 'netmask', '255.255.255.255', 'alias')
        added_v4 = True
        admin('/sbin/ifconfig', 'lo0', 'inet6', TEST_V6, 'prefixlen', '128', 'alias')
        added_v6 = True
        time.sleep(2)
        check_inert_listener(socket.AF_INET, '127.0.0.1', TEST_V4)
        check_inert_listener(socket.AF_INET6, '::1', TEST_V6)
        label_info = admin('/sbin/pfctl', '-a', ANCHOR, '-s', 'labels')
        counts = {line.split()[0]: int(line.split()[2]) for line in label_info.splitlines()
                  if line.startswith(('rd-qa-v4 ', 'rd-qa-v6 '))}
        if any(counts.get(label, 0) <= 0 for label in ('rd-qa-v4', 'rd-qa-v6')):
            raise RuntimeError('The dual-stack guard rules did not record packet denials')
        print('Inert listener passed localhost reachability and active non-loopback IPv4/IPv6 denial.', flush=True)
        action_started = True
        guarded_action()
    finally:
        if action_started:
            # Leave the guard in place until disposable VM teardown if the endpoint cannot be closed.
            release_stock_service()
        cleanup = []
        if added_v6:
            cleanup.append(('/sbin/ifconfig', 'lo0', 'inet6', TEST_V6, '-alias'))
        if added_v4:
            cleanup.append(('/sbin/ifconfig', 'lo0', 'inet', TEST_V4, '-alias'))
        if installed:
            cleanup.append(('/sbin/pfctl', '-a', ANCHOR, '-F', 'rules'))
        if token:
            cleanup.append(('/sbin/pfctl', '-X', token))
        for command in cleanup:
            try:
                admin(*command)
            except RuntimeError:
                print('Disposable firewall cleanup reported a failure.', flush=True)


def check_stock_protocol():
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(('127.0.0.1', 5900), timeout=2) as connection:
                with connection.makefile('rb') as stream:
                    banner = stream.read(12)
                    if re.fullmatch(rb'RFB \d{3}\.\d{3}\n', banner) is None:
                        raise RuntimeError('The stock service did not offer an RFB banner')
                    connection.sendall(b'RFB 003.008\n')
                    type_count = stream.read(1)
                    if not type_count or not 1 <= type_count[0] <= 32:
                        raise RuntimeError('The stock endpoint did not offer RFB authentication')
                    types = list(stream.read(type_count[0]))
                    if len(types) != type_count[0] or 1 in types:
                        raise RuntimeError('The stock endpoint offered an invalid or unauthenticated session')
                    print(json.dumps({'stockRfbHandshakeOnLoopback': True,
                                      'authTypeCodes': types}), flush=True)
                    return
        except (ConnectionError, TimeoutError):
            time.sleep(1)
    raise RuntimeError('The stock endpoint did not become reachable over loopback')


def with_verified_frame(keyboard, action, scratch):
    frame = scratch/'current-stock-sharing-frame.png'
    try:
        capture = inspect(['/usr/sbin/screencapture', '-x', '-m', str(frame)], timeout=8)
        if capture.returncode != 0 or not frame.is_file():
            print('A fresh stock Sharing frame was unavailable.', flush=True)
            return False
        result = subprocess.run([str(keyboard), action], timeout=12, capture_output=True, text=True,
                                env=dict(os.environ, RD_QA_STOCK_SHARING_FRAME=str(frame)))
        print(f'{action} status {result.returncode} {result.stdout.strip()}', flush=True)
        return result.returncode == 0
    except subprocess.TimeoutExpired:
        print(f'{action} could not finish within its probe timeout.', flush=True)
        return False
    finally:
        frame.unlink(missing_ok=True)


def exact_stock_control(keyboard, action):
    try:
        result = inspect([str(keyboard), action], timeout=19)
    except subprocess.TimeoutExpired:
        print(f'{action} timed out before verifying an Accessibility control.', flush=True)
        return False
    print(f'{action} status {result.returncode} {result.stdout.strip()}', flush=True)
    return result.returncode == 0


def main():
    os.umask(0o077)
    if (os.environ.get('RD_QA_DISPOSABLE') != 'github-hosted' or os.environ.get('RUNNER_OS') != 'macOS'
            or os.environ.get('GITHUB_ACTIONS') != 'true'
            or Path('/dev/console').owner() != getpass.getuser()):
        raise RuntimeError('A fresh, active GitHub-hosted macOS console is required')

    descriptor = Path('/System/Library/LaunchDaemons/com.apple.screensharing.plist')
    service = plistlib.loads(descriptor.read_bytes())
    listener = service.get('Sockets', {}).get('Listener', {})
    disabled = inspect(['/bin/launchctl', 'print-disabled', 'system']).stdout
    listener_listing = inspect(['/usr/sbin/lsof', '-nP', '-iTCP:5900', '-sTCP:LISTEN'])
    rules = inspect(['/usr/bin/sudo', '-n', '/sbin/pfctl', '-sr'])
    information = inspect(['/usr/bin/sudo', '-n', '/sbin/pfctl', '-si'])
    print(json.dumps({
        'osVersion': inspect(['/usr/bin/sw_vers', '-productVersion']).stdout.strip(),
        'stockServiceDisabledByDefault': service.get('Disabled') is True,
        'stockServiceSocketHasExplicitAddress': 'SockNodeName' in listener,
        'stockServiceAdvertisesBonjour': bool(listener.get('Bonjour')),
        'stockServiceDisabledInLaunchd': '"com.apple.screensharing" => disabled' in disabled,
        'visiblePort5900Listener': listener_listing.returncode == 0,
        'filterStatusAvailable': information.returncode == 0,
        'filterEnabled': 'Status: Enabled' in information.stdout,
        'stockFilterAnchorAvailable': rules.returncode == 0 and 'anchor "com.apple/*"' in rules.stdout,
    }), flush=True)

    loader = SourceFileLoader('rd_visual', str(PROBE/'hosted-mac-visual.py'))
    spec = spec_from_loader(loader.name, loader)
    visual = module_from_spec(spec)
    loader.exec_module(visual)
    artifact = Path(os.environ['RUNNER_TEMP'])/'rd-sharing-artifact'
    artifact.mkdir()
    if not inspect(['/usr/bin/sw_vers', '-productVersion']).stdout.startswith('15.'):
        raise RuntimeError('This observed stock Settings layout requires disposable macOS 15')
    with tempfile.TemporaryDirectory(prefix='rd-sharing-', dir=os.environ['RUNNER_TEMP']) as directory:
        scratch = Path(directory)
        keyboard = visual.preflight.hosted_keyboard(scratch)
        inspect(['/usr/bin/open', '-a', 'System Settings'])
        time.sleep(5)
        settings = inspect(['/usr/bin/open', 'x-apple.systempreferences:com.apple.Sharing-Settings.extension'])
        print('Opened the stock Sharing Settings extension' if settings.returncode == 0
              else 'Stock Sharing Settings launch failed', flush=True)
        for delay in (5, 10, 15, 15):
            time.sleep(delay)
            if exact_stock_control(keyboard, 'stock-sharing-ax-visible'):
                break
        else:
            window_state = inspect([str(keyboard), 'recover-verified-settings-window'], timeout=12)
            print(window_state.stdout.strip(), flush=True)
            if window_state.returncode == 0:
                time.sleep(3)
            if window_state.returncode != 0 or not exact_stock_control(keyboard, 'stock-sharing-ax-visible'):
                visual.encrypted_snapshot('sharing-window-unavailable', scratch, artifact)
                raise RuntimeError('The stock Sharing Settings row could not be verified')

        def verify_service():
            if not exact_stock_control(keyboard, 'stock-sharing-ax-toggle'):
                raise RuntimeError('The observed Screen Sharing switch was unavailable')
            try:
                check_stock_protocol()
            except RuntimeError:
                visual.encrypted_snapshot('stock-sharing-activation-blocker', scratch, artifact)
                raise
            if with_verified_frame(keyboard, 'stock-sharing-information', scratch):
                time.sleep(2)
                visual.encrypted_snapshot('stock-sharing-options', scratch, artifact)
            else:
                visual.encrypted_snapshot('stock-sharing-active', scratch, artifact)

        verify_firewall_guard(verify_service)


if __name__ == '__main__':
    main()
