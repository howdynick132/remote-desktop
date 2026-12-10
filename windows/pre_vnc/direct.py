"""Direct HTTPS for standalone Windows installs with per-owner DNS."""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import shutil
import socket
import subprocess
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

from pre_vnc import access
from pre_vnc.acme_dns import PRODUCTION, AcmeClient, AcmeError, cert_is_fresh
from pre_vnc.config import ConfigurationError
from pre_vnc.name_service import DEFAULT_URL, NameClient, NameServiceError
from pre_vnc.processes import OwnedJob
from pre_vnc.tunnelrunner import _verify, preferred_port

PARENT = "personal.serverregister.link"
LISTEN_PORT = 8444
FIREWALL_RULE = "Remote Desktop inbound 8444"


class DirectUnavailable(ConfigurationError):
    """The standalone direct HTTPS path could not be opened."""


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


def firewall_rule_name(port: int) -> str:
    return FIREWALL_RULE if int(port) == LISTEN_PORT else f"{FIREWALL_RULE} {int(port)}"


def firewall_rule_exists(port: int) -> bool:
    name = firewall_rule_name(port)
    try:
        existing = subprocess.run(
            ["netsh", "advfirewall", "firewall", "show", "rule", f"name={name}"],
            capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return existing.returncode == 0 and "Rule Name" in (existing.stdout or "")


def is_current_process_admin() -> bool:
    if os.name != "nt":
        return False
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError, ValueError):
        return False


def add_firewall_rule_args(port: int) -> list[str]:
    return [
        "advfirewall", "firewall", "add", "rule",
        f"name={firewall_rule_name(port)}", "dir=in", "action=allow",
        "protocol=TCP", f"localport={int(port)}", "profile=any",
    ]


def _ps_single_quoted(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def elevate_add_firewall_rule_command(port: int) -> list[str]:
    """PowerShell that shows one UAC prompt, adds the rule, then exits."""
    args = ", ".join(_ps_single_quoted(part) for part in add_firewall_rule_args(port))
    script = (
        "try {"
        f" Start-Process -FilePath netsh -ArgumentList @({args})"
        " -Verb RunAs -Wait -WindowStyle Hidden;"
        " exit 0 "
        "} catch {"
        " if ($_.Exception.Message -match 'cancel') { exit 1223 };"
        " exit 1 "
        "}"
    )
    return [
        "powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
        "-Command", script,
    ]


CANCELLED_FIREWALL = (
    "The firewall rule was not added. The URL may not be reachable. "
    "Run Start again and click Yes."
)


def ensure_firewall(port: int, *, elevate: bool = True, runner=subprocess.run, admin=None, output=print) -> str | None:
    """Add an inbound allow rule. Returns an error string if it could not be added.

    If the rule already exists, this is a no-op and never prompts. If this
    process is already elevated, the rule is added with netsh and there is no
    UAC prompt. Otherwise a single UAC prompt is shown; on Yes the helper
    adds the rule and exits, and Start continues in this window.
    """
    if firewall_rule_exists(port):
        return None
    command = ["netsh", *add_firewall_rule_args(port)]
    try:
        added = runner(command, capture_output=True, text=True, timeout=15)
        if added.returncode == 0 or firewall_rule_exists(port):
            return None
        unelevated_error = (added.stderr or added.stdout or "Windows Firewall rule was not added.").strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        unelevated_error = str(exc)
    already_admin = is_current_process_admin() if admin is None else admin
    if not elevate or already_admin:
        return unelevated_error
    output("Windows needs permission to allow connections on this PC. Click Yes if asked.")
    try:
        elevated = runner(
            elevate_add_firewall_rule_command(port),
            capture_output=True, text=True, timeout=180,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return str(exc)
    if firewall_rule_exists(port):
        return None
    if elevated.returncode == 1223 or "cancel" in (elevated.stderr or elevated.stdout or "").lower():
        return CANCELLED_FIREWALL
    detail = (elevated.stderr or elevated.stdout or unelevated_error or "Windows Firewall rule was not added.").strip()
    return detail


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


def prepare_https(settings, listener):
    key = access.read_key(settings.project_root)
    if not key:
        raise DirectUnavailable("Missing access key.")
    client = NameClient(name_service_url(), key)
    try:
        holder = client.register()
        client.set_a(public_ipv4())
    except NameServiceError:
        raise DirectUnavailable("Could not register this installation's DNS name. Check the access key and name service.") from None
    holder_id = holder["id"]
    folder = state_dir() / holder_id
    folder.mkdir(parents=True, exist_ok=True)
    cert, key_path = issue_or_reuse_cert(holder_id, client, folder)
    firewall_error = ensure_firewall(listener, elevate=False)
    return holder_id, cert, key_path, firewall_error


async def run_direct(settings, gateway_port, ready, *, listen=None):
    listener = listen if listen is not None else listen_port()
    public_port = preferred_port(settings.project_root)
    holder_id, cert, key_path, firewall_error = await asyncio.to_thread(prepare_https, settings, listener)
    host = f"{secrets.token_hex(6)}.{holder_id}.{PARENT}"
    url = f"https://{host}" if public_port == 443 else f"https://{host}:{public_port}"
    caddy = find_caddy(settings.project_root)
    with tempfile.TemporaryDirectory(prefix="remote-direct-") as directory:
        config = write_caddy_config(Path(directory), holder_id, listener, gateway_port, cert, key_path)
        job = OwnedJob()
        process = None
        try:
            process = subprocess.Popen(
                [str(caddy), "run", "--config", str(config)], stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            job.add(process)
            await asyncio.sleep(0.4)
            if process.poll() is not None:
                raise DirectUnavailable(f"The local HTTPS listener on TCP {listener} could not start (exit {process.returncode}). Check whether that port is in use.")
            try:
                await _verify(url, gateway_port, public_port=public_port, listener=listener)
            except ConfigurationError as error:
                if firewall_error:
                    raise DirectUnavailable(f"{error} The Windows Firewall rule could not be confirmed.") from None
                raise
            ready(url, process.pid)
            while process.poll() is None:
                await asyncio.sleep(0.5)
            raise DirectUnavailable(f"The HTTPS listener stopped (exit {process.returncode}).")
        finally:
            job.close()
            if process is not None and process.poll() is None:
                try:
                    process.terminate()
                except ProcessLookupError:
                    pass
                await asyncio.to_thread(process.wait, 5)
