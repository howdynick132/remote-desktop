"""TunnelRunner CLI integration for a single bridge session."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from pathlib import Path
import re
import socket
import secrets
import sys
from urllib.parse import urlsplit

from aiohttp import ClientConnectorCertificateError, ClientConnectorError, ClientError, ClientSession, ClientSSLError, ClientTimeout

from pre_vnc.config import ConfigurationError
from pre_vnc.display import atomic_json

PC_ROUTE_PREFIX = "r1-"
PORT_SETTINGS = "config/terminal-settings.json"


class TunnelRunnerUnavailable(ConfigurationError):
    """The TunnelRunner route could not become ready."""


def preferred_port(root):
    try:
        value = json.loads((root / PORT_SETTINGS).read_text(encoding="utf-8"))
        port = value.get("public_port") if isinstance(value, dict) else None
        if type(port) is int and port in (443, 80):
            return port
    except (OSError, ValueError):
        pass
    return 80


def save_public_port(root, port):
    if type(port) is not int or port not in (443, 80):
        raise ValueError("Select public port 443 or 80.")
    path = root / PORT_SETTINGS
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(path, {"public_port": port})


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
            await asyncio.wait_for(process.communicate(), timeout=5)

    try:
        result = json.loads(output)
    except ValueError:
        raise TunnelRunnerUnavailable(f"TunnelRunner {operation} returned invalid JSON") from None
    if process.returncode or not isinstance(result, dict) or "error" in result or result.get("ok") is False:
        error = result.get("error") if isinstance(result, dict) else None
        if operation == "up" and isinstance(error, str):
            conflict = re.fullmatch(r"Port ([0-9]+) is already registered as [a-z0-9-]+\.", error)
            if conflict:
                raise TunnelRunnerUnavailable(
                    f"TunnelRunner already has a route registered for gateway port {conflict[1]}"
                ) from None
        raise TunnelRunnerUnavailable(f"TunnelRunner {operation} failed. Check its setup") from None
    return result


def _public_url(route, name, port, field="url"):
    hostname = f"{name}.personal.serverregister.link"
    try:
        url = route[field]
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


def _network_error(error):
    if isinstance(error, asyncio.TimeoutError):
        return "connection timed out"
    if isinstance(error, ClientConnectorCertificateError):
        return "the TLS certificate was not trusted"
    if isinstance(error, ClientConnectorError) and isinstance(error.os_error, socket.gaierror):
        return "DNS lookup failed"
    if isinstance(error, ClientSSLError):
        return "the TLS handshake failed"
    return "connection failed"


async def _verify(url, port, *, attempts=10, headers=None, public_port=None, listener=None):
    async with ClientSession(timeout=ClientTimeout(total=3), trust_env=False) as client:
        try:
            async with client.get(f"http://127.0.0.1:{port}/login", allow_redirects=False) as local:
                expected = local.headers.get("X-Remote-Desktop-Gateway")
                if local.status != 200 or local.content_type != "text/html" or not expected:
                    raise TunnelRunnerUnavailable("the local gateway did not serve its login page")
        except (ClientError, OSError, asyncio.TimeoutError):
            raise TunnelRunnerUnavailable("the local gateway did not respond") from None
        for attempt in range(attempts):
            try:
                async with client.get(f"{url}/login", headers=headers, allow_redirects=False) as public:
                    if public.status != 200:
                        detail = f"HTTP {public.status} from the public login"
                    elif public.headers.get("X-Remote-Desktop-Gateway") != expected:
                        detail = "the public login answered from a different gateway"
                    elif public.content_type != "text/html":
                        detail = "the gateway did not return an HTML login page"
                    else:
                        return
            except (ClientError, OSError, asyncio.TimeoutError) as error:
                detail = _network_error(error)
            if attempt + 1 < attempts:
                await asyncio.sleep(1)
    hint = ""
    if public_port and listener:
        hint = (f" Check the WAN TCP {public_port} forward to this PC's TCP {listener}, "
                "Windows Firewall, and whether the router supports NAT loopback.")
    raise TunnelRunnerUnavailable(f"HTTPS login verification failed for {url} ({detail}).{hint}")


async def _verified_public_url(route, name, port, preferred=80, *, listener=8444):
    host = urlsplit(_public_url(route, name, port)).hostname
    suffix = "" if preferred == 443 else f":{preferred}"
    url = f"https://{host}{suffix}"
    await _verify(url, port, public_port=preferred, listener=listener)
    return url


def find_tunnelrunner(project_root):
    """TunnelRunner checkout: $TUNNELRUNNER_HOME, else next to the Remotedesktop folder.

    In the shared mac/ + windows/ repository this app lives in <repo>/windows, so
    the checkout sits next to the repository folder, one level further up."""
    root = Path(project_root)
    override = os.environ.get("TUNNELRUNNER_HOME")
    if override:
        candidates = [Path(override)]
    else:
        candidates = [root.parent / "TunnelRunner"]
        if root.name.casefold() == "windows":
            candidates.append(root.parent.parent / "TunnelRunner")
    for folder in candidates:
        script = folder / "tunnelrunner.py"
        if script.is_file():
            return script
    return None


def _route_marker(project_root):
    return project_root / "logs" / "runtime" / "tunnelrunner-route.json"


async def _remove_owned_route(script, name, marker):
    await _command(script, "down", name)
    marker.unlink(missing_ok=True)


async def recover_tunnelrunner_route(project_root):
    """Remove this installation's interrupted route before rebinding its gateway."""
    marker = _route_marker(project_root)
    try:
        name = json.loads(marker.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    except (ValueError, UnicodeError):
        name = None
    if not isinstance(name, str) or not re.fullmatch(r"r1-[0-9a-f]{16}", name):
        marker.unlink(missing_ok=True)
        return

    script = find_tunnelrunner(project_root)
    if script is None:
        # Keep the marker for a later TunnelRunner session. A standalone
        # HTTPS registration can start independently when its port is free.
        return
    await _remove_owned_route(script, name, marker)


async def run_tunnelrunner(settings, port, ready, *, listener=8444):
    script = find_tunnelrunner(settings.project_root)
    if script is None:
        raise TunnelRunnerUnavailable("TunnelRunner checkout was not found next to Remotedesktop")

    name = f"{PC_ROUTE_PREFIX}{secrets.token_hex(8)}"
    marker = _route_marker(settings.project_root)
    marker.parent.mkdir(parents=True, exist_ok=True)
    # Keep ownership across a worker crash, including one during the up command.
    atomic_json(marker, name)
    startup = asyncio.create_task(_command(script, "up", str(port), "--name", name))
    announced = False
    try:
        # Let an in-flight route creation finish before removing its route.
        route = await asyncio.shield(startup)
        if route.get("created") is False:
            raise TunnelRunnerUnavailable("TunnelRunner returned a route owned by another session")
        url = await _verified_public_url(route, name, port, preferred_port(settings.project_root), listener=listener)
        ready(url)
        announced = True
        await asyncio.Future()
    finally:
        (result,) = await asyncio.gather(startup, return_exceptions=True)
        if isinstance(result, dict) and result.get("created") is False:
            marker.unlink(missing_ok=True)
        else:
            try:
                await _remove_owned_route(script, name, marker)
            except TunnelRunnerUnavailable as exc:
                if announced:
                    raise ConfigurationError(f"Could not remove the TunnelRunner route. {exc}") from None
                logging.getLogger("tunnel").warning("TunnelRunner cleanup: %s", exc)
