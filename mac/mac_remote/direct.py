"""Expose the loopback gateway through a session-owned TunnelRunner route."""

import asyncio
import contextlib
import json
import secrets
import shutil
from urllib.parse import urlsplit

from aiohttp import TCPConnector, web

from .gateway import BrowserFiles, create_app
from .native import ensure_host
from .resolver import wait_for_login

TUNNELRUNNER_TIMEOUT = 80  # TunnelRunner enforces its own 75-second deadline.


class TunnelRunnerError(RuntimeError):
    """TunnelRunner could not make the direct URL ready."""


def tunnelrunner_executable():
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
    if process.returncode or 'error' in result:
        raise TunnelRunnerError(f"TunnelRunner {args[0]} failed: {result.get('error', 'check TunnelRunner setup.')}")
    return result


async def current_url(url):
    """Read the advertised URL for an existing direct session without changing its route."""
    executable = tunnelrunner_executable()
    if executable is None:
        return url
    try:
        listing = await asyncio.wait_for(tunnelrunner(executable, 'list'), 2)
        hostname = urlsplit(url).hostname
        for route in listing['tunnels']:
            if urlsplit(route['url']).hostname == hostname:
                return route['url']
    except (TunnelRunnerError, asyncio.TimeoutError, KeyError, TypeError, ValueError):
        pass
    return url


async def wait_for_tls(executable, route):
    if route['tls'] == 'ready':
        return route['url']
    try:
        async with asyncio.timeout(45):
            while True:
                await asyncio.sleep(2)
                status = await tunnelrunner(executable, 'status', route['name'])
                current = status['tunnels'][0]
                if current['tls'] == 'ready':
                    return current['url']
    except asyncio.TimeoutError:
        raise TunnelRunnerError('TunnelRunner TLS is still pending. Check its setup and retry.') from None


async def choose_public_url(configured_url, preferred_port, gateway_id):
    route = urlsplit(configured_url)
    if route.scheme != 'https' or not route.hostname or route.username or route.password:
        raise TunnelRunnerError('TunnelRunner did not provide a valid HTTPS route.')
    suffix = ':80' if preferred_port == 80 else ''
    preferred_url = f'https://{route.hostname}{suffix}'
    for url in dict.fromkeys((preferred_url, configured_url)):
        try:
            await wait_for_login(url, connector=TCPConnector(), expected_gateway=gateway_id, timeout=8)
        except asyncio.TimeoutError:
            continue
        return url
    raise TunnelRunnerError('Neither the preferred port nor the configured route reached this Mac gateway.')


async def run_direct(root, runtime, password, preferred_port=None):
    runtime.publish(tunnel='direct')
    executable = tunnelrunner_executable()
    if executable is None:
        raise TunnelRunnerError('TunnelRunner is not installed. See ~/Projects/TunnelRunner/README.md.')
    try:
        host = await asyncio.wait_for(ensure_host(root), 15)
    except asyncio.TimeoutError:
        raise RuntimeError('Native Mac host did not respond within 15 seconds.') from None
    runtime.publish(host=host)

    browser_files = BrowserFiles(root)
    runtime.reload_web = browser_files.reload
    runtime.publish(live_updates=True)
    gateway_id = secrets.token_hex(24) if preferred_port is not None else None
    runner = web.AppRunner(create_app(root, password, tunnel='direct', browser_files=browser_files,
                                     gateway_id=gateway_id),
                           access_log=None, shutdown_timeout=3)
    await runner.setup()
    route = {}
    try:
        await web.TCPSite(runner, '127.0.0.1', 0).start()
        port = runner.addresses[0][1]
        try:
            await wait_for_login(f'http://127.0.0.1:{port}/', connector=TCPConnector(),
                                 expected_gateway=gateway_id, timeout=5)
        except asyncio.TimeoutError:
            raise RuntimeError('The local gateway did not serve the login page.') from None
        registration = asyncio.create_task(tunnelrunner(executable, 'up', str(port)))
        try:
            route = await asyncio.shield(registration)
        except asyncio.CancelledError:
            # Capture the route even if Stop arrived while the CLI registered it.
            route = await registration
            raise
        if route.get('created') is not True:
            raise TunnelRunnerError(f"TunnelRunner route {route['name']} already belongs to another session.")
        url = await wait_for_tls(executable, route)
        if preferred_port is not None:
            url = await choose_public_url(url, preferred_port, gateway_id)
            runtime.publish(preferred_port=preferred_port)
        runtime.ready(url)
        await asyncio.Future()
    finally:
        try:
            if route.get('created') is True:
                name = route['name']
                try:
                    await tunnelrunner(executable, 'down', name)
                except RuntimeError as error:
                    raise RuntimeError(f'Could not remove TunnelRunner route {name}. {error}') from error
        finally:
            await runner.cleanup()
