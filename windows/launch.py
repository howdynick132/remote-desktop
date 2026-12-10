from __future__ import annotations

import argparse
import asyncio
import base64
import csv
import configparser
import contextlib
import getpass
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import warnings
from pathlib import Path
from urllib.parse import urlsplit

PROJECT_ROOT = Path(__file__).resolve().parent
VENV_PYTHON = PROJECT_ROOT / ".venv" / "Scripts" / "python.exe"
LAUNCH_CHILD = "PREVNC_LAUNCH_CHILD"
UPDATE_COMPLETED = "PREVNC_MENU_UPDATE_COMPLETED"
UPDATE_WARNING = "PREVNC_MENU_UPDATE_WARNING"
HANDOFF_COMMANDS = ([], ["--upgrade"], ["--start"])


def project_version(root):
    return json.loads((root / "project.json").read_text(encoding="utf-8"))["version"]


if __name__ == "__main__" and sys.argv[1:] == ["--version"]:
    print("Remote Desktop " + project_version(PROJECT_ROOT))
    raise SystemExit(0)

if __name__ == "__main__" and sys.argv[1:] == ["--diagnose"]:
    from pre_vnc.video_status import diagnose

    print(diagnose(PROJECT_ROOT), flush=True)
    raise SystemExit(0)


def forward_to_project_python() -> int:
    """Wait for the short-lived CLI while using pinned dependencies.

    Windows execv starts another process but lets the shell's original process
    exit. A waiting parent preserves the SSH/PowerShell foreground lifecycle.
    Both CLI processes share the console; the actual worker is independently
    detached and breaks away from this terminal's process job.
    """
    from pre_vnc.terminal import (
        SHARED_SCREEN, Terminal, clean, dependency_update_screen, interactive_terminal, update_bar,
    )

    if Path(sys.executable).resolve() != VENV_PYTHON.resolve():
        print("[boot] Starting with project Python...", flush=True)

    interactive = not sys.argv[1:] and interactive_terminal()

    def run_cli(*, updated=False, warning=''):
        env = {**os.environ, LAUNCH_CHILD: "1"}
        env.pop(UPDATE_COMPLETED, None)
        env.pop(UPDATE_WARNING, None)
        if updated:
            env[UPDATE_COMPLETED] = "1"
        if warning:
            env[UPDATE_WARNING] = warning
        if interactive:
            env[SHARED_SCREEN] = "1"
        child = subprocess.Popen(
            [str(VENV_PYTHON), str(PROJECT_ROOT / "launch.py"), *sys.argv[1:]],
            env=env,
        )
        while True:
            try:
                return child.wait()
            except KeyboardInterrupt:
                # Let the child finish cleanup or its update handoff.
                continue

    resume_command = [str(VENV_PYTHON), str(PROJECT_ROOT / "launch.py"), "--resume-bridge"]
    child_env = {**os.environ, LAUNCH_CHILD: "1"}
    marker = PROJECT_ROOT / "logs/runtime/restart-after-update.json"
    updated = False
    resume_warning = ''
    diagnostics = []
    # Keep the alternate buffer alive even after the child unloads its native
    # dependencies and before the replacement menu draws its first frame.
    screen = Terminal(owns_screen=True, input_enabled=False) if interactive else contextlib.nullcontext()
    with screen:
        while True:
            result = run_cli(updated=updated, warning=resume_warning)
            resume_warning = ''
            # The child may have replaced updater.py with the newly verified release.
            from pre_vnc import updater
            if result != updater.DEPENDENCY_HANDOFF_EXIT:
                return result
            if updated:
                from importlib import reload
                updater = reload(updater)
            try:
                if interactive:
                    def install_and_resume(*, progress, output):
                        nonlocal resume_warning
                        updater.finish_pending_dependency_install(PROJECT_ROOT, progress=progress, output=output)
                        if marker.is_file():
                            progress(4, 'Restarting the bridge')
                            resumed = subprocess.run(resume_command, env=child_env, stdout=subprocess.DEVNULL,
                                                     stderr=subprocess.PIPE, text=True, errors='replace')
                            if resumed.returncode:
                                resume_warning = clean(resumed.stderr.strip())[:240] or 'Could not restart the bridge.'

                    dependency_update_screen('PC Remote Desktop', install_and_resume,
                                             terminal_factory=lambda: Terminal(owns_screen=False),
                                             report_error=diagnostics.append)
                else:
                    updater.finish_pending_dependency_install(PROJECT_ROOT,
                        progress=lambda step, label: print(update_bar(step, label), flush=True))
                    if marker.is_file():
                        subprocess.run(resume_command, env=child_env)
            except (RuntimeError, OSError) as exc:
                diagnostics.append(f"Update failed: {exc}")
                break
            if sys.argv[1:] and sys.argv[1:] != ["--start"]:
                print(update_bar(4, 'Update complete. Dependencies verified; preferences kept.'), flush=True)
                return 0
            updated = True

    for detail in diagnostics:
        print(detail, file=sys.stderr, flush=True)
    return 1


if (__name__ == "__main__" and os.name == "nt" and VENV_PYTHON.is_file()
        and os.environ.get(LAUNCH_CHILD) != "1"
        and (sys.argv[1:] in HANDOFF_COMMANDS
             or Path(sys.executable).resolve() != VENV_PYTHON.resolve())):
    raise SystemExit(forward_to_project_python())

if __name__ == '__main__':
    from pre_vnc.package_recovery import recover as recover_package
    try:
        if recover_package(PROJECT_ROOT):
            print('Recovered the previous program files after an interrupted update. Preferences were kept.',flush=True)
    except RuntimeError as exc:
        raise SystemExit('Update recovery: '+str(exc)) from None


def resume_pending_dependency_install(root):
    # Use only the stdlib updater here: a failed pip run may have left native
    # application imports temporarily unavailable. Opening remote can repair it.
    from pre_vnc.updater import DependencyUpdateStarted, install_dependencies, install_state
    if not install_state(root).get('pending'):
        return False
    with contextlib.suppress(DependencyUpdateStarted):
        install_dependencies(root)
    return True


if __name__ == '__main__' and sys.argv[1:] in HANDOFF_COMMANDS:
    if resume_pending_dependency_install(PROJECT_ROOT):
        from pre_vnc.updater import DEPENDENCY_HANDOFF_EXIT
        raise SystemExit(DEPENDENCY_HANDOFF_EXIT)

# A bad candidate gateway must not prevent contacting the already-running
# supervisor. Keep the push CLI independent of reloadable application imports.
if __name__ == '__main__' and sys.argv[1:] == ['--update']:
    from pre_vnc.background import push_update
    try:
        push_update(PROJECT_ROOT)
    except (RuntimeError, OSError) as exc:
        raise SystemExit(f'Bridge update failed: {exc}') from exc
    raise SystemExit(0)

try:
    from aiohttp import web
except ImportError:
    if (__name__ != "__main__" or os.name != "nt" or sys.argv[1:] not in HANDOFF_COMMANDS
            or os.environ.get(UPDATE_COMPLETED) == "1"):
        raise
    from pre_vnc.updater import DEPENDENCY_HANDOFF_EXIT, install_state, save_install_state

    save_install_state(PROJECT_ROOT, {**install_state(PROJECT_ROOT), "pending": True})
    raise SystemExit(DEPENDENCY_HANDOFF_EXIT) from None

from pre_vnc.config import ConfigurationError, Settings, load_settings  # noqa: E402
from pre_vnc.gateway import create_app, STREAMING_KEY  # noqa: E402
from pre_vnc.video_status import ISSUES, asset_present, installation_issue, recent_issues  # noqa: E402
from pre_vnc.background import (  # noqa: E402
    BridgeRuntime, control, read_state, spawn_detached, wait_ready,
)
from pre_vnc import access  # noqa: E402
from pre_vnc.terminal import run_menu, update_bar  # noqa: E402
from pre_vnc.direct import DirectUnavailable, ensure_firewall, listen_port, run_direct  # noqa: E402
from pre_vnc.tunnelrunner import (  # noqa: E402
    TunnelRunnerUnavailable, preferred_port, recover_tunnelrunner_route, run_tunnelrunner, save_public_port,
)
from pre_vnc.updater import (  # noqa: E402
    DEPENDENCY_HANDOFF_EXIT, DependencyUpdateStarted, menu_update_available,
    repair_installation, require_dependencies_ready,
)

URL_RE = re.compile(r"https://[-a-z0-9]+\.trycloudflare\.com", re.IGNORECASE)
SERVEO_URL_RE = re.compile(
    rb"Forwarding HTTP traffic from (https://[a-z0-9-]+\.(?:serveousercontent\.com|serveo\.net))"
)
# Published at https://serveo.net/docs/ (Windows PuTTY instructions).
SERVEO_HOST_FINGERPRINT = "GnmVK+70U6GqbupoV+gg7LnHHUsW1IjrK0cLqvDJxIk"
DEFAULT_TUNNEL = "tunnelrunner"
TUNNEL_START_TIMEOUT = 40
SERVICE_NAME = "uvnc_service"
ULTRAVNC_IMAGES = {"winvnc.exe", "uvnc_settings.exe", "setpasswd.exe"}
SINGLE_CLICK_MIGRATOR = PROJECT_ROOT / "scripts" / "remove_single_click_mode.ps1"
LEGACY_TASKS = ("PreVNC-Start", "PreVNC-Cleanup", "PreVNC-Reclaim-6080")


def check_ultravnc(settings: Settings) -> None:
    if not settings.ultravnc_ini.is_file():
        raise ConfigurationError(f"UltraVNC config not found: {settings.ultravnc_ini}. Run scripts/bootstrap.ps1.")
    parser = configparser.ConfigParser()
    parser.read(settings.ultravnc_ini, encoding="utf-8")
    required = {
        ("admin", "LoopbackOnly"): "1", ("admin", "AllowLoopback"): "1",
        ("admin", "SocketConnect"): "1", ("admin", "HTTPConnect"): "0",
        ("admin", "PortNumber"): "5901",
        ("admin", "MSLogonRequired"): "0", ("admin", "NewMSLogon"): "0",
        ("admin", "UseDSMPlugin"): "0", ("poll", "PollFullScreen"): "1",
        ("poll", "OnlyPollOnEvent"): "0", ("poll", "EnableDriver"): "0",
    }
    mismatches = [f"{section}.{key}" for (section, key), value in required.items()
                  if parser.get(section, key, fallback="") != value]
    service_commandline = parser.get("admin", "service_commandline", fallback="").strip()
    if service_commandline not in {"", "-sc_exit"}:
        mismatches.append("admin.service_commandline")
    if mismatches:
        raise ConfigurationError("Unsafe/freeze-prone UltraVNC settings: " + ", ".join(mismatches))
    result = subprocess.run(
        ["sc.exe", "query", SERVICE_NAME],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise ConfigurationError("UltraVNC service is not installed. Run scripts/bootstrap.ps1.")


def _service_state() -> str | None:
    result = subprocess.run(
        ["sc.exe", "query", SERVICE_NAME],
        capture_output=True,
        text=True,
        check=False,
    )
    match = re.search(r"STATE\s+:\s+\d+\s+([A-Z_]+)", result.stdout, re.IGNORECASE)
    return match.group(1).upper() if match else None


def _is_administrator() -> bool:
    if os.name != "nt":
        return False
    import ctypes

    return bool(ctypes.windll.shell32.IsUserAnAdmin())


def migrate_single_click_mode(settings: Settings) -> bool:
    parser = configparser.ConfigParser()
    parser.read(settings.ultravnc_ini, encoding="utf-8")
    if parser.get("admin", "service_commandline", fallback="").strip() != "-sc_exit":
        return False
    # Windows OpenSSH sessions for this administrator account have the full
    # service token, so this migration is silent in the real WOL workflow.
    # A non-admin desktop run remains compatible and is never blocked by the
    # legacy value; the next SSH-admin launch will migrate it.
    if not _is_administrator():
        return False
    if not SINGLE_CLICK_MIGRATOR.is_file():
        raise ConfigurationError(f"Missing migration helper: {SINGLE_CLICK_MIGRATOR}")
    result = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(SINGLE_CLICK_MIGRATOR),
        ],
        capture_output=True,
        text=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
        check=False,
    )
    if result.returncode:
        detail = (result.stderr or result.stdout).strip().splitlines()
        suffix = f" ({detail[-1]})" if detail else ""
        raise ConfigurationError("Could not remove UltraVNC Single-Click mode" + suffix)
    parser.read(settings.ultravnc_ini, encoding="utf-8")
    if parser.get("admin", "service_commandline", fallback="").strip():
        raise ConfigurationError("UltraVNC Single-Click mode remained enabled after migration.")
    return True


def remove_legacy_scheduled_tasks() -> None:
    """Silently remove tasks created by the retired watchdog implementation."""
    if not _is_administrator():
        return
    for task_name in LEGACY_TASKS:
        subprocess.run(
            ["schtasks.exe", "/Delete", "/TN", task_name, "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
            check=False,
        )


def _control_service(action: str) -> None:
    state = _service_state()
    if action == "stop" and state in {None, "STOPPED", "STOP_PENDING"}:
        # STOP_PENDING is already doing the requested work. Waiting for it in
        # stop_ultravnc() produces a useful timeout instead of a misleading
        # service-control error 1061.
        return
    if action == "start" and state in {"RUNNING", "START_PENDING"}:
        return
    result = subprocess.run(
        ["sc.exe", action, SERVICE_NAME],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode == 0:
        return
    error = f"{result.stdout}\n{result.stderr}".lower()
    harmless = action == "start" and "1056" in error
    harmless = harmless or (action == "stop" and "1062" in error)
    if harmless:
        return
    suffix = " Use the normal Windows SSH session." if "access is denied" in error or "failed 5" in error else ""
    raise ConfigurationError(f"Could not {action} the UltraVNC service.{suffix}")


def _ultravnc_pids() -> set[int]:
    result = subprocess.run(
        ["tasklist.exe", "/FO", "CSV", "/NH"],
        capture_output=True,
        text=True,
        check=False,
    )
    pids: set[int] = set()
    for row in csv.reader(result.stdout.splitlines()):
        if len(row) < 2 or row[0].lower() not in ULTRAVNC_IMAGES:
            continue
        with contextlib.suppress(ValueError):
            pids.add(int(row[1].replace(",", "")))
    return pids


def _terminate_ultravnc_processes() -> None:
    for pid in sorted(_ultravnc_pids()):
        subprocess.run(
            ["taskkill.exe", "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )


def stop_ultravnc() -> None:
    _control_service("stop")
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        stopped = _service_state() in {None, "STOPPED"}
        if stopped:
            # Old -sc_exit desktop children can outlive the service while
            # blocked in their restart prompt. An administrator SSH launch can
            # remove them silently; after migration the prompt path no longer
            # exists and ordinary service stops exit without this fallback.
            _terminate_ultravnc_processes()
        no_processes = not _ultravnc_pids()
        no_listener = not _pids_using_tcp_port(5901)
        if stopped and no_processes and no_listener:
            return
        time.sleep(0.1)
    raise ConfigurationError(
        "UltraVNC did not stop completely. Reboot Windows once to clear the old "
        "Single-Click service instance."
    )


def start_ultravnc(settings: Settings) -> None:
    stop_ultravnc()
    _control_service("start")
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if _service_state() == "RUNNING" and _pids_using_tcp_port(settings.vnc_port):
            return
        time.sleep(0.1)
    raise ConfigurationError("UltraVNC did not start listening on loopback port 5901.")


def _pids_using_tcp_port(port: int) -> set[int]:
    result = subprocess.run(
        ["netstat.exe", "-ano", "-p", "tcp"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise ConfigurationError("Could not inspect TCP ports with netstat.")

    pids: set[int] = set()
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) < 5 or fields[0].upper() != "TCP":
            continue
        _, separator, local_port = fields[1].rpartition(":")
        if not separator or local_port != str(port):
            continue
        # Closed connections can remain in netstat as TIME_WAIT / PID 0.
        # They are not running processes and must not block a fresh gateway.
        if fields[3].upper() == "TIME_WAIT":
            continue
        with contextlib.suppress(ValueError):
            pid = int(fields[-1])
            if pid > 0:
                pids.add(pid)
    return pids


def reclaim_port(port: int, *, timeout: float = 5) -> None:
    """Force-close actual port owners before binding, including delayed exits."""
    deadline = time.monotonic() + timeout
    attempted: set[int] = set()
    remaining = _pids_using_tcp_port(port) - {os.getpid()}
    while remaining:
        for pid in sorted(remaining - attempted):
            attempted.add(pid)
            with contextlib.suppress(subprocess.TimeoutExpired):
                subprocess.run(
                    ["taskkill.exe", "/PID", str(pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                    timeout=5,
                )
        remaining = _pids_using_tcp_port(port) - {os.getpid()}
        if not remaining:
            return
        if time.monotonic() >= deadline:
            break
        time.sleep(0.1)

    if remaining:
        joined = ", ".join(str(pid) for pid in sorted(remaining))
        raise ConfigurationError(
            f"Could not free port {port}; still used by PID(s): {joined}. "
            "Run launch.py from the normal Windows SSH session or an administrator PowerShell."
        )


async def _stream_tunnel(process: asyncio.subprocess.Process) -> str:
    assert process.stdout is not None
    url = None
    registered = False
    while True:
        line = await process.stdout.readline()
        if not line:
            code = await asyncio.wait_for(process.wait(), timeout=2)
            status = "closed" if code == 0 else f"failed (exit {code})"
            stage = "registering a connection" if url else "providing a URL"
            raise ConfigurationError(f"Cloudflare {status} before {stage}. See logs/launch.log for details.")
        text = line.decode(errors="replace").strip()
        logging.getLogger("tunnel").info(text)
        match = URL_RE.search(text)
        if match:
            url = match.group(0)
        if "Registered tunnel connection" in text:
            registered = True
        if url and registered:
            return url


async def _stop_tunnel(process):
    if process is None or process.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        process.terminate()
    try:
        await asyncio.wait_for(process.wait(), timeout=5)
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        await process.wait()


async def _discard_tunnel_output(process: asyncio.subprocess.Process) -> None:
    assert process.stdout is not None
    while line := await process.stdout.readline():
        logging.getLogger("tunnel").info(line.decode(errors="replace").strip())


def _pinned_serveo_key(output, host):
    """Return the known_hosts line for Serveo's ed25519 key, only if it matches the pinned fingerprint."""
    for line in output.splitlines():
        fields = line.split()
        if len(fields) != 3 or fields[:2] != [host, b"ssh-ed25519"]:
            continue
        try:
            key = base64.b64decode(fields[2], validate=True)
        except ValueError:
            continue
        fingerprint = base64.b64encode(hashlib.sha256(key).digest()).decode("ascii").rstrip("=")
        if fingerprint == SERVEO_HOST_FINGERPRINT:
            return b" ".join(fields) + b"\n"
    return None


async def _serveo_host_key(keyscan, ssh_port):
    host = b"serveo.net" if ssh_port == 22 else f"[serveo.net]:{ssh_port}".encode("ascii")
    process = await asyncio.create_subprocess_exec(
        keyscan, "-T", "5", "-p", str(ssh_port), "-t", "ed25519", "serveo.net",
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout=8)
    except asyncio.TimeoutError:
        raise ConfigurationError("Serveo SSH host key lookup timed out.") from None
    finally:
        await _stop_tunnel(process)
    key = _pinned_serveo_key(output, host)
    if key is None:
        # Serveo closes connections from ssh-keyscan. A real ssh handshake still reveals
        # the host key. The probe sends no credentials; the key is trusted only if it
        # matches the pinned fingerprint.
        key = await _serveo_host_key_via_ssh(ssh_port, host)
    if key is None:
        raise ConfigurationError("Serveo SSH host key could not be verified.")
    return key


async def _serveo_host_key_via_ssh(ssh_port, host):
    ssh = shutil.which("ssh")
    if not ssh:
        return None
    with tempfile.TemporaryDirectory(prefix="remote-serveo-probe-") as directory:
        probe = Path(directory) / "known_hosts"
        process = await asyncio.create_subprocess_exec(
            ssh, "-F", "none", "-nT", "-p", str(ssh_port), "-oBatchMode=yes", "-oConnectTimeout=8",
            "-oStrictHostKeyChecking=no", f'-oUserKnownHostsFile="{probe.as_posix()}"',
            "-oGlobalKnownHostsFile=none", "-oHashKnownHosts=no", "-oHostKeyAlgorithms=ssh-ed25519",
            "-oPreferredAuthentications=none", "-l", "remote-desktop-probe", "--", "serveo.net", "true",
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            await asyncio.wait_for(process.wait(), timeout=12)
        except asyncio.TimeoutError:
            return None
        finally:
            await _stop_tunnel(process)
        try:
            return _pinned_serveo_key(probe.read_bytes(), host)
        except OSError:
            return None


async def _stream_serveo(process):
    async for line in process.stdout:
        match = SERVEO_URL_RE.fullmatch(re.sub(rb"\x1b\[[0-9;]*m", b"", line).strip())
        if match:
            return match[1].decode("ascii")
    raise ConfigurationError("Serveo closed before providing a URL. Check SSH access to serveo.net.")


async def run_serveo(port, ready):
    ssh = shutil.which("ssh")
    keyscan = shutil.which("ssh-keyscan")
    if not ssh or not keyscan:
        raise ConfigurationError("Serveo requires Windows OpenSSH Client (ssh and ssh-keyscan).")
    ssh_port = 22
    try:
        key = await _serveo_host_key(keyscan, ssh_port)
    except ConfigurationError:
        # Serveo also accepts SSH on 443 for networks that block port 22.
        ssh_port = 443
        key = await _serveo_host_key(keyscan, ssh_port)
    with tempfile.TemporaryDirectory(prefix="remote-serveo-") as directory:
        known_hosts = Path(directory) / "known_hosts"
        known_hosts.write_bytes(key)
        process = await asyncio.create_subprocess_exec(
            ssh, "-F", "none", "-nT", "-p", str(ssh_port), "-oConnectTimeout=8", "-oExitOnForwardFailure=yes",
            "-oServerAliveInterval=15", "-oServerAliveCountMax=3",
            "-oStrictHostKeyChecking=yes", f'-oUserKnownHostsFile="{known_hosts.as_posix()}"',
            "-oGlobalKnownHostsFile=none", "-oHostKeyAlgorithms=ssh-ed25519",
            "-oPreferredAuthentications=keyboard-interactive", "-oNumberOfPasswordPrompts=1",
            "-l", "remote-desktop-" + secrets.token_hex(6),
            "-R", f"80:127.0.0.1:{port}", "--", "serveo.net", "--https-only",
            env={**os.environ, "SSH_ASKPASS_REQUIRE": "never"},
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            try:
                url = await asyncio.wait_for(_stream_serveo(process), timeout=TUNNEL_START_TIMEOUT)
            except asyncio.TimeoutError:
                raise ConfigurationError("Serveo did not provide a URL before the SSH deadline.") from None
            if process.returncode is not None:
                raise ConfigurationError("Serveo disconnected before the bridge became ready.")
            ready(url, process.pid)
            async for _ in process.stdout:
                pass
            raise ConfigurationError(f"Serveo disconnected (exit {await process.wait()}).")
        finally:
            await _stop_tunnel(process)


def find_cloudflared(root: Path) -> str:
    candidates = [
        root / "vendor" / "tools" / "cloudflared.exe",
        shutil.which("cloudflared"),
        r"C:\Program Files (x86)\cloudflared\cloudflared.exe",
        r"C:\Program Files\cloudflared\cloudflared.exe",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return str(candidate)
    raise ConfigurationError("cloudflared was not found. Run setup.cmd to install dependencies.")


async def run(settings: Settings, runtime=None, controller=None, tunnel=DEFAULT_TUNNEL) -> None:
    manager = None
    runner = None
    process: asyncio.subprocess.Process | None = None
    discard_task: asyncio.Task[None] | None = None
    tunnel_config = None
    try:
        # A saved TunnelRunner route can be restored as soon as its port listens,
        # even when this start selects a different tunnel provider.
        await recover_tunnelrunner_route(settings.project_root)
        if runtime is not None and controller is None:
            from pre_vnc.live_update import GatewayManager
            manager = GatewayManager(settings, runtime)
            await manager.start()
            runtime.update_handler = manager.update
            port = manager.port
        else:
            app = create_app(settings) if controller is None else create_app(settings, controller)
            runner = web.AppRunner(app, access_log=None)
            await runner.setup()
            site = web.TCPSite(runner, settings.host, settings.port)
            await site.start()
            port = settings.port or runner.addresses[0][1]
        print(f"[ready] Gateway listening on {settings.host}:{port}", flush=True)
        controller = runner.app[STREAMING_KEY] if runner else None
        if manager or controller.enabled:
            print("[ready] Fast desktop: automatic 1080p60 after Windows login. Host Hz is preserved.", flush=True)
        print("Getting URL...", flush=True)
        firewall_error = ensure_firewall(listen_port())
        if firewall_error:
            print(firewall_error, flush=True)


        def ready(url, pid=None):
            if manager:
                manager.public_authority = urlsplit(url).netloc
            if runtime:
                runtime.publish(tunnel=tunnel, tunnel_pid=pid)
                runtime.ready(url)
            print(f"Url: {url}", flush=True)
            print("Use remote --stop to stop." if runtime else "Press Ctrl+C to stop.", flush=True)

        if tunnel == DEFAULT_TUNNEL:
            try:
                await run_tunnelrunner(settings, port, ready)
                return
            except TunnelRunnerUnavailable as exc:
                if "was not found" in str(exc):
                    try:
                        await run_direct(settings, port, ready)
                        return
                    except DirectUnavailable as direct_exc:
                        # Serveo is opt-in only: never switch to it silently.
                        raise ConfigurationError(
                            f"Direct access could not start: {direct_exc}"
                        ) from None
                raise ConfigurationError(
                    f"TunnelRunner is unavailable ({exc}). Fix that, or run: remote --start --serveo"
                ) from None
        if tunnel == "serveo":
            await run_serveo(port, ready)
            return

        if tunnel != "cloudflare":
            raise ConfigurationError("Unknown tunnel provider.")
        cloudflared = find_cloudflared(settings.project_root)
        # Do not load a named tunnel's config/token from the Windows profile.
        # Quick Tunnel startup is intentionally separate from other installs.
        tunnel_config = tempfile.TemporaryDirectory(prefix="remote-quick-tunnel-")
        config_path = Path(tunnel_config.name) / "config.yml"
        config_path.write_text("{}\n", encoding="ascii")
        tunnel_env = {k: v for k, v in os.environ.items() if not k.upper().startswith("TUNNEL_")}
        for attempt in range(2):
            process = await asyncio.create_subprocess_exec(
                cloudflared, "tunnel", "--config", str(config_path),
                "--url", f"http://{settings.host}:{port}", "--no-autoupdate",
                "--metrics", "127.0.0.1:0", "--protocol", "http2", env=tunnel_env,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            )
            try:
                url = await asyncio.wait_for(_stream_tunnel(process), timeout=TUNNEL_START_TIMEOUT)
                if process.returncode is not None:
                    raise ConfigurationError("Cloudflare disconnected before the bridge became ready. See logs/launch.log.")
                break
            except (asyncio.TimeoutError, ConfigurationError) as exc:
                await _stop_tunnel(process)
                if attempt:
                    if isinstance(exc, asyncio.TimeoutError):
                        raise ConfigurationError(
                            "Cloudflare did not register a connection after two attempts. "
                            "Check Internet access and logs/launch.log; the bridge was stopped."
                        ) from exc
                    raise ConfigurationError(f"{exc} Retried once; the bridge was stopped.") from exc
                logging.getLogger("tunnel").warning("Quick Tunnel attempt did not become ready; retrying once")
                await asyncio.sleep(1)
        discard_task = asyncio.create_task(_discard_tunnel_output(process))
        ready(url, getattr(process, "pid", None))
        code = await process.wait()
        status = "closed unexpectedly" if code == 0 else f"failed (exit {code})"
        raise ConfigurationError(f"Cloudflare {status} after startup. Select Start for a new URL; see logs/launch.log.")
    finally:
        try:
            await _stop_tunnel(process)
        finally:
            try:
                if tunnel_config is not None:
                    tunnel_config.cleanup()
                if discard_task is not None:
                    discard_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await discard_task
            finally:
                if runtime and runtime.update_task and not runtime.update_task.done():
                    runtime.update_task.cancel()
                    await asyncio.gather(runtime.update_task, return_exceptions=True)
                if manager:
                    await manager.close()
                if runner:
                    await runner.cleanup()


def configure_logging(root):
    log_dir = root / "logs"
    log_dir.mkdir(exist_ok=True)
    handler = RotatingFileHandler(log_dir / "launch.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=[handler])


async def worker_main(root: Path, skip_ultravnc=False, tunnel=DEFAULT_TUNNEL) -> None:
    require_dependencies_ready(root)
    runtime = BridgeRuntime(root)
    if not await runtime.open():
        return  # A simultaneous launch won the retained cross-process lock.
    configure_logging(root)
    service_started = False
    error = None
    try:
        settings = load_settings(root)

        def initialize():
            nonlocal service_started
            # Do not replace an existing foreground bridge during migration.
            if legacy_status(root, settings.port):
                raise ConfigurationError("A foreground bridge is already running; stop it once before relaunching.")
            if not skip_ultravnc:
                remove_legacy_scheduled_tasks()
                migrate_single_click_mode(settings)
                check_ultravnc(settings)
            reclaim_port(settings.port)
            if not skip_ultravnc:
                service_started = True
                start_ultravnc(settings)

        async def operate():
            # A thread cannot be cancelled midway through service startup.
            # Finish it before teardown so it cannot start VNC after cleanup.
            preparation = asyncio.create_task(asyncio.to_thread(initialize))
            try:
                await asyncio.shield(preparation)
            except asyncio.CancelledError:
                await preparation
                raise
            await run(settings, runtime=runtime, tunnel=tunnel)

        await runtime.supervise(operate())
    except asyncio.CancelledError:
        runtime.request_stop("Foreground worker interrupted")
        raise
    except Exception as exc:
        error = str(exc) or type(exc).__name__
        logging.exception("Background bridge failed")
    finally:
        try:
            if service_started:
                try:
                    await asyncio.to_thread(stop_ultravnc)
                except Exception as exc:
                    error = f"Pre-VNC cleanup failed: {exc}"
                    logging.exception("Login capture cleanup failed")
            runtime.finish(error)
        finally:
            await runtime.close()
    if error:
        raise ConfigurationError(error)


def legacy_status(root: Path, port=6080):
    """Report the pre-upgrade foreground instance without killing/restarting it."""
    try:
        expected = (root / "web" / "login.html").read_text(encoding="utf-8").replace("{{ERROR}}", "")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/login", timeout=1) as response:
            body = response.read(65536).decode("utf-8")
        if body != expected:
            return None
        # A matching login page proves only that a legacy gateway is present.
        # Old logs may refer to an expired tunnel or a different installation.
        return {"phase": "legacy", "url": None}
    except (OSError, ValueError):
        return None


def show_status(status, already=False):
    phase = status["phase"]
    if phase in {"running", "legacy"}:
        print("Already running." if already else "Running in background.", flush=True)
        print(f"Url: {status.get('url') or 'See the original terminal'}", flush=True)
    else:
        print(f"Bridge is {phase}.", flush=True)
    if phase == "legacy":
        print("This is the old foreground instance. Stop it once with Ctrl+C, then relaunch to enable background mode and the daily cutoff.", flush=True)
    elif status.get("stop_at") and phase in {"running", "starting"}:
        print(f"Automatic shutdown: {status['stop_at'].replace('T', ' ')} (PC local time).", flush=True)
        print("Use remote --stop to stop earlier.", flush=True)
    if status.get("error"):
        print("Error: " + status["error"], flush=True)


def stop_background(root: Path, *, output=None):
    status = control(root, "stop")
    if not status:
        if legacy_status(root):
            raise ConfigurationError("The old foreground bridge must be stopped once in its original terminal with Ctrl+C.")
        if output is None:
            print("Bridge is not running.", flush=True)
        return
    if output is None:
        print("Stopping the bridge and restoring displays...", flush=True)
    deadline = time.monotonic() + 190
    while time.monotonic() < deadline:
        latest = read_state(root)
        if latest.get("instance") == status["instance"] and latest.get("phase") in {"stopped", "failed"}:
            if latest.get("error"):
                raise ConfigurationError(latest["error"])
            if output is None:
                print("Stopped. Tunnel, gateway, login capture and video lease are closed.", flush=True)
            return
        time.sleep(0.2)
    raise ConfigurationError("Cleanup is still pending. Check logs/background.log and logs/launch.log.")


def require_key(root: Path):
    """Refuse to start without Nick's access key (see docs/ACCESS-KEYS.md)."""
    try:
        return access.require_access(root)
    except access.AccessError as exc:
        raise ConfigurationError(str(exc)) from None


def set_password(root: Path, reader=None) -> str:
    """Set the VNC password, which is also the remote desktop login.

    UltraVNC stores it outside this folder (C:\\ProgramData\\UltraVNC), so a
    wiped and re-cloned folder keeps it. Needs an administrator CMD window."""
    from pre_vnc.config import write_service_password
    current = control(root) or legacy_status(root)
    if current and current.get("phase") in {"running", "starting", "stopping", "legacy"}:
        raise ConfigurationError("Stop the bridge first (remote --stop). The new password applies at the next start.")
    if reader is None:
        if not sys.stdin.isatty():
            raise ConfigurationError("Use an interactive terminal to enter your password privately.")
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            try:
                first = getpass.getpass("New VNC password (exactly 8 characters, hidden): ")
                second = getpass.getpass("Confirm the password: ")
            except getpass.GetPassWarning:
                raise ConfigurationError("This terminal could not hide password input.") from None
    else:
        first, second = reader()
    if first != second:
        raise ConfigurationError("The passwords did not match. Nothing changed.")
    if len(first) != 8 or not first.isascii() or not first.isprintable():
        raise ConfigurationError("Use exactly 8 printable characters (VNC passwords are 8 characters). Nothing changed.")
    try:
        write_service_password(first)
    except PermissionError:
        raise ConfigurationError(
            "Changing the VNC password needs an administrator CMD window: right-click Command Prompt, "
            "choose Run as administrator, then run remote --set-password again. Nothing changed.") from None
    note = " config\\private.txt is no longer used; you can delete it." if (root / "config/private.txt").exists() else ""
    return "Saved. The VNC password and the remote desktop login are now the new password." + note


def start_background(root: Path, skip_ultravnc=False, tunnel=DEFAULT_TUNNEL, *, output=None):
    def fallback(notice):
        if output is None:
            print(notice, flush=True)
        else:
            output(notice)

    status = control(root) or legacy_status(root)
    if status:
        if status['phase'] == 'starting':
            if output is None:
                print('Getting URL...', flush=True)
            status = wait_ready(root, None, on_fallback=fallback)
        if status['phase'] == 'stopping':
            raise ConfigurationError('Bridge is still stopping. Wait for cleanup before starting.')
        if output is None:
            show_status(status, already=True)
        return
    require_key(root)
    require_dependencies_ready(root)
    if output is None:
        repair_installation(root)
        print('Starting bridge in background. Getting URL...', flush=True)
    else:
        repair_installation(root, output=output)
        output('Waiting for the tunnel')
    previous = read_state(root).get('instance')
    command = [str(VENV_PYTHON), str(root / 'launch.py'), '--worker']
    if skip_ultravnc:
        command.append('--skip-ultravnc-preflight')
    if tunnel != DEFAULT_TUNNEL:
        command.append(f'--{tunnel}')
    child = spawn_detached(command, root)
    status = wait_ready(root, child, previous, on_fallback=fallback)
    if output is None:
        show_status(status)


def menu_status(root):
    current = control(root) or legacy_status(root)
    if current:
        return current
    error = read_state(root).get('error')
    return {'phase': 'failed' if error else 'stopped', 'error': error}


def update_background(root: Path, *, output=None):
    from pre_vnc.background import push_update
    try:
        push_update(root, request=control, output=output)
    except RuntimeError as exc:
        raise ConfigurationError(str(exc)) from exc


RESTART_MARKER = "logs/runtime/restart-after-update.json"


def resume_bridge(root: Path, skip_ultravnc=False, tunnel=DEFAULT_TUNNEL, **display) -> bool:
    """Start the bridge again after an update stopped it. Idempotent."""
    marker = root / RESTART_MARKER
    if not marker.is_file():
        return False
    marker.unlink(missing_ok=True)
    start_background(root, skip_ultravnc, tunnel, **display)
    return True


def repository_update(root: Path, check_only=False, *, progress=None, output=None,
                      skip_ultravnc=False, tunnel=DEFAULT_TUNNEL):
    from pre_vnc.updater import RestartRequired, check_updates, update
    if check_only:
        result = check_updates(root)
        if result.get('kind')=='release':
            return f"Installed: {result['installed']}; latest release: {result['version']}. " + ('Update available.' if result['behind'] else 'Up to date.')
        return f"GitHub: {result['behind']} update commit(s) available; {result['ahead']} local commit(s)."
    current = control(root) or legacy_status(root) or {}
    if current.get('phase') == 'stopping':
        raise ConfigurationError('Wait for bridge cleanup to finish before updating.')
    if current.get('phase') in {'running','starting','legacy'} and not current.get('live_updates'):
        raise ConfigurationError('Stop this older bridge before updating; it cannot safely apply live updates.')
    active = current.get('phase') in {'running','starting'}
    display = {'output': output} if output is not None else {}
    try:
        return update(root, active=active,
                      apply_live=lambda: update_background(root, **display), progress=progress, **display)
    except RestartRequired:
        pass
    # The release changes files a running bridge is using. Stop it, install,
    # then start it again so the user never has to do this by hand.
    marker = root / RESTART_MARKER
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text('{"restart": true}\n')
    try:
        stop_background(root, **display)
        message = update(root, active=False, apply_live=None, progress=progress, **display)
    except DependencyUpdateStarted:
        # The launcher finishes the dependency step, then resumes the bridge.
        raise
    except BaseException:
        resume_bridge(root, skip_ultravnc, tunnel, **display)
        raise
    resume_bridge(root, skip_ultravnc, tunnel, **display)
    return message + (' The bridge was restarted (new URL).' if output is None else ' Bridge restarted.')


def main() -> None:
    parser = argparse.ArgumentParser(description="Remote Desktop menu (daily stop: 2:45 PM local). Opening the menu does not start access.")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--check", action="store_true", help="validate only; no changes")
    modes.add_argument("--status", action="store_true", help="show status/URL without starting")
    modes.add_argument("--diagnose", action="store_true", help="show shareable video diagnostics without starting")
    modes.add_argument("--stop", action="store_true", help="stop capture/tunnel and restore displays")
    modes.add_argument("--start", action="store_true", help="start in background without opening the menu")
    modes.add_argument("--restart", action="store_true", help="stop, wait for cleanup, then start a fresh tunnel")
    modes.add_argument("--update", action="store_true", help="push application changes without changing the tunnel URL")
    modes.add_argument("--upgrade", action="store_true", help="update from GitHub main or install the latest signed release")
    modes.add_argument("--check-updates", action="store_true", help="check GitHub without changing application files")
    modes.add_argument("--foreground", action="store_true", help="debug: run the worker in this terminal")
    modes.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    modes.add_argument("--set-key", nargs="?", const="", default=None, metavar="KEY",
                       help="paste or pass the access key Nick sent you")
    modes.add_argument("--set-password", action="store_true",
                       help="change the VNC / remote desktop password (administrator CMD)")
    modes.add_argument("--ensure-firewall", action="store_true", help=argparse.SUPPRESS)
    modes.add_argument("--resume-bridge", action="store_true", help=argparse.SUPPRESS)
    providers = parser.add_mutually_exclusive_group()
    providers.add_argument("--direct", dest="tunnel", action="store_const", const=DEFAULT_TUNNEL,
                           help="use TunnelRunner, or a direct HTTPS URL on port 8444 (default; never falls back to Serveo)")
    providers.add_argument("--serveo", dest="tunnel", action="store_const", const="serveo",
                           help="use Serveo over SSH (opt-in only; never used automatically)")
    providers.add_argument("--cloudflare", dest="tunnel", action="store_const", const="cloudflare",
                           help="use a Cloudflare Quick Tunnel")
    parser.set_defaults(tunnel=DEFAULT_TUNNEL)
    parser.add_argument("--skip-ultravnc-preflight", action="store_true", help="test-only: skip service lifecycle")
    args = parser.parse_args()
    root = PROJECT_ROOT
    try:
        if args.ensure_firewall:
            error = ensure_firewall(listen_port())
            if error:
                raise SystemExit(error)
            print("Windows Firewall is ready.", flush=True)
        elif args.check:
            check_ultravnc(load_settings(root))
            print("[ok] Configuration checks passed. No services or tunnel started.", flush=True)
        elif args.set_password:
            print(set_password(root), flush=True)
        elif args.set_key is not None:
            try:
                print(access.prompt_and_save_key(root, text=args.set_key or None), flush=True)
            except access.AccessError as exc:
                raise ConfigurationError(str(exc)) from None
        elif args.worker or args.foreground:
            if args.foreground:
                require_key(root)
                require_dependencies_ready(root)
                repair_installation(root)
            asyncio.run(worker_main(root, args.skip_ultravnc_preflight, args.tunnel))
        elif args.stop:
            stop_background(root)
        elif args.start:
            start_background(root, args.skip_ultravnc_preflight, args.tunnel)
        elif args.restart:
            stop_background(root)
            start_background(root, args.skip_ultravnc_preflight, args.tunnel)
        elif args.update:
            update_background(root)
        elif args.resume_bridge:
            resume_bridge(root, args.skip_ultravnc_preflight, args.tunnel)
        elif args.check_updates:
            print(repository_update(root, check_only=True), flush=True)
        elif args.upgrade:
            def progress(step, label, *, transfer=None):
                # Avoid a line per download chunk in log-oriented command mode.
                if transfer is None or transfer[0] == 0:
                    print(update_bar(step, label), flush=True)
            print(update_bar(4, repository_update(
                root, progress=progress, skip_ultravnc=args.skip_ultravnc_preflight,
                tunnel=args.tunnel)), flush=True)
        elif args.status:
            status = control(root) or legacy_status(root)
            show_status(status) if status else print('Bridge is not running.', flush=True)
            issue = installation_issue(root)
            if issue:
                print("Video: " + ISSUES[issue], flush=True)
            if not asset_present(root, "noVNC"):
                print("Video: " + ISSUES["vnc_assets"], flush=True)
            for error in recent_issues(root, limit=2):
                print("Recent video error: " + error, flush=True)
        else:
            message = ''
            if os.environ.pop(UPDATE_COMPLETED, None) == '1':
                message = 'Update complete. Dependencies verified.'
            run_menu('PC Remote Desktop', lambda: menu_status(root),
                     lambda *, output: start_background(
                         root, args.skip_ultravnc_preflight, args.tunnel, output=output),
                     lambda *, output: stop_background(root, output=output), message=message,
                     initial_error=os.environ.pop(UPDATE_WARNING, None),
                     settings=(lambda: preferred_port(root), lambda port: save_public_port(root, port),
                               lambda: set_password(root), lambda: project_version(root)),
                     update_check=lambda: menu_update_available(root),
                     update=lambda progress, *, output: repository_update(
                         root, progress=progress, output=output, skip_ultravnc=args.skip_ultravnc_preflight,
                         tunnel=args.tunnel))
    except DependencyUpdateStarted:
        raise SystemExit(DEPENDENCY_HANDOFF_EXIT) from None
    except KeyboardInterrupt:
        print("\nTerminal interrupted. Use launch.py --status to check the background bridge, or --stop to stop it.", flush=True)
    except (ConfigurationError, RuntimeError, OSError) as exc:
        raise SystemExit(f"Bridge failed: {exc}") from exc


if __name__ == "__main__":
    main()
