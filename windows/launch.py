from __future__ import annotations

import argparse
import asyncio
import base64
import csv
import configparser
import contextlib
import getpass
import hashlib
import importlib
import json
import logging
from dataclasses import replace
from logging.handlers import RotatingFileHandler
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import warnings
from pathlib import Path
from urllib.parse import urlsplit

PROJECT_ROOT = Path(__file__).resolve().parent
VENV_PYTHON = PROJECT_ROOT / ".venv" / "Scripts" / "python.exe"
LAUNCH_CHILD = "PREVNC_LAUNCH_CHILD"
UPDATE_COMPLETED = "PREVNC_MENU_UPDATE_COMPLETED"
UPDATE_WARNING = "PREVNC_MENU_UPDATE_WARNING"
def dependency_handoff_allowed(arguments):
    return not arguments or any(arg in {"--upgrade", "--start", "--restart"} for arg in arguments)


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
                return child.wait(timeout=None if interactive or sys.argv[1:] == ["--foreground"] else 1200)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
                raise RuntimeError("Remote Desktop did not finish the command before its deadline.") from None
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
                                                     stderr=subprocess.PIPE, text=True, errors='replace', timeout=285)
                            if resumed.returncode:
                                resume_warning = clean(resumed.stderr.strip())[:240] or 'Could not restart the bridge.'

                    dependency_update_screen('PC Remote Desktop', install_and_resume,
                                             terminal_factory=lambda: Terminal(owns_screen=False),
                                             report_error=diagnostics.append)
                else:
                    updater.finish_pending_dependency_install(PROJECT_ROOT,
                        progress=lambda step, label: print(update_bar(step, label), flush=True))
                    if marker.is_file():
                        if subprocess.run(resume_command, env=child_env, timeout=285).returncode:
                            raise RuntimeError(f'Installed Windows {project_version(PROJECT_ROOT)}. The bridge could not restart.')
            except (RuntimeError, OSError) as exc:
                diagnostics.append(f"Update failed: {exc}")
                break
            if sys.argv[1:] and not {"--start", "--restart"}.intersection(sys.argv[1:]):
                print(update_bar(4, f'Installed Windows {project_version(PROJECT_ROOT)}. Dependencies verified.'), flush=True)
                return 0
            updated = True

    for detail in diagnostics:
        print(detail, file=sys.stderr, flush=True)
    return 1


if (__name__ == "__main__" and os.name == "nt" and VENV_PYTHON.is_file()
        and os.environ.get(LAUNCH_CHILD) != "1"
        and (dependency_handoff_allowed(sys.argv[1:])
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


if __name__ == '__main__' and dependency_handoff_allowed(sys.argv[1:]):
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
    importlib.import_module("Crypto.Cipher.DES")
    importlib.import_module("cryptography.x509")
except ImportError:
    if (__name__ != "__main__" or os.name != "nt" or not dependency_handoff_allowed(sys.argv[1:])
            or os.environ.get(UPDATE_COMPLETED) == "1"):
        raise
    from pre_vnc.updater import DEPENDENCY_HANDOFF_EXIT, install_state, save_install_state

    save_install_state(PROJECT_ROOT, {**install_state(PROJECT_ROOT), "pending": True})
    raise SystemExit(DEPENDENCY_HANDOFF_EXIT) from None

from pre_vnc.config import ConfigurationError, Settings, load_settings  # noqa: E402
from pre_vnc.gateway import create_app  # noqa: E402
from pre_vnc.video_status import ISSUES, asset_present, installation_issue, recent_issues  # noqa: E402
from pre_vnc.background import (  # noqa: E402
    BridgeRuntime, control, read_state, spawn_detached, wait_ready, worker_released,
)
from pre_vnc import access  # noqa: E402
from pre_vnc.terminal import run_menu, update_bar  # noqa: E402
from pre_vnc.direct import ensure_firewall, listen_port, run_direct  # noqa: E402
from pre_vnc.tunnelrunner import (  # noqa: E402
    _verify, find_tunnelrunner, preferred_port, recover_tunnelrunner_route,
    run_tunnelrunner, save_public_port,
)
from pre_vnc.updater import (  # noqa: E402
    DEPENDENCY_HANDOFF_EXIT, DependencyUpdateStarted, menu_update_available,
    install_state, require_dependencies_ready, save_install_state,
)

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
        timeout=10,
    )
    if result.returncode:
        raise ConfigurationError("UltraVNC service is not installed. Run scripts/bootstrap.ps1.")


def _service_state() -> str | None:
    result = subprocess.run(
        ["sc.exe", "query", SERVICE_NAME],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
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
        timeout=10,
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
            timeout=10,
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
        timeout=10,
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
        timeout=10,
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
            timeout=10,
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
        timeout=5,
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
            await _verify(url, port, headers={"serveo-skip-browser-warning": "true"})
            ready(url, process.pid)
            async for _ in process.stdout:
                pass
            raise ConfigurationError(f"Serveo disconnected (exit {await process.wait()}).")
        finally:
            await _stop_tunnel(process)


async def run(settings: Settings, runtime=None, controller=None, tunnel=DEFAULT_TUNNEL) -> None:
    manager = runner = None
    try:
        await recover_tunnelrunner_route(settings.project_root)
        if runtime is not None and controller is None:
            from pre_vnc.live_update import GatewayManager
            # A stale listener cannot claim the next gateway's port or session.
            manager = GatewayManager(replace(settings, port=0), runtime)
            await manager.start()
            runtime.update_handler = manager.update
            port = manager.port
        else:
            app = create_app(settings) if controller is None else create_app(settings, controller)
            runner = web.AppRunner(app, access_log=None)
            await runner.setup()
            await web.TCPSite(runner, settings.host, settings.port).start()
            port = runner.addresses[0][1]
        print(f"[ready] Gateway listening on {settings.host}:{port}", flush=True)
        print("Getting URL...", flush=True)

        def ready(url, pid=None):
            if manager:
                manager.public_authority = urlsplit(url).netloc
            if runtime:
                runtime.publish(tunnel=tunnel, tunnel_pid=pid)
                runtime.ready(url)
            print(f"Url: {url}", flush=True)
            print("Use remote --stop to stop." if runtime else "Press Ctrl+C to stop.", flush=True)

        if tunnel == "serveo":
            await run_serveo(port, ready)
            return
        if tunnel != DEFAULT_TUNNEL:
            raise ConfigurationError("Unknown tunnel provider. Use TunnelRunner or explicit --serveo.")

        # Choose the configured local HTTPS path before starting it.
        listener = listen_port()
        if find_tunnelrunner(settings.project_root) is not None:
            firewall_error = ensure_firewall(listener, elevate=False)
            if firewall_error:
                logging.getLogger("tunnel").warning("%s", firewall_error)

            def route_lost(error):
                if runtime:
                    runtime.publish(phase="starting", url=None)
                else:
                    print(str(error), flush=True)

            await run_tunnelrunner(settings, port, ready, listener=listener, on_lost=route_lost)
        else:
            await run_direct(settings, port, ready)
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
    runtime = BridgeRuntime(root)
    if not await runtime.open():
        return  # A simultaneous launch won the retained cross-process lock.
    configure_logging(root)
    service_started = False
    error = None
    try:
        require_dependencies_ready(root)
        runtime.publish(tunnel=tunnel)
        settings = load_settings(root)

        def initialize():
            nonlocal service_started
            if not skip_ultravnc:
                remove_legacy_scheduled_tasks()
                migrate_single_click_mode(settings)
                check_ultravnc(settings)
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


def show_status(status, already=False):
    phase = status["phase"]
    if phase == "running" and status.get("url"):
        print("Already running." if already else "Running in background.", flush=True)
        print(f"Url: {status['url']}", flush=True)
    else:
        print(f"Bridge is {phase}.", flush=True)
    if status.get("stop_at") and phase in {"running", "starting"}:
        print(f"Automatic shutdown: {status['stop_at'].replace('T', ' ')} (PC local time).", flush=True)
        print("Use remote --stop to stop earlier.", flush=True)
    if status.get("error"):
        print("Error: " + status["error"], flush=True)


def stop_background(root: Path, *, output=None):
    status = control(root, "stop")
    if not status:
        if output is None:
            print("Bridge is not running.", flush=True)
        return
    if output is None:
        print("Stopping the bridge and restoring displays...", flush=True)
    deadline = time.monotonic() + 190
    while time.monotonic() < deadline:
        latest = read_state(root)
        if latest.get("instance") == status["instance"] and latest.get("phase") in {"stopped", "failed"} and worker_released(root):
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
    current = control(root)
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


def repair_missing_components(root):
    if os.name != "nt":
        return
    state = install_state(root)
    if not state.get("digest"):
        return  # Initial installation owns system services and installers.
    issue = installation_issue(root)
    missing_video = issue in {"sunshine_missing", "moonlight_missing", "display_helper",
                              "stream_runtime", "stream_secrets"}
    missing_viewer = not asset_present(root, "noVNC")
    missing_caddy = (find_tunnelrunner(root) is None
                     and not (root / "vendor/tools/caddy.exe").is_file()
                     and not shutil.which("caddy"))
    if missing_video or missing_viewer or missing_caddy:
        if os.environ.get(UPDATE_COMPLETED) == "1":
            raise ConfigurationError("A required Remote Desktop component is still missing after repair.")
        save_install_state(root, {**state, "pending": True})
        raise DependencyUpdateStarted()


def start_background(root: Path, skip_ultravnc=False, tunnel=DEFAULT_TUNNEL, *, output=None):
    status = control(root)
    if status and status["phase"] == "running" and status.get("url"):
        if output is None:
            show_status(status, already=True)
        return status
    if status and status["phase"] == "starting":
        status = wait_ready(root, None, previous_instance=status["instance"])
        if output is None:
            show_status(status, already=True)
        return status
    if status and status["phase"] in {"stopping", "running"}:
        stop_background(root, output=output)
    require_key(root)
    require_dependencies_ready(root)
    if not skip_ultravnc:
        repair_missing_components(root)
    if output is None:
        print('Starting bridge in background. Getting URL...', flush=True)
    else:
        output('Waiting for the tunnel')
    previous = read_state(root).get('instance')
    command = [str(VENV_PYTHON), str(root / 'launch.py'), '--worker']
    if skip_ultravnc:
        command.append('--skip-ultravnc-preflight')
    if tunnel != DEFAULT_TUNNEL:
        command.append(f'--{tunnel}')
    child = spawn_detached(command, root)
    status = wait_ready(root, child, previous)
    if output is None:
        show_status(status)
    return status


def menu_status(root):
    current = control(root)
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
    try:
        previous = json.loads(marker.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    if previous.get("tunnel") in {DEFAULT_TUNNEL, "serveo"}:
        tunnel = previous["tunnel"]
    start_background(root, skip_ultravnc, tunnel, **display)
    marker.unlink(missing_ok=True)
    return True


def repository_update(root: Path, check_only=False, *, progress=None, output=None,
                      skip_ultravnc=False, tunnel=DEFAULT_TUNNEL):
    from pre_vnc.updater import RestartRequired, check_updates, refresh_registered_command, update
    if check_only:
        result = check_updates(root)
        if result.get('kind')=='release':
            return f"Installed: {result['installed']}; latest release: {result['version']}. " + ('Update available.' if result['behind'] else 'Up to date.')
        return f"GitHub: {result['behind']} update commit(s) available; {result['ahead']} local commit(s)."
    current = control(root) or {}
    if current.get('phase') == 'stopping':
        raise ConfigurationError('Wait for bridge cleanup to finish before updating.')
    active = current.get('phase') in {'running','starting'}
    display = {'output': output} if output is not None else {}
    try:
        message = update(root, active=active, progress=progress, **display)
        refresh_registered_command(root, output=output)
        if resume_bridge(root, skip_ultravnc, tunnel, **display):
            return message + ' The bridge is running.'
        return message
    except RestartRequired:
        if not active:
            raise
    # The release changes files a running bridge is using. Stop it, install,
    # then start it again so the user never has to do this by hand.
    marker = root / RESTART_MARKER
    from pre_vnc.display import atomic_json
    marker.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(marker, {'tunnel': current.get('tunnel', tunnel)})
    try:
        stop_background(root, **display)
        message = update(root, active=False, apply_live=None, progress=progress, **display)
        refresh_registered_command(root, output=output)
    except DependencyUpdateStarted:
        # The launcher finishes the dependency step, then resumes the bridge.
        raise
    except Exception:
        try:
            resume_bridge(root, skip_ultravnc, tunnel, **display)
        except (RuntimeError, OSError) as error:
            logging.warning('Could not resume the bridge after the update failed: %s', error)
        raise
    try:
        resume_bridge(root, skip_ultravnc, tunnel, **display)
    except (RuntimeError, OSError) as error:
        raise ConfigurationError(f'{message} The bridge could not restart: {error}') from None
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
                           help="use the configured direct HTTPS mode (default)")
    providers.add_argument("--serveo", dest="tunnel", action="store_const", const="serveo",
                           help="use Serveo over SSH (opt-in only; never used automatically)")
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
            asyncio.run(worker_main(root, args.skip_ultravnc_preflight, args.tunnel))
        elif args.stop:
            stop_background(root)
            (root / RESTART_MARKER).unlink(missing_ok=True)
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
            status = control(root)
            show_status(status) if status else print('Bridge is not running.', flush=True)
            issue = installation_issue(root)
            if issue:
                print("Video: " + ISSUES[issue], flush=True)
            if not asset_present(root, "noVNC"):
                print("Video: " + ISSUES["vnc_assets"], flush=True)
            if status and status.get("started_at"):
                for error in recent_issues(root, limit=2, since=status["started_at"]):
                    print("Recent video error: " + error, flush=True)
        else:
            message = ''
            if os.environ.pop(UPDATE_COMPLETED, None) == '1':
                message = f'Installed Windows {project_version(root)}. Dependencies verified.'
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
