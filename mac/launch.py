#!/usr/bin/env python3
"""Signed-in Mac desktop bridge. Starts only by an explicit command, never at boot."""
import os
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parent


def read_project():
    import json
    return json.loads((ROOT / 'project.json').read_text(encoding='utf-8'))


def show_version():
    project = read_project()
    print(f"{project['name']} {project['version']}")


def reexec_python():
    """Select the checkout's Python before importing bridge dependencies."""
    fallback_attempted = os.environ.pop('_REMOTEDESKTOP_PYTHON3_FALLBACK', None)
    venv = ROOT / '.venv'
    python = venv / 'bin/python'
    if python.is_file() and os.access(python, os.X_OK):
        if Path(sys.prefix).resolve() == venv.resolve():
            return
        os.execv(str(python), [str(python), str(ROOT / 'launch.py'), *sys.argv[1:]])
    elif not fallback_attempted:
        python = shutil.which('python3')
        if python and Path(python).resolve() != Path(sys.executable).resolve():
            # macOS's /usr/bin/python3 can delegate to a different executable.
            env = {**os.environ, '_REMOTEDESKTOP_PYTHON3_FALLBACK': '1'}
            os.execve(python, [python, str(ROOT / 'launch.py'), *sys.argv[1:]], env)


if __name__ == '__main__':
    if sys.argv[1:] == ['--version']:
        show_version()
        raise SystemExit(0)
    reexec_python()
    try:
        import aiohttp
        import cryptography
    except ImportError:
        from mac_remote.provision import ensure_python
        if os.environ.pop('_REMOTE_DESKTOP_REPAIRED_PYTHON', None):
            raise SystemExit('Mac Remote Desktop: The private Python dependencies could not be loaded after repair.')
        try:
            python = ensure_python(ROOT)
        except RuntimeError as error:
            raise SystemExit(f'Mac Remote Desktop: {error}') from None
        env = {**os.environ, '_REMOTE_DESKTOP_REPAIRED_PYTHON': '1'}
        os.execve(str(python), [str(python), str(ROOT / 'launch.py'), *sys.argv[1:]], env)

import argparse
import asyncio
import contextlib
import getpass
import json
import logging
import re
import secrets
import signal
import tempfile
import time
import warnings
from aiohttp import web, TCPConnector
from mac_remote import access, updater
from mac_remote.background import BridgeRuntime, InstanceLock, control, read_state, spawn_detached, wait_ready, worker_released
from mac_remote.direct import TUNNELRUNNER_TIMEOUT, run_direct, tunnelrunner_executable
from mac_remote.provision import build_host, ensure_caddy
from mac_remote.display import atomic_json
from mac_remote.gateway import BrowserFiles, create_app
from mac_remote.native import ensure_host, status as native_status
from mac_remote.resolver import wait_for_login
from mac_remote.routing import configure as configure_routing, routing_status
from mac_remote.terminal import run_menu, update_bar

GATEWAY_PORT = 6180
DEFAULT_TUNNEL = 'direct'
SERVEO_WARNING_HEADER = {'serveo-skip-browser-warning': 'true'}
SERVEO_URL = re.compile(rb'Forwarding HTTP traffic from (https://[a-z0-9-]+\.(?:serveousercontent\.com|serveo\.net))')
SETTINGS_FILE = 'config/terminal-settings.json'
RESTART_MARKER = 'logs/runtime/restart-after-update.json'


def preferred_port():
    try:
        value = json.loads((ROOT / SETTINGS_FILE).read_text(encoding='utf-8'))['port']
    except (OSError, ValueError, TypeError, KeyError):
        return 443
    return value if type(value) is int and value in {443, 80} else 443


def save_port(port):
    if type(port) is not int or port not in {443, 80}:
        raise ValueError('Choose port 443 or 80.')
    atomic_json(ROOT / SETTINGS_FILE, {'port': port})
    return f'Port {port} saved for the next session.'


def password():
    path = ROOT / 'config/private.txt'
    if not path.exists():
        raise RuntimeError('Set gateway_password=your-password in config/private.txt (at least 8 characters).')
    os.chmod(path, 0o600)
    values = dict(setting for line in path.read_text(encoding='utf-8-sig').splitlines()
                  if (setting := private_setting(line)) is not None)
    value = values.get('gateway_password', '').strip()
    if len(value) < 8:
        raise RuntimeError('gateway_password must contain at least 8 characters.')
    return value


def private_setting(line):
    if '=' not in line or line.lstrip().startswith('#'):
        return None
    name, value = line.split('=', 1)
    return name.strip(), value.strip()


def set_password(reader=None):
    lock = InstanceLock(ROOT)
    if not lock.acquire():
        raise RuntimeError('Stop the bridge first (remote --stop). The new password applies at the next start.')
    try:
        if reader is None:
            if not sys.stdin.isatty():
                raise RuntimeError('Use an interactive terminal to enter your password privately (SSH: ssh -t).')
            with warnings.catch_warnings():
                warnings.simplefilter('error', getpass.GetPassWarning)
                try:
                    first = getpass.getpass('New remote desktop password (at least 8 characters, hidden): ')
                    second = getpass.getpass('Confirm the password: ')
                except getpass.GetPassWarning:
                    raise RuntimeError('This terminal could not hide password input.') from None
                except EOFError:
                    raise RuntimeError('Password change canceled.') from None
        else:
            first, second = reader()
        if first != second:
            raise RuntimeError('The passwords did not match.')
        if len(first) < 8 or first.strip() != first or not first.isprintable():
            raise RuntimeError('Use at least 8 printable characters with no leading or trailing whitespace.')
        path = ROOT / 'config/private.txt'
        path.parent.mkdir(mode=0o700, exist_ok=True)
        existing = path.read_text(encoding='utf-8-sig').splitlines() if path.exists() else []
        lines = [line for line in existing if (private_setting(line) or (None,))[0] != 'gateway_password']
        fd, name = tempfile.mkstemp(prefix='.private-', dir=path.parent)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                stream.write('\n'.join([*lines, 'gateway_password=' + first, '']))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)
        return 'Password saved. It applies the next time the bridge starts.'
    finally:
        lock.close()

def tunnel_command(port):
    known_hosts = ROOT / 'mac_remote/serveo_known_hosts'
    # Serveo assigns a hostname based partly on the SSH username. Use a fresh
    # one so parallel probes and restarts get independent URLs.
    user = 'remote-desktop-' + secrets.token_hex(6)
    return ['/usr/bin/ssh', '-F', '/dev/null', '-nT', '-oConnectTimeout=8',
        '-oExitOnForwardFailure=yes', '-oServerAliveInterval=15', '-oServerAliveCountMax=3',
        '-oStrictHostKeyChecking=yes', f'-oUserKnownHostsFile="{known_hosts}"',
        '-oGlobalKnownHostsFile=/dev/null', '-oHostKeyAlgorithms=ssh-ed25519',
        # Serveo accepts an anonymous keyboard-interactive exchange with no prompts.
        '-oPreferredAuthentications=keyboard-interactive', '-oNumberOfPasswordPrompts=1',
        '-l', user, '-R', f'80:127.0.0.1:{port}', '--', 'serveo.net', '--https-only']

async def run_tunnel(port, ready, gateway_id):
    process = await asyncio.create_subprocess_exec(*tunnel_command(port),
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT, start_new_session=True,
        env={**os.environ, 'SSH_ASKPASS_REQUIRE': 'never'})
    discovered = asyncio.get_running_loop().create_future()
    exit_reason = None

    async def output():
        nonlocal exit_reason
        async for line in process.stdout:
            line = re.sub(rb'\x1b\[[0-9;]*m', b'', line).strip()
            match = SERVEO_URL.fullmatch(line)
            if b'Host key verification failed' in line:
                exit_reason = 'Serveo SSH host key verification failed.'
            elif b'Permission denied (' in line or b'registration required' in line.lower():
                exit_reason = 'Serveo rejected anonymous SSH access.'
            elif b'Could not resolve hostname' in line or b'connect to host' in line:
                exit_reason = 'Could not connect to Serveo over SSH.'
            if match and not discovered.done():
                discovered.set_result(match[1].decode('ascii'))

    async def mark_ready():
        try:
            url = await asyncio.wait_for(discovered, 25)
        except TimeoutError:
            raise RuntimeError('Serveo did not announce a public URL within 25 seconds.') from None
        try:
            await wait_for_login(url, connector=TCPConnector(), headers=SERVEO_WARNING_HEADER,
                                 expected_gateway=gateway_id)
        except TimeoutError as error:
            raise RuntimeError(f'Serveo HTTPS login verification failed ({error}).') from None
        ready(url)

    reader = asyncio.create_task(output())
    readiness = asyncio.create_task(mark_ready())
    try:
        done, _ = await asyncio.wait([reader, readiness], return_when=asyncio.FIRST_COMPLETED)
        if reader not in done:
            await readiness
        await reader
        if exit_reason:
            raise RuntimeError(exit_reason)
        raise RuntimeError('Serveo disconnected. Choose Start to reconnect.')
    finally:
        readiness.cancel()
        try:
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 5)
                except asyncio.TimeoutError:
                    with contextlib.suppress(ProcessLookupError):
                        process.kill()
                    await asyncio.wait_for(process.wait(), 5)
        finally:
            reader.cancel()
            await asyncio.gather(reader, readiness, return_exceptions=True)

async def operation(runtime, tunnel):
    if tunnel == 'direct':
        await run_direct(ROOT, runtime, password(), preferred_port=preferred_port())
        return
    state = await ensure_host(ROOT)
    runtime.publish(host=state, tunnel=tunnel)
    browser_files = BrowserFiles(ROOT)
    runtime.reload_web = browser_files.reload
    runtime.publish(live_updates=True)
    gateway_id = secrets.token_hex(24)
    runner = web.AppRunner(create_app(ROOT, password(), tunnel=tunnel, browser_files=browser_files,
                                     gateway_id=gateway_id),
                           access_log=None, shutdown_timeout=3)
    await runner.setup()
    try:
        await web.TCPSite(runner, '127.0.0.1', GATEWAY_PORT).start()
        if tunnel == 'local':
            runtime.ready(f'http://127.0.0.1:{GATEWAY_PORT}')
            await asyncio.Future()
        await run_tunnel(GATEWAY_PORT, runtime.ready, gateway_id)
    finally:
        await runner.cleanup()

async def worker(tunnel, verbose=False):
    runtime = BridgeRuntime(ROOT)
    if not await runtime.open():
        return
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        loop.add_signal_handler(signum, runtime.request_stop, 'Stop signal')
    error = None
    async def announce():
        while not runtime.state.get('url'):
            await asyncio.sleep(.2)
        print('Url: ' + runtime.state['url'] + '\nCtrl+C to stop.', flush=True)
        host = runtime.state.get('host', {})
        if not host.get('ready', True):
            print(host.get('message', ''), flush=True)
    announcement = asyncio.create_task(announce()) if verbose else None
    try:
        await runtime.supervise(operation(runtime, tunnel))
    except Exception as exc:
        error = str(exc); logging.exception('Bridge failed')
    finally:
        if announcement:
            announcement.cancel()
            await asyncio.gather(announcement, return_exceptions=True)
        runtime.finish(error); await runtime.close()
    if error:
        raise RuntimeError(error)

def show(status):
    try:
        status = {**status, 'host': asyncio.run(native_status(ROOT))}
    except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError):
        status = {**status, 'host': {'ready': False, 'message': 'Native host unavailable; the browser will retry it.'}}
    print('\nMac Remote Desktop — ' + status.get('phase', 'running'), flush=True)
    print('Url: ' + (status.get('url') or 'Getting URL...'), flush=True)
    print('Runs in background. Stop: remote --stop', flush=True)
    print('Automatic stop: ' + status.get('stop_at', '2:45 PM local time'), flush=True)
    host = status.get('host', {})
    if not host.get('ready', True):
        print('\nNot streaming yet: ' + host.get('message', 'Mac permissions required'), flush=True)

def stop_background(*, output=None):
    emit = output or (lambda message: print(message, flush=True))
    current = control(ROOT, 'stop')
    if not current:
        emit('Not running.')
        return
    emit('Stopping the bridge...')
    # A direct stop can arrive while registration is still in flight.
    timeout = 2 * TUNNELRUNNER_TIMEOUT + 15 if current.get('tunnel') == 'direct' else 30
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        saved = read_state(ROOT)
        if saved.get('instance') == current['instance'] and saved.get('phase') in {'stopped', 'failed'} and worker_released(ROOT):
            if saved.get('error'):
                raise RuntimeError(saved['error'])
            emit('Stopped.')
            return
        time.sleep(.1)
    raise RuntimeError('Cleanup is still pending. Check logs/launch.log before restarting.')

def require_key():
    """Refuse to start without Nick's access key (see docs/ACCESS-KEYS.md)."""
    return access.require_access(ROOT)

def prepare_native():
    app = ROOT / 'dist/Mac Remote Desktop Next.app/Contents/MacOS/MacRemoteHost'
    if app.is_file():
        return
    lock = InstanceLock(ROOT, name='git-update.lock')
    if not lock.acquire():
        raise RuntimeError('The Mac host is being installed. Try Start again shortly.')
    try:
        if not app.is_file():
            build_host(ROOT)
    finally:
        lock.close()


def start_background(tunnel=DEFAULT_TUNNEL, *, output=None):
    current = control(ROOT)
    if current:
        if current['phase'] == 'stopping' or (current['phase'] == 'running' and not current.get('url')):
            stop_background(output=output)
            current = None
    if current:
        if current['phase'] == 'starting':
            if output is None:
                print('Getting URL...', flush=True)
            else:
                output('Waiting for the tunnel')
            current = wait_ready(ROOT, None, previous_instance=current["instance"])
        if output is None:
            show(current)
        return current
    require_key()
    password()
    prepare_native()
    if tunnel == 'direct' and tunnelrunner_executable() is None:
        ensure_caddy()
    if output is None:
        print('Mac Remote Desktop\nGetting URL...', flush=True)
    else:
        output('Waiting for the tunnel')
    previous = read_state(ROOT).get('instance')
    process = spawn_detached([sys.executable, str(ROOT / 'launch.py'), '--worker', f'--{tunnel}'], ROOT)
    current = wait_ready(ROOT, process, previous_instance=previous)
    if output is None:
        show(current)
    return current

def menu_status():
    current = control(ROOT)
    if current:
        return current
    error = read_state(ROOT).get('error')
    return {'phase': 'failed' if error else 'stopped', 'error': error}


def diagnostics():
    """Only share known flags and event types, never free-form log fields."""
    current = control(ROOT) or {}
    saved = current or read_state(ROOT)
    phase = current.get('phase', 'failed' if saved.get('phase') == 'failed' else 'stopped')
    tunnel = current.get('tunnel')
    try:
        native = asyncio.run(native_status(ROOT))
    except (OSError, ValueError, asyncio.TimeoutError, asyncio.IncompleteReadError):
        native = {}
    known_events = {
        'stream.request', 'stream.open', 'stream.first_video', 'stream.error', 'stream.closed',
        'client.decoder-error', 'client.first-frame', 'client.stalled', 'client.status-not-ready',
    }
    recent = []
    try:
        with (ROOT / 'logs/connection-diagnostics.log').open('rb') as log:
            log.seek(max(0, os.fstat(log.fileno()).st_size - 32768))
            for line in log.read(32768).splitlines():
                _, _, data = line.partition(b' {')
                if not data:
                    continue
                try:
                    record = json.loads(b'{' + data)
                except (ValueError, UnicodeDecodeError):
                    continue
                event = record.get('event')
                if isinstance(event, str) and event in known_events:
                    recent.append(event)
    except OSError:
        pass
    return {
        'bridge': phase if phase in {'starting', 'running', 'stopping', 'stopped', 'failed'} else 'unknown',
        'tunnel': tunnel if tunnel in {'direct', 'serveo', 'local'} else None,
        'nativeHostResponded': bool(native),
        'native': {key: native[key] for key in ('ready', 'screenRecording', 'accessibility', 'desktop')
                   if type(native.get(key)) is bool},
        'recentVideoEvents': recent[-8:],
    }


def update_background():
    current = control(ROOT)
    if not current or current.get('phase') != 'running':
        raise RuntimeError('Start the bridge before applying a browser update.')
    if not current.get('live_updates'):
        raise RuntimeError('This bridge predates live updates. The existing session is still running.')
    result = control(ROOT, 'update')
    if not result or result.get('instance') != current.get('instance'):
        raise RuntimeError('Update could not be confirmed. Check remote --status.')
    if result.get('update_state') != 'applied':
        raise RuntimeError('Browser files could not be read. The previous browser revision is still available.')
    if result.get('url') != current.get('url'):
        raise RuntimeError('The tunnel URL changed while applying the update. Check remote --status.')
    return 'Browser assets updated. The tunnel URL is unchanged. Reload the viewer to use them.'


def repository_update(progress=None, *, output=None):
    current = control(ROOT) or {}
    marker = ROOT / RESTART_MARKER
    try:
        message = updater.update(ROOT, running=bool(current), progress=progress, output=output)
    except updater.RestartRequired:
        atomic_json(marker, {'tunnel': current.get('tunnel', DEFAULT_TUNNEL)})
        stop_background(output=output)
        message = updater.update(ROOT, running=False, progress=progress, output=output)
    try:
        previous = json.loads(marker.read_text())
    except FileNotFoundError:
        return message
    tunnel = previous.get('tunnel')
    if tunnel not in {DEFAULT_TUNNEL, 'serveo', 'local'}:
        tunnel = DEFAULT_TUNNEL
    try:
        start_background(tunnel, output=output)
    except (RuntimeError, OSError) as error:
        raise RuntimeError(f'{message} The bridge could not restart: {error}') from None
    marker.unlink(missing_ok=True)
    return message + ' The bridge is running.'

def main():
    parser = argparse.ArgumentParser(
        description='Mac browser remote desktop. With no arguments, open the menu or print status.')
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--version', action='store_true', help='Show the installed Mac version')
    group.add_argument('--status', action='store_true')
    group.add_argument('--diagnose', action='store_true', help='Show shareable video diagnostics without starting')
    group.add_argument('--stop', action='store_true')
    group.add_argument('--start', action='store_true',
        help='Start in the background (TunnelRunner by default) or show the current URL')
    group.add_argument('--restart', action='store_true',
        help='Stop, wait for cleanup, then start in the selected mode (default: TunnelRunner)')
    group.add_argument('--check', action='store_true', help='Passive permission check; never opens a privacy dialog')
    group.add_argument('--foreground', action='store_true')
    group.add_argument('--set-key', nargs='?', const='', default=None, metavar='KEY',
        help='Paste or pass the access key Nick sent you')
    group.add_argument('--set-password', action='store_true', help='Set the gateway password using a hidden prompt')
    group.add_argument('--update', action='store_true', help='Reload browser assets without changing the tunnel URL')
    group.add_argument('--check-updates', action='store_true', help='Check GitHub for Mac updates')
    group.add_argument('--upgrade', action='store_true', help='Install the latest Mac version from GitHub')
    group.add_argument('--worker', action='store_true', help=argparse.SUPPRESS)
    tunnels = parser.add_mutually_exclusive_group()
    tunnels.add_argument('--serveo', dest='tunnel', action='store_const', const='serveo',
        help='Force Serveo for a new session')
    tunnels.add_argument('--local', dest='tunnel', action='store_const', const='local',
        help='Local-only testing without a public tunnel')
    parser.add_argument('--direct', action='store_true',
        help='Compatibility flag for the default TunnelRunner mode (*.personal.serverregister.link)')
    parser.set_defaults(tunnel=DEFAULT_TUNNEL)
    args = parser.parse_args()
    if args.version:
        show_version()
        return 0
    os.umask(0o077)
    if args.check:
        prepare_native()
        state = asyncio.run(ensure_host(ROOT)); print(json.dumps(state, indent=2))
        return 0 if state.get('ready') else 2
    if args.set_key is not None:
        print(access.prompt_and_save_key(ROOT, text=args.set_key or None)); return 0
    if args.set_password:
        print(set_password()); return 0
    if args.diagnose:
        print(json.dumps(diagnostics(), indent=2)); return 0
    if args.update:
        print(update_background()); return 0
    if args.check_updates:
        info = updater.check_updates(ROOT)
        print(f"Mac updates available: {info['behind']}" if info['behind'] else 'Mac version is up to date.')
        return 0
    if args.upgrade:
        def progress(step, label):
            print(update_bar(step, label), flush=True)
        print(update_bar(4, repository_update(progress)), flush=True); return 0
    if args.worker or args.foreground:
        (ROOT / 'logs').mkdir(mode=0o700, exist_ok=True)
        logging.basicConfig(filename=ROOT / 'logs/launch.log', level=logging.INFO,
            format='%(asctime)s %(levelname)s %(message)s')
        require_key()
        if args.foreground:
            prepare_native()
            if args.tunnel == 'direct' and tunnelrunner_executable() is None:
                ensure_caddy()
            print('Mac Remote Desktop — starting. Ctrl+C to stop.', flush=True)
        asyncio.run(worker(args.tunnel, args.foreground)); return 0
    if args.stop:
        stop_background()
        (ROOT / RESTART_MARKER).unlink(missing_ok=True)
        return 0
    if args.status:
        current = control(ROOT)
        show(current) if current else print('Not running.')
        return 0
    if args.start:
        start_background(args.tunnel); return 0
    if args.restart:
        stop_background(); start_background(args.tunnel); return 0
    run_menu('Mac Remote Desktop', menu_status,
             lambda *, output: start_background(args.tunnel, output=output), stop_background,
             update=repository_update, update_check=lambda: updater.check_updates(ROOT)['behind'],
             settings=(preferred_port, save_port, set_password,
                       lambda: read_project()['version'],
                       (lambda: routing_status(ROOT), lambda: configure_routing(ROOT))))
    return 0

if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print('\nCanceled. Background mode can be stopped with remote --stop.')
        raise SystemExit(130)
    except Exception as exc:
        print('Mac Remote Desktop: ' + str(exc), file=sys.stderr)
        raise SystemExit(1)
