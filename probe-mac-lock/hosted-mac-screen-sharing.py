"""Inspect the disposable guest's stock Screen Sharing path behind a proven ingress filter."""

import asyncio
from contextlib import contextmanager
import getpass
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import json
import logging
import os
from pathlib import Path
import plistlib
import re
import secrets
import select
import socket
import subprocess
import sys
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


def check_stock_protocol(required_type=33):
    deadline = time.monotonic() + 15
    observed = set()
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
                        raise RuntimeError('The stock endpoint offered an invalid or anonymous authentication mode')
                    if tuple(types) not in observed:
                        print(json.dumps({'stockRfbHandshakeOnLoopback': True, 'authTypeCodes': types}), flush=True)
                        observed.add(tuple(types))
                    if required_type in types:
                        return
        except (ConnectionError, TimeoutError):
            pass
        time.sleep(1)
    if observed:
        raise TimeoutError(f'Authenticated RFB type {required_type} was not offered before the settings deadline')
    raise TimeoutError('The stock endpoint did not become reachable over loopback')


def with_verified_frame(keyboard, action, frame, env=os.environ):
    try:
        result = subprocess.run([str(keyboard), action], timeout=12, capture_output=True, text=True,
                                env=dict(env, RD_QA_STOCK_SHARING_FRAME=str(frame)))
        print(f'{action} status {result.returncode} {result.stdout.strip()}', flush=True)
        return result if result.returncode == 0 else None
    except subprocess.TimeoutExpired:
        print(f'{action} could not finish within its probe timeout.', flush=True)
        return False


def exact_stock_control(keyboard, action):
    try:
        result = inspect([str(keyboard), action], timeout=19)
    except subprocess.TimeoutExpired:
        print(f'{action} timed out before verifying an Accessibility control.', flush=True)
        return False
    print(f'{action} status {result.returncode} {result.stdout.strip()}', flush=True)
    return result.returncode == 0


def prepare_console_observer(scratch, protected_mode):
    dependencies = scratch/'viewer-dependencies'
    protocol_client = (
        'https://files.pythonhosted.org/packages/75/c4/'
        'abb105cb5d81a67f38ca2d1c7b3fe81119da0fb43e1145dcb7711c380443/'
        'vncdotool-1.4.2-py3-none-any.whl'
        '#sha256=6512732fc191aca5c17c731e7a9e7951a36f8d95c7c48c63904eefec1616fc41'
        if protected_mode else 'asyncvnc==1.3.0'
    )
    result = inspect([sys.executable, '-m', 'pip', '--disable-pip-version-check', 'install',
                      '--no-cache-dir', '--only-binary=:all:', '--target', str(dependencies),
                      protocol_client, 'Pillow'], timeout=85)
    if result.returncode:
        missing = re.search(r'No matching distribution found for ([a-zA-Z0-9_.-]+)', result.stderr)
        reason = f'no compatible wheel for {missing[1]}' if missing else 'installer returned failure'
        raise RuntimeError(f'The disposable stock-console observation wheels were unavailable ({reason})')
    sys.path.insert(0, str(dependencies))
    from PIL import Image
    if protected_mode:
        return dependencies, Image
    import asyncvnc
    return asyncvnc, Image


def screenshot(path):
    capture = inspect(['/usr/sbin/screencapture', '-x', '-m', str(path)], timeout=8)
    if capture.returncode or not path.is_file():
        raise RuntimeError('The local stock screenshot was unavailable')


def sample_region(image_module, path):
    with image_module.open(path) as source:
        frame = source.convert('RGB')
        return [frame.getpixel((frame.width*x//100, frame.height*y//100))
                for y in range(20, 76, 2) for x in range(32, 68, 2)]


def agreement(left, right):
    hits = sum(max(abs(a-b) for a, b in zip(first, second)) <= 16
               for first, second in zip(left, right))
    return round(hits / len(left), 3)


class ObservationError(RuntimeError):
    pass


def group_membership(username, group):
    result = inspect(['/usr/sbin/dseditgroup', '-o', 'checkmember', '-n', '/Local/Default',
                      '-m', username, group], timeout=8)
    response = re.match(r'\s*(yes|no)\b', result.stdout, re.IGNORECASE)
    if not response:
        raise RuntimeError('The disposable local group membership could not be verified')
    return response[1].lower() == 'yes'


@contextmanager
def existing_stock_acl_for(username):
    group = 'com.apple.access_screensharing'
    record = inspect(['/usr/bin/dscl', '.', '-read', f'/Groups/{group}', 'RecordName'], timeout=8)
    if record.returncode or f'RecordName: {group}' not in record.stdout:
        raise RuntimeError('The disposable guest did not expose an existing stock Screen Sharing access group')
    if username != 'rdcursorqa' or group_membership(username, 'admin') or group_membership(username, group):
        raise RuntimeError('The fresh standard account did not match the scoped stock ACL prerequisite')
    try:
        admin('/usr/sbin/dseditgroup', '-o', 'edit', '-n', '/Local/Default', '-a', username, '-t', 'user', group)
        if not group_membership(username, group) or group_membership(username, 'admin'):
            raise RuntimeError('The disposable ACL did not admit only the standard test user as intended')
        print('Verified temporary stock Screen Sharing ACL membership for only the fresh standard test account.',
              flush=True)
        yield
    finally:
        if group_membership(username, group):
            admin('/usr/sbin/dseditgroup', '-o', 'edit', '-n', '/Local/Default', '-d', username, '-t', 'user', group)
        if group_membership(username, group):
            raise RuntimeError('The disposable stock ACL membership did not clear')
        print('Verified no temporary standard test-account membership remains in the stock ACL.', flush=True)


class AppleOnlyWriter:
    def __init__(self, writer):
        self.writer = writer
        self.phase = 0

    def write(self, data):
        expected = (b'RFB 003.008\n', b'\x21')
        if self.phase < len(expected):
            if data != expected[self.phase]:
                raise ObservationError('The disposable viewer attempted a non-Apple authentication mode')
            self.phase += 1
        self.writer.write(data)

    def __getattr__(self, name):
        return getattr(self.writer, name)


def verify_ard_console(client_modules, keyboard, scratch, visual, artifact):
    original = Path('/dev/console').owner()
    if original != getpass.getuser() or not original.startswith('runner'):
        raise RuntimeError('The configured guest runner no longer owns the console')
    if subprocess.run(['/usr/bin/id', '-u', visual.TEST_ACCOUNT], timeout=5,
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode != 1:
        raise RuntimeError('The named ARD credential must come from a fresh disposable account')
    password = ''.join(secrets.choice('abcdefghijklmnopqrstuvwxyz23456789') for _ in range(20))
    visual.preflight.private_directory_command(
        'Create one independent standard ARD test account',
        ['/usr/bin/sudo', '-n', '/usr/sbin/sysadminctl', '-addUser', visual.TEST_ACCOUNT,
         '-fullName', 'Remote Desktop Cursor QA', '-password', password])
    visual.preflight.private_directory_command(
        'Verify the independent ARD test account through Directory Services',
        ['/usr/bin/dscl', '.', '-authonly', visual.TEST_ACCOUNT, password])

    desktop = scratch/'local-desktop.png'
    screenshot(desktop)
    asyncvnc, image_module = client_modules
    opened = []

    async def only_loopback(host, port):
        if (host, port) != ('127.0.0.1', 5900):
            raise ObservationError('Only the protected stock loopback connection is permitted')
        reader, writer = await asyncio.open_connection(host, port)
        opened.append(writer)
        return reader, AppleOnlyWriter(writer)

    async def compare_console():
        try:
            async with asyncvnc.connect('127.0.0.1', port=5900, username=visual.TEST_ACCOUNT,
                                        password=password, opener=only_loopback) as viewer:
                async def frame(path, wake=False):
                    if wake:
                        raise RuntimeError('The Apple credential observer does not send wake input')
                    image_module.fromarray(await asyncio.wait_for(viewer.screenshot(), timeout=22)).save(path)

                await compare_viewer_frames(frame, image_module, original, desktop, keyboard,
                                            scratch, visual, artifact, authentication=33)
        finally:
            for writer in opened:
                writer.close()
                try:
                    await asyncio.wait_for(writer.wait_closed(), timeout=3)
                except (OSError, asyncio.TimeoutError):
                    pass

    try:
        with existing_stock_acl_for(visual.TEST_ACCOUNT):
            asyncio.run(asyncio.wait_for(compare_console(), timeout=85))
    except ObservationError:
        raise
    except Exception as error:
        raise RuntimeError(f'The stock authenticated Apple observer failed ({type(error).__name__})') from None


async def compare_viewer_frames(capture, image_module, original, desktop, keyboard, scratch,
                                visual, artifact, authentication):
    first = scratch/'ard-desktop.png'
    second = scratch/'ard-locked.png'

    def owner_class():
        owner = Path('/dev/console').owner()
        if owner == original:
            return 'original-console-user'
        if owner == 'root':
            return 'root-loginwindow'
        if owner == visual.TEST_ACCOUNT:
            return 'disposable-test-user'
        return 'other-console-owner'

    def black_fraction(pixels):
        return round(sum(max(value) <= 5 for value in pixels) / len(pixels), 3)

    await capture(first)
    local_pixels = sample_region(image_module, desktop)
    remote_pixels = sample_region(image_module, first)
    same_desktop = agreement(local_pixels, remote_pixels)
    owner = owner_class()
    print(json.dumps({'stockFramebufferAuthenticated': authentication, 'sameDesktopSampleFraction': same_desktop,
                      'consoleOwnerClass': owner, 'remoteBlackSampleFraction': black_fraction(remote_pixels)}),
          flush=True)
    encrypt_file(visual, first, artifact)
    if owner != 'original-console-user' or len(set(local_pixels)) < 15 or same_desktop < 0.87:
        if authentication != 2:
            raise ObservationError('The authenticated window could not be verified as the existing stock console')
        matched = False
        for attempt, delay in enumerate((2, 4, 6), start=1):
            await asyncio.sleep(delay)
            wake = attempt == 2 and black_fraction(remote_pixels) >= 0.98
            await capture(second, wake=wake)
            current = scratch/'retained-physical-console.png'
            screenshot(current)
            local_pixels = sample_region(image_module, current)
            remote_pixels = sample_region(image_module, second)
            owner = owner_class()
            same_desktop = agreement(local_pixels, remote_pixels)
            dark = black_fraction(remote_pixels)
            print(json.dumps({'retainedViewerSample': attempt, 'ordinaryWakeKeySent': wake,
                              'consoleOwnerClass': owner, 'remoteBlackSampleFraction': dark,
                              'sameDesktopSampleFraction': same_desktop}), flush=True)
            if owner == 'original-console-user' and len(set(local_pixels)) >= 15 and same_desktop >= 0.87:
                matched = True
                break
            if dark < 0.98:
                break
        observed = scratch/'retained-stock-viewer-frame.png'
        observed.write_bytes(second.read_bytes())
        encrypt_file(visual, observed, artifact)
        if not matched:
            raise ObservationError('The retained stock viewer did not confirm the existing physical console')

    if not visual.run_step(keyboard, 'lock', env=os.environ, timeout=8):
        raise ObservationError('The standard disposable Lock Screen shortcut was unavailable')
    for _ in range(6):
        await asyncio.sleep(2)
        if subprocess.run([str(keyboard), 'verified-console-locked'], timeout=6,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            break
    else:
        raise ObservationError('The disposable console never entered the normal OS lock')
    local_lock = scratch/'local-loginwindow.png'
    screenshot(local_lock)
    await capture(second)
    local_locked = sample_region(image_module, local_lock)
    same_lock = agreement(local_locked, sample_region(image_module, second))
    screen_changed = agreement(local_pixels, local_locked) < 0.65
    print(json.dumps({'nativeLocked': True, 'sameLockedConsoleSampleFraction': same_lock,
                      'desktopVisiblyChangedAtLock': screen_changed}), flush=True)
    encrypt_file(visual, local_lock, artifact)
    encrypt_file(visual, second, artifact)
    if not screen_changed or len(set(local_locked)) < 10 or same_lock < 0.87:
        raise ObservationError('The protected ARD connection did not visibly match the locked physical console')


def prepare_stock_account_menu(keyboard, original, scratch, visual, artifact):
    env = dict(os.environ, RD_QA_INITIAL_CONSOLE=original)

    def action(step, timeout=14):
        return visual.run_step(keyboard, step, env=env, timeout=timeout)

    settings = inspect(['/usr/bin/open', 'x-apple.systempreferences:com.apple.ControlCenter-Settings.extension'])
    if settings.returncode != 0:
        raise ObservationError('The stock Control Center pane did not open')
    for attempt in range(6):
        time.sleep(2)
        if action('sequoia-control-center-visible'):
            break
    else:
        visual.encrypted_snapshot('sequoia-control-center-window-missing', scratch, artifact)
        raise ObservationError('The observed stock Control Center window could not be verified')
    if not action('sequoia-control-center-scroll', timeout=25):
        visual.encrypted_snapshot('sequoia-stock-scrollbar-unrecognized', scratch, artifact)
        raise ObservationError('The photographed stock Control Center scrollbar could not be verified')
    time.sleep(1)
    visual.encrypted_snapshot('sequoia-control-center-after-stock-drag', scratch, artifact)
    if not action('sequoia-user-switch-menu-setting', timeout=25):
        visual.encrypted_snapshot('sequoia-user-switch-setting-missing', scratch, artifact)
        raise ObservationError('The stock Fast User Switching menu setting was not visible')
    time.sleep(1)
    popup = scratch/'sequoia-user-switch-setting.png'
    try:
        screenshot(popup)
        encrypt_file(visual, popup, artifact)
        if not with_verified_frame(keyboard, 'sequoia-user-switch-show-name', popup):
            raise ObservationError('The stock Fast User Switching display popup did not expose Account Name')
    finally:
        popup.unlink(missing_ok=True)


def choose_stock_account(keyboard, original, scratch, visual, artifact):
    env = dict(os.environ, RD_QA_INITIAL_CONSOLE=original)
    entries = visual.preflight.checked(['/usr/bin/dscl', '.', '-list', '/Users', 'RealName'], timeout=8,
                                      stage='Check the visible account prefix uniquely identifies the test user')
    prefix = 'Remote Desktop C'
    matches = [entry.split(maxsplit=1) for entry in entries.splitlines()
               if len(entry.split(maxsplit=1)) == 2 and entry.split(maxsplit=1)[1].startswith(prefix)]
    if matches == [[visual.TEST_ACCOUNT, 'Remote Desktop Cursor QA']]:
        env['RD_QA_CONFIRMED_UNIQUE_ACCOUNT_PREFIX'] = prefix
    menu_entry = scratch/'sequoia-account-menu-not-open.png'
    screenshot(menu_entry)
    if not with_verified_frame(keyboard, 'sequoia-open-user-switcher', menu_entry, env):
        encrypt_file(visual, menu_entry, artifact)
        raise ObservationError('The verified stock Fast User Switching menu did not open')
    time.sleep(1)
    menu = scratch/'sequoia-account-menu.png'
    screenshot(menu)
    encrypt_file(visual, menu, artifact)
    selection = with_verified_frame(keyboard, 'sequoia-choose-disposable-account', menu, env)
    avatar = re.search(r'^selected-disposable-avatar (\d{1,4}),(\d{1,4})$', selection.stdout,
                       re.MULTILINE) if selection else None
    if avatar is None:
        raise ObservationError('The stock account menu did not visibly expose the exact disposable account')
    for attempt in range(10):
        owner = Path('/dev/console').owner()
        if owner == 'root':
            print('Normal Fast User Switching moved the disposable physical console to loginwindow.', flush=True)
            return menu, tuple(map(int, avatar.groups()))
        if owner != original:
            break
        time.sleep(1)
    raise ObservationError('The named stock account selection did not lead to the physical loginwindow')


def match_disposable_lock_avatar(image_module, chooser, avatar_center, picture):
    with image_module.open(chooser) as source, image_module.open(picture) as observation:
        if source.size != (1920, 1080) or observation.size != source.size:
            return None
        x, y = avatar_center
        if not 1473 <= x <= 1542 or not 52 <= y <= 80:
            return None
        template = source.convert('RGB').crop((x-24, y-24, x+24, y+24))
        pixels = observation.convert('RGB').load()
        candidates = []
        # The stock 1920×1080 screen displays the other account just above the active avatar.
        for size in (22, 24, 26, 28, 30, 32, 34, 36):
            resized = template.resize((size, size), image_module.Resampling.BILINEAR)
            signature = []
            for row in range(size):
                for col in range(size):
                    color = resized.getpixel((col, row))
                    if ((col-size*.5)**2 + (row-size*.5)**2 < (size*.46)**2
                            and max(color) > 112 and sum(color) > 250):
                        signature.append((col-size//2, row-size//2, color))
            if len(signature) < size**2 * .08:
                continue
            for match_x in range(975, 1011, 2):
                for match_y in range(830, 871, 2):
                    error = 0
                    for dx, dy, (red, green, blue) in signature:
                        r, g, b = pixels[match_x+dx, match_y+dy]
                        error += abs(red-r) + abs(green-g) + abs(blue-b)
                    candidates.append((error/(3*len(signature)), match_x, match_y))
        if not candidates:
            return None
        score, match_x, match_y = min(candidates)
        alternative = min((candidate[0] for candidate in candidates
                           if (candidate[1]-match_x)**2 + (candidate[2]-match_y)**2 >= 21**2), default=255)
        if score < 37 and alternative > score + 24:
            return match_x, match_y
        return None


async def observe_named_stock_prompt(capture, keyboard, scratch, visual, artifact, sign_in=None, avatar_action=None):
    hovered = False
    selected = False
    for sample, delay in enumerate((0, 2, 4, 3, 3, 4), start=1):
        await asyncio.sleep(delay)
        path = scratch / ('ard-desktop.png' if sample == 1 else 'ard-locked.png')
        wake = sample == 2
        await capture(path, wake=wake)
        if Path('/dev/console').owner() != 'root':
            raise ObservationError('The observed console stopped belonging to the physical loginwindow')
        frame = scratch / f'sequoia-loginwindow-retained-{sample}.png'
        frame.write_bytes(path.read_bytes())
        encrypt_file(visual, frame, artifact)
        print(json.dumps({'twoAccountRetainedFrame': sample, 'ordinaryWakeKeySent': wake,
                          'consoleOwnerClass': 'root-loginwindow'}), flush=True)
        verification = subprocess.run([str(keyboard), 'stock-retained-frame-test-account-prompt'], timeout=10,
                                      capture_output=True, text=True,
                                      env=dict(os.environ, RD_QA_STOCK_SHARING_FRAME=str(frame)))
        if verification.returncode == 0 and re.fullmatch(r'\d{1,4},\d{1,4}', verification.stdout.strip()):
            print('A fresh authenticated frame showed the exact disposable account beside Enter Password.', flush=True)
            if sign_in is not None:
                sign_in(*map(int, verification.stdout.strip().split(',')))
            return
        if avatar_action and not selected:
            acted = avatar_action(frame, click=hovered)
            if acted and hovered:
                selected = True
            elif acted:
                hovered = True
    raise ObservationError('The protected viewer did not recognize the exact named disposable login prompt')


def encrypt_file(visual, path, artifact):
    visual.preflight.checked(['/usr/bin/openssl', 'smime', '-encrypt', '-binary', '-aes256',
                              '-outform', 'DER', '-in', str(path), '-out', str(artifact/(path.name+'.p7m')),
                              str(PROBE/'visual-artifact-cert.pem')], timeout=9,
                             stage='Encrypt the disposable private comparison frame')


def protected_vnc_worker():
    if (os.environ.get('RD_QA_DISPOSABLE') != 'github-hosted' or os.environ.get('RUNNER_OS') != 'macOS'
            or os.environ.get('GITHUB_ACTIONS') != 'true' or len(sys.argv) != 4):
        return 2
    from vncdotool import api, client, rfb
    from PIL import Image
    from twisted.internet import reactor
    from twisted.internet.defer import Deferred
    logging.disable(logging.CRITICAL)

    class StockPasswordClient(client.VNCDoToolClient):
        SUPPORTED_AUTHS = {rfb.AuthTypes.VNC_AUTHENTICATION}
        MAX_CLIENT_VERSION = (3, 8)
        observation = None

        def _handleSecurityTypes(self, block):
            print('Stock type 2 appeared in the viewer offer.' if 2 in block
                  else 'Stock type 2 was absent from the viewer offer.', flush=True)
            try:
                return super()._handleSecurityTypes(block)
            except Exception as error:
                print(f'Stock selection handler failed ({type(error).__name__}).', flush=True)
                raise

        def vncRequestPassword(self):
            print('Stock type 2 delivered a password challenge.', flush=True)
            return super().vncRequestPassword()

        def _handleVNCAuthResult(self, block):
            print('Stock type 2 returned authentication success.' if block == b'\0\0\0\0'
                  else 'Stock type 2 returned an authentication failure.', flush=True)
            return super()._handleVNCAuthResult(block)

        def vncConnectionMade(self):
            print('Stock viewer completed ServerInit.', flush=True)
            return super().vncConnectionMade()

        def freshScreen(self, filename, cropped=False):
            Path(filename).unlink(missing_ok=True)
            self.screen = Image.new('RGB', (self.width, self.height))
            if cropped:
                x, y, width, height = 760, 780, 400, 280
                if self.width != 1920 or self.height != 1080:
                    return self
            else:
                x, y, width, height = 0, 0, self.width, self.height
            coverage = Image.new('1', (width, height))
            complete = Deferred()
            self.observation = (x, y, width, height, coverage, complete)
            self.framebufferUpdateRequest(x=x, y=y, width=width, height=height, incremental=False)
            complete.addTimeout(5, reactor)

            def finish(captured):
                self.observation = None
                if captured is True:
                    self.screen.save(filename)
                return self

            complete.addBoth(finish)
            return complete

        def updateRectangle(self, x, y, width, height, data):
            if self.observation is None or not data:
                return
            super().updateRectangle(x, y, width, height, data)
            origin_x, origin_y, requested_width, requested_height, coverage, _ = self.observation
            left, top = max(0, x-origin_x), max(0, y-origin_y)
            right, bottom = min(requested_width, x-origin_x+width), min(requested_height, y-origin_y+height)
            if left < right and top < bottom:
                coverage.paste(1, (left, top, right, bottom))

        def commitUpdate(self, rectangles=None):
            if self.observation is not None:
                _, _, _, _, coverage, complete = self.observation
                if coverage.getbbox() == (0, 0, *coverage.size) and coverage.getextrema() == (1, 1):
                    complete.callback(True)

    class StockPasswordFactory(client.VNCDoToolFactory):
        protocol = StockPasswordClient

    password = sys.stdin.readline(12).strip()
    if re.fullmatch(r'[a-z2-9]{8}', password) is None:
        return 2
    try:
        with api.connect('127.0.0.1::5900', password=password, timeout=9,
                         factory_class=StockPasswordFactory) as viewer:
            viewer.freshScreen(sys.argv[2])
            if not Path(sys.argv[2]).is_file():
                raise ObservationError('No fresh complete initial stock framebuffer arrived within the bound')
            captured = time.monotonic()
            print('authenticated-frame', flush=True)
            while (command := sys.stdin.readline(20)) in (
                    'capture\n', 'wake-capture\n', 'hover-avatar\n', 'choose-avatar\n', 'sign-in\n'):
                if command in ('hover-avatar\n', 'choose-avatar\n'):
                    location = sys.stdin.readline(12).strip()
                    if (time.monotonic()-captured > 15 or Path('/dev/console').owner() != 'root'
                            or re.fullmatch(r'\d{1,4},\d{1,4}', location) is None):
                        raise ObservationError('The observed disposable stock avatar was no longer current')
                    x, y = map(int, location.split(','))
                    if not 975 <= x <= 1010 or not 830 <= y <= 870:
                        raise ObservationError('The observed stock avatar was outside its verified region')
                    viewer.mouseMove(x, y)
                    if command == 'choose-avatar\n':
                        viewer.mousePress(1)
                    print('stock-avatar-input-sent', flush=True)
                    continue
                if command == 'sign-in\n':
                    location = sys.stdin.readline(12).strip()
                    credential = sys.stdin.readline(23).strip()
                    if (time.monotonic()-captured > 15 or Path('/dev/console').owner() != 'root'
                            or re.fullmatch(r'\d{1,4},\d{1,4}', location) is None
                            or re.fullmatch(r'[a-z2-9]{20}', credential) is None):
                        raise ObservationError('The verified disposable stock prompt was no longer current')
                    x, y = map(int, location.split(','))
                    if not 0 < x < 1920 or not 0 < y < 1080:
                        raise ObservationError('The verified disposable stock field did not fit the observed display')
                    viewer.mouseMove(x, y)
                    viewer.mousePress(1)
                    for character in credential:
                        viewer.keyPress(character)
                    del credential
                    viewer.keyPress('return')
                    print('normal-job-sign-in-submitted', flush=True)
                    break
                if command == 'wake-capture\n':
                    viewer.keyPress('shift')
                    print('The ordinary Shift wake reached the retained stock connection.', flush=True)
                    time.sleep(1)
                viewer.freshScreen(sys.argv[3], cropped=True)
                if not Path(sys.argv[3]).is_file():
                    print('No fresh stock prompt-region frame arrived; requesting one full refresh.', flush=True)
                    viewer.freshScreen(sys.argv[3])
                    if not Path(sys.argv[3]).is_file():
                        raise ObservationError('Neither bounded stock framebuffer refresh returned fresh pixels')
                else:
                    print('The retained stock connection refreshed the exact prompt region.', flush=True)
                captured = time.monotonic()
                print('second-frame', flush=True)
        return 0
    except Exception as error:
        print(f'Stock password console viewer failed ({type(error).__name__}).', flush=True)
        return 1
    finally:
        api.shutdown()


def verify_password_console(client_modules, keyboard, scratch, visual, artifact, disposable_account=None):
    dependency_path, image_module = client_modules
    original = Path('/dev/console').owner()
    if original != getpass.getuser() or not original.startswith('runner'):
        raise RuntimeError('The configured guest runner no longer owns the console')
    if not exact_stock_control(keyboard, 'stock-sharing-enable-password-mode'):
        raise RuntimeError('The observed protected VNC option was not enabled')
    time.sleep(2)
    visual.encrypted_snapshot('stock-vnc-password-form-before-input', scratch, artifact)
    password = ''.join(secrets.choice('abcdefghijklmnopqrstuvwxyz23456789') for _ in range(8))
    secret_path = scratch/'private-stock-vnc-password'
    secret_path.write_text(password)
    try:
        result = subprocess.run([str(keyboard), 'stock-sharing-set-private-vnc-password'], timeout=20,
                                env=dict(os.environ, RD_QA_STOCK_VNC_PASSWORD_FILE=str(secret_path)),
                                capture_output=True, text=True)
        print(f'stock-sharing-set-private-vnc-password status {result.returncode} {result.stdout.strip()}', flush=True)
        if result.returncode != 0:
            raise RuntimeError('The standard stock Options password field was not verified and committed')
    finally:
        secret_path.unlink(missing_ok=True)
    try:
        check_stock_protocol(required_type=2)
    except TimeoutError:
        if (not exact_stock_control(keyboard, 'stock-sharing-ax-information')
                or not exact_stock_control(keyboard, 'stock-sharing-verify-password-mode')):
            raise RuntimeError('The stock VNC option did not verifiably persist after Done') from None
        print('Verified the protected VNC option remained enabled after Done.', flush=True)
        if (not exact_stock_control(keyboard, 'stock-sharing-close-information')
                or not exact_stock_control(keyboard, 'stock-sharing-ax-turn-off')):
            raise RuntimeError('The verified stock Sharing control could not be turned off') from None
        for _ in range(8):
            if not listeners_exist():
                break
            time.sleep(1)
        else:
            raise RuntimeError('The stock endpoint did not close during the guarded Settings restart')
        if not exact_stock_control(keyboard, 'stock-sharing-ax-toggle'):
            raise RuntimeError('The stock service did not restart through its verified Settings control')
        check_stock_protocol(required_type=2)
    desktop = scratch/'local-desktop.png'
    screenshot(desktop)
    avatar_fixture = None
    if disposable_account and os.environ.get('RD_QA_CONNECT_BEFORE_ACCOUNT_SWITCH') != '1':
        avatar_fixture = choose_stock_account(keyboard, original, scratch, visual, artifact)
    first, second = scratch/'ard-desktop.png', scratch/'ard-locked.png'
    viewer = subprocess.Popen([sys.executable, __file__, '--protected-vnc-worker', str(first), str(second)],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0,
                              env=dict(os.environ, PYTHONPATH=str(dependency_path)))
    try:
        viewer.stdin.write((password+'\n').encode())
        password = ''

        def await_viewer(expected):
            deadline = time.monotonic() + 22
            stages = (
                b'Stock type 2 appeared in the viewer offer.',
                b'Stock type 2 was absent from the viewer offer.',
                b'Stock type 2 delivered a password challenge.',
                b'Stock type 2 returned authentication success.',
                b'Stock type 2 returned an authentication failure.',
                b'Stock viewer completed ServerInit.',
                b'The ordinary Shift wake reached the retained stock connection.',
                b'No fresh stock prompt-region frame arrived; requesting one full refresh.',
                b'The retained stock connection refreshed the exact prompt region.',
            )
            while time.monotonic() < deadline:
                ready, _, _ = select.select([viewer.stdout], [], [], max(0, deadline-time.monotonic()))
                observed = viewer.stdout.readline().strip() if ready else b''
                if observed == expected:
                    return
                if observed in stages or re.fullmatch(
                        rb'Stock (password console viewer|selection handler) failed \([a-zA-Z_]+\)\.', observed):
                    print(observed.decode(), flush=True)
                if not observed:
                    break
            raise RuntimeError('The protected stock viewer did not return the requested framebuffer')

        async def capture(path, wake=False):
            if path == second:
                viewer.stdin.write(b'wake-capture\n' if wake else b'capture\n')
            await_viewer(b'authenticated-frame' if path == first else b'second-frame')

        def sign_in(x, y):
            uid, credential = disposable_account
            if Path('/dev/console').owner() != 'root':
                raise ObservationError('The physical console left the verified loginwindow before normal sign-in')
            viewer.stdin.write(b'sign-in\n' + f'{x},{y}\n'.encode() + credential.encode() + b'\n')
            await_viewer(b'normal-job-sign-in-submitted')
            for _ in range(28):
                console = Path('/dev/console').stat()
                if console.st_uid == uid and Path('/dev/console').owner() == visual.TEST_ACCOUNT:
                    print('Normal macOS sign-in made the exact disposable test account the physical console owner.',
                          flush=True)
                    return
                if Path('/dev/console').owner() != 'root':
                    break
                time.sleep(1)
            raise ObservationError('Normal sign-in did not make the exact disposable account the active console owner')

        def avatar_action(frame, click):
            if avatar_fixture is None or Path('/dev/console').owner() != 'root':
                return False
            point = match_disposable_lock_avatar(image_module, *avatar_fixture, frame)
            if point is None:
                return False
            command = b'choose-avatar\n' if click else b'hover-avatar\n'
            viewer.stdin.write(command + f'{point[0]},{point[1]}\n'.encode())
            await_viewer(b'stock-avatar-input-sent')
            print('Selected the matching disposable lock-screen avatar.' if click
                  else 'Hovered the matching disposable lock-screen avatar.', flush=True)
            return True

        if disposable_account:
            allow_sign_in = os.environ.get('RD_QA_CONNECT_BEFORE_ACCOUNT_SWITCH') != '1'
            observation = observe_named_stock_prompt(capture, keyboard, scratch, visual, artifact,
                                                    sign_in=sign_in if allow_sign_in else None,
                                                    avatar_action=avatar_action if avatar_fixture else None)
        else:
            observation = compare_viewer_frames(capture, image_module, original, desktop, keyboard, scratch,
                                                visual, artifact, authentication=2)
        asyncio.run(asyncio.wait_for(observation, timeout=85))
    except (RuntimeError, TimeoutError):
        visual.encrypted_snapshot('stock-viewer-failure-before-local-login', scratch, artifact)
        raise
    finally:
        if viewer.poll() is None:
            viewer.terminate()
        try:
            viewer.wait(timeout=4)
        except subprocess.TimeoutExpired:
            viewer.kill()
            viewer.wait(timeout=3)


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
        info_only = os.environ.get('RD_QA_STOCK_INFO_ONLY') == '1'
        protected_mode = os.environ.get('RD_QA_PROTECTED_CONSOLE_MODE') == '1'
        disposable_account = None
        ard = None if info_only else prepare_console_observer(scratch, protected_mode)
        inspect(['/usr/bin/open', '-a', 'System Settings'])
        time.sleep(5)
        if os.environ.get('RD_QA_PROBE_STOCK_ACCOUNT_PROMPT') == '1':
            original = Path('/dev/console').owner()
            disposable_account = visual.preflight.create_fresh_account(original)
            if os.environ.get('RD_QA_CONNECT_BEFORE_ACCOUNT_SWITCH') != '1':
                prepare_stock_account_menu(keyboard, original, scratch, visual, artifact)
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
            except (RuntimeError, TimeoutError):
                visual.encrypted_snapshot('stock-sharing-activation-blocker', scratch, artifact)
                raise
            information_opened = exact_stock_control(keyboard, 'stock-sharing-ax-information')
            if information_opened:
                time.sleep(2)
                exact_stock_control(keyboard, 'stock-sharing-access-state')
                visual.encrypted_snapshot('stock-sharing-options', scratch, artifact)
            else:
                visual.encrypted_snapshot('stock-sharing-active', scratch, artifact)
            if protected_mode:
                if not information_opened or not ard:
                    raise RuntimeError('The actual stock Options sheet must be open for the protected VNC probe')
                verify_password_console(ard, keyboard, scratch, visual, artifact, disposable_account)
            elif ard:
                if information_opened:
                    exact_stock_control(keyboard, 'stock-sharing-close-information')
                verify_ard_console(ard, keyboard, scratch, visual, artifact)

        verify_firewall_guard(verify_service)


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == '--protected-vnc-worker':
        raise SystemExit(protected_vnc_worker())
    main()
