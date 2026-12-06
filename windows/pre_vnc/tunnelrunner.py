"""TunnelRunner CLI integration for a single bridge session."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from pathlib import Path
import secrets
import sys
from urllib.parse import urlsplit

from aiohttp import ClientError, ClientSession, ClientTimeout

from pre_vnc.config import ConfigurationError


class TunnelRunnerUnavailable(ConfigurationError):
    """The TunnelRunner route could not become ready."""


async def _command(script, *args):
    operation = args[0]
    try:
        process = await asyncio.create_subprocess_exec(
            sys.executable, str(script), *args, "--json",
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        raise TunnelRunnerUnavailable(f"could not run TunnelRunner {operation}") from None
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout=80)
    except asyncio.TimeoutError:
        raise TunnelRunnerUnavailable(f"TunnelRunner {operation} timed out") from None
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.communicate()

    try:
        result = json.loads(output)
    except ValueError:
        raise TunnelRunnerUnavailable(f"TunnelRunner {operation} returned invalid JSON") from None
    if process.returncode or not isinstance(result, dict) or "error" in result or result.get("ok") is False:
        raise TunnelRunnerUnavailable(f"TunnelRunner {operation} failed. Check its setup") from None
    return result


def _public_url(route, name, port):
    hostname = f"{name}.personal.serverregister.link"
    try:
        url = route["url"]
        parsed = urlsplit(url)
        external_port = parsed.port
        authority = hostname if external_port in (None, 443) else f"{hostname}:{external_port}"
        if (route["name"] == name and route["port"] == port and external_port != 0
                and parsed.netloc in (authority, f"{hostname}:443")
                and url in (f"https://{parsed.netloc}", f"https://{parsed.netloc}/")):
            return f"https://{authority}"
    except (KeyError, TypeError, ValueError, AttributeError):
        pass
    raise TunnelRunnerUnavailable("TunnelRunner returned an invalid public URL")


async def _verify(url, port):
    async with ClientSession(timeout=ClientTimeout(total=3)) as client:
        try:
            async with client.get(f"http://127.0.0.1:{port}/login", allow_redirects=False) as local:
                expected = await local.read()
                if local.status != 200 or local.content_type != "text/html" or not expected:
                    raise TunnelRunnerUnavailable("the local login page did not respond")
        except (ClientError, OSError, asyncio.TimeoutError):
            raise TunnelRunnerUnavailable("the local login page did not respond") from None
        for attempt in range(4):
            try:
                async with client.get(f"{url}/login", allow_redirects=False) as public:
                    # Bound the public response to the size of the local login page.
                    if (public.status == 200 and public.content_type == "text/html"
                            and await public.content.readexactly(len(expected)) == expected
                            and not await public.content.read(1)):
                        return
            except (ClientError, OSError, EOFError, asyncio.TimeoutError):
                pass
            if attempt < 3:
                await asyncio.sleep(1)
    raise TunnelRunnerUnavailable("could not verify the public login page")


def find_tunnelrunner(project_root):
    """TunnelRunner checkout: $TUNNELRUNNER_HOME, else next to the Remotedesktop folder.

    In the shared mac/ + windows/ repository this app lives in <repo>/windows, so
    the checkout sits next to the repository folder, one level further up."""
    root = Path(project_root)
    candidates = []
    override = os.environ.get("TUNNELRUNNER_HOME")
    if override:
        candidates.append(Path(override))
    candidates.append(root.parent / "TunnelRunner")
    if root.name.casefold() == "windows":
        candidates.append(root.parent.parent / "TunnelRunner")
    for folder in candidates:
        script = folder / "tunnelrunner.py"
        if script.is_file():
            return script
    return None


async def run_tunnelrunner(settings, port, ready):
    script = find_tunnelrunner(settings.project_root)
    if script is None:
        raise TunnelRunnerUnavailable("TunnelRunner checkout was not found next to Remotedesktop")

    name = f"remote-desktop-{secrets.token_hex(8)}"
    startup = asyncio.create_task(_command(script, "up", str(port), "--name", name))
    announced = False
    try:
        # Let an in-flight route creation finish before removing its route.
        route = await asyncio.shield(startup)
        url = _public_url(route, name, port)
        await _verify(url, port)
        ready(url)
        announced = True
        await asyncio.Future()
    finally:
        await asyncio.gather(startup, return_exceptions=True)
        try:
            await _command(script, "down", name)
        except TunnelRunnerUnavailable as exc:
            if announced:
                raise ConfigurationError(f"Could not remove TunnelRunner route {name}. {exc}") from None
            logging.getLogger("tunnel").warning("TunnelRunner cleanup for %s: %s", name, exc)
