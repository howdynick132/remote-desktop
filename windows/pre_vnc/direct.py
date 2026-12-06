"""Direct friend tunnels: local wildcard TLS on port 8444 and a name-service DNS zone."""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import shutil
import socket
import ssl
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from pre_vnc import access, upnp_map
from pre_vnc.acme_dns import PRODUCTION, AcmeClient, AcmeError, cert_is_fresh
from pre_vnc.config import ConfigurationError
from pre_vnc.name_service import DEFAULT_URL, NameClient, NameServiceError

PARENT = "personal.serverregister.link"
LISTEN_PORT = 8444
FIREWALL_RULE = "Remote Desktop inbound 8444"


class DirectUnavailable(ConfigurationError):
    """The direct path could not be offered; the launcher may fall back to Serveo."""


def state_dir() -> Path:
    override = os.environ.get("REMOTE_DESKTOP_DIRECT_STATE")
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "RemoteDesktop" / "direct"


def listen_port() -> int:
    return int(os.environ.get("REMOTE_DESKTOP_DIRECT_PORT", LISTEN_PORT))


def name_service_url() -> str:
    return os.environ.get("REMOTE_DESKTOP_NAME_SERVICE", DEFAULT_URL)


def public_ipv4() -> str:
    try:
        with urllib.request.urlopen("https://api.ipify.org", timeout=8) as response:
            value = response.read().decode("ascii").strip()
    except (OSError, urllib.error.URLError) as exc:
        raise DirectUnavailable(f"Could not determine this PC's public IP ({exc}).") from None
    parts = value.split(".")
    if len(parts) != 4 or any(not p.isdigit() or int(p) > 255 for p in parts):
        raise DirectUnavailable("The public IP lookup did not return an IPv4 address.")
    return value


def lan_ipv4() -> str | None:
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("1.1.1.1", 80))
        address = probe.getsockname()[0]
        return None if address.startswith("127.") else address
    except OSError:
        return None
    finally:
        probe.close()


def find_caddy(project_root: Path) -> Path:
    candidates = [
        project_root / "vendor" / "tools" / "caddy.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "RemoteDesktop" / "caddy.exe",
        Path(shutil.which("caddy") or ""),
    ]
    for path in candidates:
        if path and path.is_file():
            return path
    raise DirectUnavailable("Caddy is not installed. Run setup again to download it.")


def ensure_firewall(port: int) -> str | None:
    """Add an inbound allow rule. Returns an error string if it could not be added."""
    name = FIREWALL_RULE if port == LISTEN_PORT else f"{FIREWALL_RULE} {port}"
    try:
        existing = subprocess.run(
            ["netsh", "advfirewall", "firewall", "show", "rule", f"name={name}"],
            capture_output=True, text=True, timeout=15,
        )
        if existing.returncode == 0 and "Rule Name" in (existing.stdout or ""):
            return None
        added = subprocess.run(
            [
                "netsh", "advfirewall", "firewall", "add", "rule",
                f"name={name}", "dir=in", "action=allow", "protocol=TCP",
                f"localport={port}", "profile=any",
            ],
            capture_output=True, text=True, timeout=15,
        )
        if added.returncode != 0:
            return (added.stderr or added.stdout or "Windows Firewall rule was not added.").strip()
        return None
    except (OSError, subprocess.TimeoutExpired) as exc:
        return str(exc)


def manual_forward_message(port: int, lan: str | None = None) -> str:
    lan = lan or lan_ipv4() or "<this PC's LAN IP>"
    return (
        f"Forward TCP {port} to {lan}:{port} on your router and reserve {lan} for this PC "
        "(DHCP reservation) so the forward keeps working, or turn on UPnP in the router. "
        "Then run the start command again. To use Serveo instead, run: remote --start --serveo"
    )


def not_reachable_message(port: int, detail: str, mapping: dict | None, firewall_error: str | None) -> str:
    lan = (mapping or {}).get("lan") or lan_ipv4()
    text = f"Port {port} is not reachable from the internet ({detail}). {manual_forward_message(port, lan)}"
    if mapping is not None and not mapping.get("ok"):
        text += f" (UPnP could not map it: {mapping.get('reason')})"
    if firewall_error:
        text += f" Windows Firewall rule problem: {firewall_error}"
    return text


def write_caddy_config(directory: Path, holder_id: str, port: int, gateway_port: int, cert: Path, key: Path) -> Path:
    config = {
        "admin": {"disabled": True},
        "apps": {
            "http": {
                "https_port": port,
                "servers": {
                    "direct": {
                        "listen": [f":{port}"],
                        "automatic_https": {"disable": True},
                        # Without a connection policy Caddy serves plain HTTP on this port.
                        "tls_connection_policies": [{}],
                        "routes": [
                            {
                                "match": [{"host": [f"*.{holder_id}.{PARENT}"]}],
                                "handle": [
                                    {
                                        "handler": "reverse_proxy",
                                        "upstreams": [{"dial": f"127.0.0.1:{gateway_port}"}],
                                        "flush_interval": -1,
                                    }
                                ],
                            }
                        ],
                    }
                },
            },
            "tls": {
                "certificates": {
                    "load_files": [{"certificate": str(cert), "key": str(key)}],
                }
            },
        },
    }
    path = directory / "caddy.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


def _self_check(url: str, timeout=12) -> None:
    context = ssl.create_default_context()
    request = urllib.request.Request(url, method="GET", headers={"user-agent": "remote-desktop-self-check"})
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
            body = response.read(8000)
            if response.status >= 500:
                raise DirectUnavailable(f"The public URL returned HTTP {response.status}.")
            if not body:
                raise DirectUnavailable("The public URL returned an empty response.")
    except DirectUnavailable:
        raise
    except ssl.SSLCertVerificationError as exc:
        raise DirectUnavailable(f"The public certificate is not trusted ({exc}).") from None
    except (OSError, urllib.error.URLError) as exc:
        raise DirectUnavailable(f"The public URL did not respond ({exc}).") from None


async def _reachable(url: str, attempts: int, delay: float, timeout: float = 6) -> tuple[bool, str]:
    """True if the public URL answers over valid HTTPS (retried to let DNS and mappings land)."""
    detail = "no answer"
    for index in range(attempts):
        try:
            await asyncio.to_thread(_self_check, url, timeout)
            return True, ""
        except DirectUnavailable as exc:
            detail = str(exc)
        if index + 1 < attempts:
            await asyncio.sleep(delay)
    return False, detail


def issue_or_reuse_cert(holder_id: str, client: NameClient, folder: Path) -> tuple[Path, Path]:
    cert = folder / "cert.pem"
    key = folder / "key.pem"
    if cert_is_fresh(cert) and key.exists():
        return cert, key
    directory = os.environ.get("REMOTE_DESKTOP_ACME_DIRECTORY", PRODUCTION)
    account = folder / "account.pem"
    try:
        AcmeClient(directory).load_or_create_account(account).issue_wildcard(holder_id, client, key, cert)
    except AcmeError as exc:
        raise DirectUnavailable(f"Could not get a Let's Encrypt certificate ({exc}).") from None
    return cert, key


async def run_direct(settings, gateway_port, ready, *, listen=None):
    key = access.read_key(settings.project_root)
    if not key:
        raise DirectUnavailable("Missing access key.")
    port = listen if listen is not None else listen_port()
    client = NameClient(name_service_url(), key)
    try:
        holder = client.register()
    except NameServiceError as exc:
        raise DirectUnavailable(str(exc)) from None
    holder_id = holder["id"]
    folder = state_dir() / holder_id
    folder.mkdir(parents=True, exist_ok=True)
    try:
        address = public_ipv4()
        client.set_a(address)
    except NameServiceError as exc:
        raise DirectUnavailable(str(exc)) from None
    cert, key_path = issue_or_reuse_cert(holder_id, client, folder)
    firewall_error = ensure_firewall(port)
    label = secrets.token_hex(6)
    host = f"{label}.{holder_id}.{PARENT}"
    url = f"https://{host}:{port}"
    caddy = find_caddy(settings.project_root)
    work = Path(tempfile.mkdtemp(prefix="remote-direct-"))
    config = write_caddy_config(work, holder_id, port, gateway_port, cert, key_path)
    process = await asyncio.create_subprocess_exec(
        str(caddy), "run", "--config", str(config),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        await asyncio.sleep(0.4)
        if process.returncode is not None:
            output = b""
            if process.stdout:
                output = await process.stdout.read(2000)
            raise DirectUnavailable(
                "The HTTPS listener failed to start"
                + (f" ({output.decode('utf-8', 'replace').strip()})" if output else ".")
            )
        mapping = None
        reachable, detail = await _reachable(url + "/login", attempts=3, delay=2)
        if not reachable:
            print(f"Port {port} isn't forwarded, trying UPnP...", flush=True)
            mapping = await asyncio.to_thread(upnp_map.add_mapping, port)
            if mapping.get("ok"):
                print("UPnP mapped the port. Checking again...", flush=True)
            reachable, detail = await _reachable(url + "/login", attempts=5, delay=2)
        if not reachable:
            raise DirectUnavailable(not_reachable_message(port, detail, mapping, firewall_error))
        ready(url, process.pid)
        if process.stdout:
            async for _ in process.stdout:
                pass
        raise DirectUnavailable(f"The HTTPS listener stopped (exit {await process.wait()}).")
    finally:
        if process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=5)
            except asyncio.TimeoutError:
                process.kill()
        shutil.rmtree(work, ignore_errors=True)
