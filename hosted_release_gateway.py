"""Disposable hosted Windows release smoke fixture."""
import asyncio
from collections import Counter
import contextlib
import hashlib
import os
from pathlib import Path
import secrets
import subprocess
import sys

from aiohttp import web

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT))
from pre_vnc.config import Settings
from pre_vnc.console_agent import create_agent
from pre_vnc.display import DisplayLease, console_display_state
from pre_vnc import gateway
from pre_vnc.streaming import StreamingController


async def listener(stack, app):
    runner = web.AppRunner(app, access_log=None)
    stack.push_async_callback(runner.cleanup)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    return runner.addresses[0][1]


def run_powershell(script, *, env=None, timeout=20):
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
        cwd=ROOT, env=env, capture_output=True, text=True, errors="replace", timeout=timeout,
    )
    if result.returncode:
        diagnostic = result.stderr or result.stdout
        for name in ("RD_RELEASE_VNC_PASSWORD", "PREVNC_PROBE_PASSWORD"):
            value = (env or os.environ).get(name)
            if value:
                diagnostic = diagnostic.replace(value, "[redacted]")
        print(diagnostic.strip()[-850:], file=sys.stderr)
        result.check_returncode()


async def main():
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("RUNNER_OS") != "Windows":
        raise RuntimeError("Use only a disposable hosted Windows runner")
    vnc_password = secrets.token_hex(4)
    await asyncio.to_thread(
        run_powershell,
        "& ./scripts/bootstrap.ps1 -InstallerPath $env:RD_RELEASE_UVNC "
        "-CursorExcludedVnc $env:RD_RELEASE_CURSOR_UVNC "
        "-VncPassword (ConvertTo-SecureString $env:RD_RELEASE_VNC_PASSWORD -AsPlainText -Force)",
        env={**os.environ, "RD_RELEASE_VNC_PASSWORD": vnc_password}, timeout=130,
    )
    stock = Path(os.environ["ProgramFiles"]) / "uvnc bvba" / "UltraVNC" / "winvnc.exe"
    with stock.open("rb") as executable:
        assert hashlib.file_digest(executable, "sha256").hexdigest() == (
            "ed74b33fa5b62c2b6132a7f7bcd8ac4dae6007a61b32b9999d7a32c92043cb8a"
        )
    await asyncio.to_thread(run_powershell, """
        $service=Get-Service uvnc_service
        if ($service.Status -ne 'Running') { $service.Start() }
        $service.WaitForStatus('Running',[TimeSpan]::FromSeconds(12))
    """)
    markers = Counter()
    checked_marker = gateway.cursor_excluded_server_init

    async def observe_marker(reader):
        data = await checked_marker(reader)
        state = console_display_state()
        if state:
            markers[state[1]] += 1
        assert not data[24:].endswith(b" [RemoteDesktop cursor-free v1]")
        return data

    gateway.cursor_excluded_server_init = observe_marker
    try:
        async with contextlib.AsyncExitStack() as stack:
            display = DisplayLease(ROOT)
            mode = next(device for device in (await asyncio.to_thread(display.snapshot))["displays"]
                        if device.get("primary"))
            agent_port = await listener(stack, create_agent(ROOT))
            controller = StreamingController(ROOT)
            controller.config.update(agent_port=agent_port, host_width=mode["width"],
                                     host_height=mode["height"], game_width=0, game_height=0)
            settings = Settings(ROOT, os.environ["PREVNC_PROBE_PASSWORD"], vnc_password, port=0)
            app = gateway.create_app(settings, controller)
            signal_cut = False

            @web.middleware
            async def simulated_transport_loss(request, handler):
                if signal_cut and request.path == "/stream/api/host/stream":
                    raise web.HTTPServiceUnavailable(text="Isolated signaling-path test outage")
                return await handler(request)

            app.middlewares.append(simulated_transport_loss)

            async def signal(request):
                nonlocal signal_cut
                value = (await request.json()).get("cut")
                if type(value) is not bool:
                    raise web.HTTPBadRequest()
                active = getattr(controller, "active_socket", None)
                signal_cut = value
                if value and active:
                    await asyncio.wait_for(active.close(code=1012, message=b"Isolated test outage"), 4)
                return web.json_response({"cut": signal_cut, "hadLiveFastSocket": active is not None})

            app.router.add_post("/__qa/signal", signal)

            async def evidence(request):
                state = console_display_state()
                return web.json_response({
                    "console": state[1] if state else None,
                    "markers": dict(markers),
                })

            app.router.add_get("/__qa/evidence", evidence)
            port = await listener(stack, app)
            print(f"http://127.0.0.1:{port}", flush=True)
            await asyncio.to_thread(sys.stdin.buffer.readline)
    finally:
        with contextlib.suppress(subprocess.SubprocessError):
            await asyncio.to_thread(run_powershell, "Stop-Service uvnc_service -Force -ErrorAction SilentlyContinue")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as error:
        print(f"Hosted release fixture failed ({type(error).__name__})", file=sys.stderr)
        raise SystemExit(1)
