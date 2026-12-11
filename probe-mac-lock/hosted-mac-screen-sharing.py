"""Inspect the disposable guest's stock Screen Sharing path without starting it."""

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


def verify_firewall_guard():
    top = admin('/sbin/pfctl', '-sr')
    rules = [line.strip() for line in top.splitlines()
             if line.strip() and not line.strip().startswith('scrub-anchor ')]
    print('Effective top-level filter rule types:', ', '.join(line.split()[0] for line in rules), flush=True)
    if rules != ['anchor "com.apple/*" all']:
        raise RuntimeError('The stock packet-filter hook is not the sole top-level filter rule')
    if inspect(['/usr/sbin/lsof', '-nP', '-iTCP:5900', '-sTCP:LISTEN']).returncode == 0:
        raise RuntimeError('TCP 5900 was already occupied')
    addresses = admin('/sbin/ifconfig', 'lo0')
    if TEST_V4 in addresses or TEST_V6 in addresses:
        raise RuntimeError('Temporary filter-test addresses already exist')

    token = None
    added_v4 = False
    added_v6 = False
    installed = False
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
    finally:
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
    try:
        verify_firewall_guard()
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
        print(f'Disposable firewall guard did not pass: {error}', flush=True)

    loader = SourceFileLoader('rd_visual', str(PROBE/'hosted-mac-visual.py'))
    spec = spec_from_loader(loader.name, loader)
    visual = module_from_spec(spec)
    loader.exec_module(visual)
    artifact = Path(os.environ['RUNNER_TEMP'])/'rd-sharing-artifact'
    artifact.mkdir()
    inspect(['/usr/bin/open', '-a', 'System Settings'])
    time.sleep(5)
    settings = inspect(['/usr/bin/open', 'x-apple.systempreferences:com.apple.Sharing-Settings.extension'])
    print('Opened the stock Sharing Settings extension' if settings.returncode == 0
          else 'Stock Sharing Settings launch failed', flush=True)
    with tempfile.TemporaryDirectory(prefix='rd-sharing-', dir=os.environ['RUNNER_TEMP']) as directory:
        scratch = Path(directory)
        for attempt, delay in enumerate((5, 10, 15, 20), start=1):
            time.sleep(delay)
            visual.encrypted_snapshot(f'sharing-settings-{attempt}', scratch, artifact)


if __name__ == '__main__':
    main()
