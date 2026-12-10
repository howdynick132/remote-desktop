"""Disposable hosted Windows runner only. No tunnel and no persistent credentials."""
from __future__ import annotations

import asyncio
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import secrets
import string
import subprocess
import sys
import tempfile

from aiohttp import web

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pre_vnc.config import Settings
from pre_vnc.display import console_display_state
from pre_vnc import gateway
from pre_vnc.rfb import RfbBackend
from pre_vnc.streaming import StreamingController

MARKER = b" [RemoteDesktop cursor-free v1]"


def power_shell(*script: str) -> list[str]:
    return ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", *script]


async def verify_direct_marker(password: str) -> bool:
    backend = RfbBackend("127.0.0.1", 5901, password)
    try:
        await backend.connect_and_authenticate()
        assert backend.writer is not None and backend.reader is not None
        backend.writer.write(b"\x01")  # Shared ClientInit preserves the browser connection.
        await backend.writer.drain()
        header = await backend.reader.readexactly(24)
        size = int.from_bytes(header[20:], "big")
        return size <= 4096 and (await backend.reader.readexactly(size)).endswith(MARKER)
    finally:
        await backend.close()


async def main(installer: Path, candidate: Path | None) -> int:
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("RUNNER_OS") != "Windows":
        raise RuntimeError("Use a disposable Windows GitHub-hosted runner.")
    password = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(8))
    environment = {**os.environ, "RD_PROBE_PASSWORD": password}
    use_bootstrap = candidate is not None and os.environ.get("RD_PROBE_INSTALL_VIA_BOOTSTRAP") == "1"
    boot_environment = {**environment, "RD_PROBE_INSTALLER": str(installer)}
    bootstrap_command = (
        "& .\\scripts\\bootstrap.ps1 -InstallerPath $env:RD_PROBE_INSTALLER "
        "-VncPassword (ConvertTo-SecureString $env:RD_PROBE_PASSWORD -AsPlainText -Force)")
    candidate_hash = None
    if use_bootstrap:
        candidate_hash = hashlib.sha256(candidate.read_bytes()).hexdigest()
        lock_path = ROOT / "config/setup.lock.json"
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
        lock["ultravnc_cursor_excluded"] = {"sha256": candidate_hash}
        lock_path.write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")
        bootstrap_command += " -CursorExcludedVnc $env:RD_PROBE_CANDIDATE"
        boot_environment["RD_PROBE_CANDIDATE"] = str(candidate)
    subprocess.run(power_shell("-Command", bootstrap_command), env=boot_environment,
                   timeout=100, check=True, cwd=ROOT)
    if use_bootstrap:
        canonical = Path(os.environ["ProgramFiles"]) / "uvnc bvba" / "UltraVNC" / "winvnc.exe"
        installed_hash = hashlib.sha256(canonical.read_bytes()).hexdigest()
        if installed_hash != candidate_hash:
            raise RuntimeError("Installed UltraVNC checksum differs from the trial candidate.")
        print(f"Canonical bootstrap hash verified: {installed_hash}", flush=True)
    elif candidate is not None:
        if not candidate.is_file():
            raise RuntimeError("The isolated patched build was not found.")
        subprocess.run(power_shell("-Command",
            "$location = Join-Path $env:ProgramFiles 'uvnc bvba\\UltraVNC\\winvnc.exe'; "
            "if (!(Test-Path -LiteralPath $location)) { throw 'Installed UltraVNC server not found.' }; "
            "Copy-Item -LiteralPath $env:RD_PROBE_CANDIDATE -Destination $location -Force"),
            env={**os.environ, "RD_PROBE_CANDIDATE": str(candidate)}, timeout=15, check=True)
    subprocess.run(power_shell("-Command",
        "(Get-Service uvnc_service).Start(); "
        "(Get-Service uvnc_service).WaitForStatus('Running',[TimeSpan]::FromSeconds(12))"),
        timeout=18, check=True)
    print(f"UltraVNC service running on loopback with {'patched trial' if candidate else 'pinned stock'} binary.",
          flush=True)
    with tempfile.TemporaryDirectory(prefix="rd-vnc-probe-") as temp:
        control = Path(temp) / "control"
        state = Path(temp) / "state.json"
        second_state = Path(temp) / "second.json"
        second_app = None
        second_path = os.environ.get("RD_PROBE_SECOND_APP")
        surface = subprocess.Popen(power_shell("-File", str(ROOT / "tests/hosted_cursor_surface.ps1"),
                                               str(control), str(state)))
        controller = StreamingController(ROOT)
        controller.enabled = False
        app = gateway.create_app(Settings(ROOT, password, password, port=0), controller)
        marker_gate = getattr(gateway, "cursor_excluded_server_init", None)
        if os.environ.get("RD_PROBE_REQUIRE_GATEWAY_MARKER") and marker_gate is None:
            raise RuntimeError("Requested gateway integration does not have its RFB marker gate.")
        gateway_markers: Counter[str] = Counter()
        reported_markers: set[str] = set()
        if marker_gate is not None:
            async def observe_marker(reader):
                server_init = await marker_gate(reader)
                assert not server_init[24:].endswith(MARKER)
                desktop = console_display_state()
                if desktop is not None:
                    gateway_markers[desktop[1]] += 1
                return server_init

            gateway.cursor_excluded_server_init = observe_marker
        sequence = 0

        async def change_surface(request: web.Request) -> web.Response:
            nonlocal sequence
            data = await request.json()
            mode, shape = data["mode"], data["shape"]
            assert mode in {"fullscreen", "windowed", "lock"}
            assert shape in {"arrow", "text", "cross", "busy", "resize"}
            sequence += 1
            current = sequence
            new_control = control.with_suffix(".new")
            new_control.write_text(f"{current},{mode},{shape}", encoding="ascii")
            new_control.replace(control)
            for _ in range(80):
                try:
                    result = json.loads(state.read_text(encoding="ascii"))
                    if result["sequence"] == current:
                        return web.json_response(result)
                except (OSError, ValueError, KeyError):
                    pass
                if surface.poll() is not None:
                    raise RuntimeError("The interactive synthetic surface exited.")
                await asyncio.sleep(0.1)
            raise web.HTTPServiceUnavailable(text="Interactive display did not apply fixture state.")

        app.router.add_post("/__probe/surface", change_surface)

        async def second_window(request: web.Request) -> web.Response:
            nonlocal second_app
            action = (await request.json())["action"]
            if action == "stop":
                if second_app is not None and second_app.poll() is None:
                    second_app.terminate()
                    await asyncio.to_thread(second_app.wait, timeout=5)
                return web.json_response({"stopped": True})
            if action != "start" or not second_path or second_app is not None:
                raise web.HTTPBadRequest(text="invalid app switch")
            second_app = subprocess.Popen([second_path, str(second_state)])
            for _ in range(60):
                try:
                    return web.json_response(json.loads(second_state.read_text(encoding="ascii")))
                except (OSError, ValueError):
                    pass
                if second_app.poll() is not None:
                    raise RuntimeError("Second cursor test app exited.")
                await asyncio.sleep(0.1)
            raise web.HTTPServiceUnavailable(text="Second cursor test app did not become visible.")

        if second_path:
            app.router.add_post("/__probe/second", second_window)

        async def marker_status(request: web.Request) -> web.Response:
            stage = request.query.get("stage")
            if stage not in {"unlocked", "locked"}:
                raise web.HTTPBadRequest(text="invalid probe stage")
            state = console_display_state()
            confirmed = False
            if state is not None and state[1] == stage:
                if marker_gate is not None:
                    confirmed = gateway_markers[stage] > 0
                else:
                    try:
                        confirmed = await asyncio.wait_for(verify_direct_marker(password), 5)
                        if confirmed:
                            gateway_markers[stage] += 1
                    except (OSError, asyncio.IncompleteReadError, RuntimeError):
                        pass
            if confirmed and stage not in reported_markers:
                method = "hidden gateway validated and stripped the suffix" if marker_gate else "direct loopback RFB"
                print(f"Authenticated RFB marker verified on {stage} console, {method}.", flush=True)
                reported_markers.add(stage)
            return web.json_response({"confirmed": confirmed, "gateway": marker_gate is not None,
                                      "count": gateway_markers[stage]})

        app.router.add_get("/__probe/marker", marker_status)
        runner = web.AppRunner(app, access_log=None)
        try:
            await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            port = runner.addresses[0][1]
            browser = await asyncio.create_subprocess_exec("node", "tests/hosted_vnc_cursor_probe.cjs",
                cwd=ROOT, env={**environment, "RD_PROBE_URL": f"http://127.0.0.1:{port}"})
            try:
                return await asyncio.wait_for(browser.wait(), 120)
            finally:
                if browser.returncode is None:
                    browser.kill()
                    await asyncio.wait_for(browser.wait(), 5)
        finally:
            await runner.cleanup()
            if second_app is not None and second_app.poll() is None:
                second_app.kill()
                second_app.wait(timeout=5)
            if surface.poll() is None:
                surface.kill()
                surface.wait(timeout=5)


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main(Path(sys.argv[1]), Path(sys.argv[2]) if len(sys.argv) == 3 else None)))
    finally:
        if os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("RUNNER_OS") == "Windows":
            subprocess.run(power_shell("-Command", "Stop-Service uvnc_service -Force -ErrorAction SilentlyContinue"),
                           timeout=18, check=False)
