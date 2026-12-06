"""Expose the loopback gateway through a session-owned TunnelRunner route."""

import asyncio
import contextlib
import json
import shutil

from aiohttp import TCPConnector, web

from .gateway import create_app
from .native import ensure_host
from .resolver import wait_for_login

TUNNELRUNNER_TIMEOUT = 80  # TunnelRunner enforces its own 75-second deadline.


class TunnelRunnerError(RuntimeError):
    """TunnelRunner could not make the direct URL ready."""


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


async def wait_for_tls(executable, route):
    if route['tls'] == 'ready':
        return
    try:
        async with asyncio.timeout(45):
            while True:
                await asyncio.sleep(2)
                status = await tunnelrunner(executable, 'status', route['name'])
                if status['tunnels'][0]['tls'] == 'ready':
                    return
    except asyncio.TimeoutError:
        raise TunnelRunnerError('TunnelRunner TLS is still pending. Check its setup and retry.') from None


async def run_direct(root, runtime, password):
    runtime.publish(tunnel='direct')
    executable = shutil.which('tunnelrunner') or shutil.which('/opt/homebrew/bin/tunnelrunner')
    if executable is None:
        raise TunnelRunnerError('TunnelRunner is not installed. See ~/Projects/TunnelRunner/README.md.')
    try:
        host = await asyncio.wait_for(ensure_host(root), 15)
    except asyncio.TimeoutError:
        raise RuntimeError('Native Mac host did not respond within 15 seconds.') from None
    runtime.publish(host=host)

    runner = web.AppRunner(create_app(root, password, tunnel='direct'), access_log=None, shutdown_timeout=3)
    await runner.setup()
    route = {}
    try:
        await web.TCPSite(runner, '127.0.0.1', 0).start()
        port = runner.addresses[0][1]
        try:
            await wait_for_login(f'http://127.0.0.1:{port}/', connector=TCPConnector(), timeout=5)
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
        await wait_for_tls(executable, route)
        runtime.ready(route['url'])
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
