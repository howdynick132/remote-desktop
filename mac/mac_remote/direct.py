"""Expose the loopback gateway through a session-owned TunnelRunner route."""

import asyncio
import contextlib
import json
import logging
import os
import re
import secrets
import shutil

from aiohttp import TCPConnector, web

from .display import atomic_json
from .gateway import BrowserFiles, create_app
from .native import ensure_host
from .resolver import wait_for_login
from .routing import read_pair, registered

TUNNELRUNNER_TIMEOUT = 80  # TunnelRunner enforces its own 75-second deadline.
HEALTH_CHECK_INTERVAL = 15
FAILED_HEALTH_CHECKS = 3


class TunnelRunnerError(RuntimeError):
    """TunnelRunner could not make the direct URL ready."""


class _PublicRouteLost(TunnelRunnerError):
    pass


def tunnelrunner_executable():
    if home := os.environ.get('TUNNELRUNNER_HOME'):
        return shutil.which(os.path.join(home, 'tunnelrunner.py'))
    return shutil.which('tunnelrunner') or shutil.which('/opt/homebrew/bin/tunnelrunner')


async def tunnelrunner(executable, *args):
    try:
        process = await asyncio.create_subprocess_exec(executable, *args, '--json',
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)
    except OSError as exc:
        raise TunnelRunnerError(f'Could not run TunnelRunner {args[0]}: {exc}') from exc
    try:
        output, _ = await asyncio.wait_for(process.communicate(), TUNNELRUNNER_TIMEOUT)
    except asyncio.TimeoutError:
        raise TunnelRunnerError(f'TunnelRunner {args[0]} timed out.') from None
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await asyncio.wait_for(process.communicate(), 5)

    try:
        result = json.loads(output)
        if not isinstance(result, dict):
            raise ValueError
    except ValueError:
        raise TunnelRunnerError(f'TunnelRunner {args[0]} returned invalid JSON.') from None
    if process.returncode or 'error' in result or result.get('ok') is False:
        error = str(result.get('error', '')).lower()
        reason = next((message for match, message in (
            ('dns', 'check DNS and the TunnelRunner DNS configuration'),
            ('already', 'the gateway port or route name is already registered'),
            ('in use', 'the route name is already registered'),
            ('listener', 'the local HTTPS listener is unavailable'),
            ('proxy', 'the local HTTPS proxy failed'),
        ) if match in error), 'check the local TunnelRunner setup')
        raise TunnelRunnerError(f'TunnelRunner {args[0]} failed: {reason}.')
    return result


DOMAIN = 'personal.serverregister.link'
ROUTE_NAME = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?')


def saved_route(root, previous):
    marker = root / 'logs/runtime/tunnelrunner-route.json'
    try:
        name = json.loads(marker.read_text(encoding='utf-8'))
    except (FileNotFoundError, ValueError, UnicodeError):
        name = None
    if isinstance(name, str) and ROUTE_NAME.fullmatch(name) and not name.isdecimal():
        return marker, name
    # Adopt the previous Mac URL once, including sessions from before the
    # marker existed. A stopped legacy worker still records the URL it owned.
    if previous.get('tunnel') == 'direct':
        match = re.fullmatch(r'https://([a-z0-9-]+)\.personal\.serverregister\.link(?::(?:443|80))?',
                             previous.get('url') or '')
        if match and ROUTE_NAME.fullmatch(match[1]) and not match[1].isdecimal():
            return marker, match[1]
    return marker, f'rd-{secrets.token_hex(8)}'


async def choose_public_url(name, preferred_port, gateway_id):
    suffix = ':80' if preferred_port == 80 else ''
    url = f'https://{name}.{DOMAIN}{suffix}'
    try:
        await wait_for_login(url, connector=TCPConnector(), expected_gateway=gateway_id, timeout=35)
    except TimeoutError as error:
        raise TunnelRunnerError(
            f'HTTPS login verification failed for {url} ({error}). '
            f'Check the WAN TCP {preferred_port} forward to this Mac, TLS, and NAT loopback.') from None
    return url


async def verify_route(verify, name, preferred_port, gateway_id, routed):
    if routed and preferred_port != 443:
        try:
            return await asyncio.wait_for(verify(name, 443, gateway_id), 6)
        except (TunnelRunnerError, TimeoutError):
            pass
    return await verify(name, preferred_port, gateway_id)


async def _monitor_public_route(url, gateway_id):
    failures = 0
    while True:
        await asyncio.sleep(HEALTH_CHECK_INTERVAL)
        try:
            await wait_for_login(url, connector=TCPConnector(), expected_gateway=gateway_id, timeout=3)
        except TimeoutError as error:
            failures += 1
            if failures >= FAILED_HEALTH_CHECKS:
                raise _PublicRouteLost(f'The running TunnelRunner route stopped responding. {error}.') from None
        else:
            failures = 0


async def _run_tunnelrunner_route(executable, runtime, marker, name, port, preferred_port, gateway_id):
    for attempt in range(2):
        registration = asyncio.create_task(tunnelrunner(executable, 'up', str(port), '--name', name))
        try:
            route = await asyncio.shield(registration)
            if route.get('created') is False:
                raise TunnelRunnerError('TunnelRunner returned a route owned by another session.')
            if route.get('created') is not True or route.get('name') != name or route.get('port') != port:
                raise TunnelRunnerError('TunnelRunner did not register this Mac gateway.')
            pair = read_pair(marker.parents[2])
            listener = None
            if pair:
                try:
                    listener = (await tunnelrunner(executable, 'list')).get('https_port')
                except TunnelRunnerError:
                    pass
            async with registered(pair, name, listener, gateway_id) as routed:
                url = await verify_route(choose_public_url, name, preferred_port, gateway_id, routed)
                runtime.ready(url)
                return await _monitor_public_route(url, gateway_id)
        except _PublicRouteLost as error:
            runtime.publish(phase='starting', url=None)
            if attempt:
                raise
            logging.getLogger(__name__).warning('%s Attempting to restore the route.', error)
        finally:
            (result,) = await asyncio.gather(registration, return_exceptions=True)
            if isinstance(result, dict) and result.get('created') is False:
                marker.unlink(missing_ok=True)
            else:
                await tunnelrunner(executable, 'down', name)


async def run_direct(root, runtime, password, preferred_port=443):
    runtime.publish(tunnel='direct', preferred_port=preferred_port)
    executable = tunnelrunner_executable()
    if executable:
        portable_receipt = root / 'logs/runtime/portable-caddy.pid.json'
        if portable_receipt.is_file():
            from .public_https import recover_listener
            await recover_listener(portable_receipt.with_name('portable-caddy.json'), portable_receipt)
        marker, name = saved_route(root, runtime.previous_state)
        # Reclaim this installation's interrupted route before opening the gateway.
        if marker.is_file():
            await tunnelrunner(executable, 'down', name)
        atomic_json(marker, name)
    try:
        host = await asyncio.wait_for(ensure_host(root), 15)
    except asyncio.TimeoutError:
        raise RuntimeError('Native Mac host did not respond within 15 seconds.') from None
    runtime.publish(host=host)

    browser_files = BrowserFiles(root)
    runtime.reload_web = browser_files.reload
    runtime.publish(live_updates=True)
    gateway_id = secrets.token_hex(24)
    runner = web.AppRunner(create_app(root, password, tunnel='direct', browser_files=browser_files,
                                     gateway_id=gateway_id), access_log=None, shutdown_timeout=3)
    await runner.setup()
    try:
        await web.TCPSite(runner, '127.0.0.1', 0).start()
        port = runner.addresses[0][1]
        try:
            await wait_for_login(f'http://127.0.0.1:{port}', connector=TCPConnector(),
                                 expected_gateway=gateway_id, timeout=5)
        except TimeoutError:
            raise RuntimeError('The local gateway did not serve its login page.') from None
        if executable is None:
            from .public_https import serve
            await serve(root, port, preferred_port, gateway_id, runtime.ready, choose_public_url)
            return
        await _run_tunnelrunner_route(executable, runtime, marker, name, port, preferred_port, gateway_id)
    finally:
        await runner.cleanup()
