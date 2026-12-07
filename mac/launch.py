#!/usr/bin/env python3
"""Signed-in Mac desktop bridge. Starts only by an explicit command, never at boot."""
import os
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parent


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
    reexec_python()

import argparse
import asyncio
import contextlib
import json
import logging
import re
import secrets
import signal
import time
from aiohttp import web, TCPConnector
from mac_remote import access, updater
from mac_remote.background import BridgeRuntime, control, read_state, spawn_detached, wait_ready
from mac_remote.direct import TUNNELRUNNER_TIMEOUT, TunnelRunnerError, current_url, run_direct
from mac_remote.gateway import create_app
from mac_remote.native import ensure_host, status as native_status
from mac_remote.resolver import TunnelResolver, wait_for_login
from mac_remote.terminal import run_menu

GATEWAY_PORT = 6180
DEFAULT_TUNNEL = 'direct'
SERVEO_WARNING_HEADER = {'serveo-skip-browser-warning': 'true'}
SERVEO_URL = re.compile(rb'Forwarding HTTP traffic from (https://[a-z0-9-]+\.(?:serveousercontent\.com|serveo\.net))')
CLOUDFLARE_URL = re.compile(rb'https://[a-z0-9-]+\.trycloudflare\.com(?![a-z0-9.:-])')

def password():
    path = ROOT / 'config/private.txt'
    if not path.exists():
        raise RuntimeError('Set gateway_password=your-password in config/private.txt (at least 8 characters).')
    os.chmod(path, 0o600)
    values = dict(line.split('=', 1) for line in path.read_text(encoding='utf-8-sig').splitlines()
        if '=' in line and not line.lstrip().startswith('#'))
    value = values.get('gateway_password', '').strip()
    if len(value) < 8:
        raise RuntimeError('gateway_password must contain at least 8 characters.')
    return value

async def wait_for_public(url, tunnel=None):
    headers = SERVEO_WARNING_HEADER if tunnel == 'serveo' else None
    try:
        await wait_for_login(url, connector=TCPConnector(resolver=TunnelResolver()), headers=headers)
    except asyncio.TimeoutError:
        raise RuntimeError('The public URL did not serve the gateway login page within 45 seconds.') from None

def tunnel_command(tunnel, port):
    if tunnel == 'serveo':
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
    executable = '/opt/homebrew/bin/cloudflared'
    if not Path(executable).exists():
        raise RuntimeError('Install cloudflared: /opt/homebrew/bin/brew install cloudflared')
    return [executable, 'tunnel', '--no-autoupdate', '--no-prechecks', '--protocol', 'http2',
        '--url', f'http://127.0.0.1:{port}']

async def run_tunnel(tunnel, port, ready):
    label = 'Serveo' if tunnel == 'serveo' else 'Cloudflare'
    options = {'start_new_session': True, 'env': {**os.environ, 'SSH_ASKPASS_REQUIRE': 'never'}} if tunnel == 'serveo' else {}
    process = await asyncio.create_subprocess_exec(*tunnel_command(tunnel, port),
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT, **options)
    discovered = asyncio.get_running_loop().create_future()
    exit_reason = None

    async def output():
        nonlocal exit_reason
        async for line in process.stdout:
            if tunnel == 'serveo':
                line = re.sub(rb'\x1b\[[0-9;]*m', b'', line).strip()
                match = SERVEO_URL.fullmatch(line)
                if b'Host key verification failed' in line:
                    exit_reason = 'Serveo SSH host key verification failed. Check the published host key.'
                elif b'Permission denied (' in line or b'registration required' in line.lower():
                    exit_reason = 'Serveo rejected anonymous SSH access. Try --cloudflare for the fallback.'
                elif b'Could not resolve hostname' in line or b'connect to host' in line:
                    exit_reason = 'Could not connect to Serveo over SSH. Try --cloudflare for the fallback.'
            else:
                match = CLOUDFLARE_URL.search(line)
            if match and not discovered.done():
                discovered.set_result(match[1 if tunnel == 'serveo' else 0].decode('ascii'))

    async def mark_ready():
        try:
            url = await asyncio.wait_for(discovered, 25)
        except asyncio.TimeoutError:
            raise RuntimeError(f'{label} did not announce a public URL within 25 seconds.') from None
        await wait_for_public(url, tunnel)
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
        raise RuntimeError(f'{label} tunnel exited. Rerun launch.py to open a new tunnel.')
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

async def operation(runtime, tunnel, verbose=False):
    if tunnel == 'direct':
        try:
            await run_direct(ROOT, runtime, password())
            return
        except TunnelRunnerError as exc:
            if runtime.stop_event.is_set():
                return
            reason = ' '.join(str(exc).split())
            notice = f'Direct mode unavailable ({reason}) Falling back to Serveo.'
            tunnel = 'serveo'
            runtime.publish(tunnel=tunnel, fallback_notice=notice)
            logging.warning('%s', notice)
            if verbose:
                print(notice, flush=True)
    state = await ensure_host(ROOT)
    runtime.publish(host=state, tunnel=tunnel)
    runner = web.AppRunner(create_app(ROOT, password(), tunnel=tunnel), access_log=None, shutdown_timeout=3)
    await runner.setup()
    try:
        await web.TCPSite(runner, '127.0.0.1', GATEWAY_PORT).start()
        if tunnel == 'local':
            runtime.ready(f'http://127.0.0.1:{GATEWAY_PORT}')
            await asyncio.Future()
        await run_tunnel(tunnel, GATEWAY_PORT, runtime.ready)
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
        await runtime.supervise(operation(runtime, tunnel, verbose))
    except Exception as exc:
        error = str(exc); logging.exception('Bridge failed')
    finally:
        if announcement:
            announcement.cancel()
            await asyncio.gather(announcement, return_exceptions=True)
        runtime.finish(error); await runtime.close()
    if error:
        raise RuntimeError(error)

def refresh_direct_url(status):
    if status.get('tunnel') == 'direct' and status.get('url'):
        return {**status, 'url': asyncio.run(current_url(status['url']))}
    return status


def show(status):
    status = refresh_direct_url(status)
    try:
        status = {**status, 'host': asyncio.run(native_status(ROOT))}
    except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError):
        status = {**status, 'host': {'ready': False, 'message': 'Native host unavailable; the browser will retry it.'}}
    print('\nMac Remote Desktop — running', flush=True)
    print('Url: ' + (status.get('url') or 'Getting URL...'), flush=True)
    print('Runs in background. Stop: remote --stop', flush=True)
    print('Automatic stop: ' + status.get('stop_at', '2:45 PM local time'), flush=True)
    host = status.get('host', {})
    if not host.get('ready', True):
        print('\nNot streaming yet: ' + host.get('message', 'Mac permissions required'), flush=True)

def stop_background():
    current = control(ROOT, 'stop')
    if not current:
        print('Not running.', flush=True)
        return
    print('Stopping the bridge...', flush=True)
    # A direct stop can arrive while registration is still in flight.
    timeout = 2 * TUNNELRUNNER_TIMEOUT + 15 if current.get('tunnel') == 'direct' else 30
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        saved = read_state(ROOT)
        if saved.get('instance') == current['instance'] and saved.get('phase') in {'stopped', 'failed'}:
            if saved.get('error'):
                raise RuntimeError(saved['error'])
            print('Stopped.', flush=True)
            return
        time.sleep(.1)
    raise RuntimeError('Cleanup is still pending. Check logs/launch.log before restarting.')

def require_key():
    """Refuse to start without Nick's access key (see docs/ACCESS-KEYS.md)."""
    return access.require_access(ROOT)

def start_background(tunnel=DEFAULT_TUNNEL):
    current = control(ROOT)
    if current:
        if current['phase'] == 'stopping':
            raise RuntimeError('Bridge is still stopping. Wait for cleanup before starting.')
        if current['phase'] == 'starting':
            print('Getting URL...', flush=True)
            current = wait_ready(ROOT, None)
        show(current)
        return
    require_key()
    password()
    print('Mac Remote Desktop\nGetting URL...', flush=True)
    previous = read_state(ROOT).get('instance')
    process = spawn_detached([sys.executable, str(ROOT / 'launch.py'), '--worker', f'--{tunnel}'], ROOT)
    current = wait_ready(ROOT, process, previous_instance=previous)
    show(current)

def menu_status():
    current = control(ROOT)
    if current:
        return refresh_direct_url(current)
    return {'phase': 'stopped', 'error': read_state(ROOT).get('error')}

def main():
    parser = argparse.ArgumentParser(
        description='Mac browser remote desktop. With no arguments, open the menu or print status.')
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--status', action='store_true')
    group.add_argument('--stop', action='store_true')
    group.add_argument('--start', action='store_true',
        help='Start in the background (TunnelRunner first, with Serveo fallback) or show the current URL')
    group.add_argument('--restart', action='store_true',
        help='Stop, wait for cleanup, then start in the selected mode (default: TunnelRunner with Serveo fallback)')
    group.add_argument('--check', action='store_true', help='Passive permission check; never opens a privacy dialog')
    group.add_argument('--foreground', action='store_true')
    group.add_argument('--set-key', nargs='?', const='', default=None, metavar='KEY',
        help='Paste or pass the access key Nick sent you')
    group.add_argument('--check-updates', action='store_true', help='Check GitHub for Mac updates')
    group.add_argument('--upgrade', action='store_true', help='Install the latest Mac version from GitHub')
    parser.add_argument('--worker', action='store_true', help=argparse.SUPPRESS)
    tunnels = parser.add_mutually_exclusive_group()
    tunnels.add_argument('--serveo', dest='tunnel', action='store_const', const='serveo',
        help='Force Serveo for a new session')
    tunnels.add_argument('--local', dest='tunnel', action='store_const', const='local',
        help='Local-only testing without a public tunnel')
    tunnels.add_argument('--cloudflare', dest='tunnel', action='store_const', const='cloudflare',
        help='Force a Cloudflare Quick Tunnel for a new session')
    parser.add_argument('--direct', action='store_true',
        help='Compatibility flag for the default TunnelRunner mode (*.personal.serverregister.link)')
    parser.set_defaults(tunnel=DEFAULT_TUNNEL)
    args = parser.parse_args()
    os.umask(0o077)
    (ROOT / 'logs').mkdir(mode=0o700, exist_ok=True)
    logging.basicConfig(filename=ROOT / 'logs/launch.log', level=logging.INFO,
        format='%(asctime)s %(levelname)s %(message)s')
    if args.check:
        state = asyncio.run(ensure_host(ROOT)); print(json.dumps(state, indent=2))
        return 0 if state.get('ready') else 2
    if args.set_key is not None:
        print(access.prompt_and_save_key(ROOT, text=args.set_key or None)); return 0
    if args.check_updates:
        info = updater.check_updates(ROOT)
        print(f"Mac updates available: {info['behind']}" if info['behind'] else 'Mac version is up to date.')
        return 0
    if args.upgrade:
        print(updater.update(ROOT, running=bool(control(ROOT)))); return 0
    if args.worker or args.foreground:
        require_key()
        if args.foreground:
            print('Mac Remote Desktop — starting. Ctrl+C to stop.', flush=True)
        asyncio.run(worker(args.tunnel, args.foreground)); return 0
    if args.stop:
        stop_background(); return 0
    if args.status:
        current = control(ROOT)
        show(current) if current else print('Not running.')
        return 0
    if args.start:
        start_background(args.tunnel); return 0
    if args.restart:
        stop_background(); start_background(args.tunnel); return 0
    run_menu('Mac Remote Desktop', menu_status, lambda: start_background(args.tunnel), stop_background)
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
