"""Run the released gateway and capture service on a disposable hosted Windows console."""
from __future__ import annotations

import asyncio
from collections import Counter
import ctypes
from ctypes import wintypes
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

TESTS = Path(__file__).resolve().parent
ROOT = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(ROOT))

from pre_vnc import gateway
from pre_vnc.config import Settings
from pre_vnc.display import console_display_state
from pre_vnc.streaming import StreamingController


def powershell(*args: str) -> list[str]:
    return ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned", *args]


def platform(action, *extra, environment=None, response=False):
    result = subprocess.run(
        powershell("-File", str(TESTS / "hosted_secure_platform.ps1"), "-Action", action, *extra),
        check=True, timeout=15, capture_output=response, text=True, env=environment,
    )
    return json.loads(result.stdout) if response else None


def consent_in_session(session: int) -> bool:
    class ProcessEntry(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD),
            ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
            ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD),
            ("name", wintypes.WCHAR * 260),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.Process32FirstW.argtypes = kernel.Process32NextW.argtypes = (
        wintypes.HANDLE, ctypes.POINTER(ProcessEntry))
    kernel.ProcessIdToSessionId.argtypes = (wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    snapshot = kernel.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if snapshot == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        process = ProcessEntry()
        process.size = ctypes.sizeof(process)
        available = kernel.Process32FirstW(snapshot, ctypes.byref(process))
        while available:
            if process.name.casefold() == "consent.exe":
                current = wintypes.DWORD()
                if kernel.ProcessIdToSessionId(process.pid, ctypes.byref(current)) and current.value == session:
                    return True
            available = kernel.Process32NextW(snapshot, ctypes.byref(process))
        return False
    finally:
        kernel.CloseHandle(snapshot)


async def main(candidate: Path):
    test = os.environ["RD_PROBE_SECURE_TEST"]
    policy = platform("policy", response=True)
    print("Hosted Windows policy", json.dumps(policy), flush=True)
    session = console_display_state()
    if session != (policy["interactive"], "unlocked"):
        raise RuntimeError("The hosted runner process is outside the unlocked interactive console.")
    if test == "uac" and (policy["enableLua"] != 1 or policy["secureDesktop"] != 1):
        print("BLOCKED UAC: hosted console does not have active secure desktop protection; policy preserved.", flush=True)
        return 3
    if test == "uac" and policy.get("consentUser") == 0:
        print("BLOCKED UAC: hosted policy denies standard-user elevation; policy preserved.", flush=True)
        return 3
    alphabet = string.ascii_letters + string.digits
    unlock_password = "Ab7!" + "".join(secrets.choice(alphabet) for _ in range(20))
    bridge_password = "".join(secrets.choice(alphabet) for _ in range(8))
    environment = {**os.environ, "RD_PROBE_PASSWORD": bridge_password}
    if test == "lock":
        environment["RD_PROBE_CONSOLE_PASSWORD"] = unlock_password
        platform("set-password", environment=environment)
        print("Disposable console password provisioned through standard local-account administration.", flush=True)

    installer = ROOT / "vendor/installers/UltraVNC_1824_x64_Setup.exe"
    subprocess.run(powershell("-Command",
        "& .\\scripts\\bootstrap.ps1 -InstallerPath $env:RD_PROBE_INSTALLER "
        "-VncPassword (ConvertTo-SecureString $env:RD_PROBE_PASSWORD -AsPlainText -Force) "
        "-CursorExcludedVnc $env:RD_PROBE_CANDIDATE"),
        env={**environment, "RD_PROBE_INSTALLER": str(installer), "RD_PROBE_CANDIDATE": str(candidate)},
        timeout=100, check=True, cwd=ROOT)
    canonical = Path(os.environ["ProgramFiles"]) / "uvnc bvba/UltraVNC/winvnc.exe"
    installed = hashlib.sha256(canonical.read_bytes()).hexdigest()
    pin = json.loads((ROOT / "config/setup.lock.json").read_text())["ultravnc_cursor_excluded"]["sha256"]
    assert installed == pin.lower()
    print("Released VNC canonical hash", installed, flush=True)
    subprocess.run(powershell("-Command",
        "(Get-Service uvnc_service).Start(); "
        "(Get-Service uvnc_service).WaitForStatus('Running',[TimeSpan]::FromSeconds(12))"),
        check=True, timeout=18)
    if test == "uac" and policy["consent"] == 0:
        platform("strengthen-uac")
        enabled = platform("policy", response=True)
        assert enabled["enableLua"] == 1 and enabled["secureDesktop"] == 1 and enabled["consent"] == 2
        print("Strengthened disposable runner policy from silent elevation to consent on secure desktop.", flush=True)

    public_documents = Path(os.environ["PUBLIC"]) / "Documents" if test == "uac" else None
    with tempfile.TemporaryDirectory(prefix="rd-secure-probe-", dir=public_documents) as temp:
        control = Path(temp) / "control"
        state_file = Path(temp) / "surface.json"
        consent_file = Path(temp) / "consent-fixture/consent.json"
        task = "rdUac" + secrets.token_hex(4)
        surface = subprocess.Popen(powershell("-File", str(TESTS / "hosted_cursor_surface.ps1"),
                                              str(control), str(state_file)))
        marker_states: Counter[str] = Counter()
        marker = gateway.cursor_excluded_server_init

        async def observe_marker(reader):
            header = await marker(reader)
            state = console_display_state()
            marker_states[state[1] if state else "unknown"] += 1
            return header

        gateway.cursor_excluded_server_init = observe_marker
        controller = StreamingController(ROOT)
        controller.enabled = False
        app = gateway.create_app(Settings(ROOT, bridge_password, bridge_password, port=0), controller)
        sequence = 0
        uac_launcher = None

        async def surface_change(request):
            nonlocal sequence
            mode = (await request.json())["mode"]
            assert mode in {"fullscreen", "lock"}
            sequence += 1
            pending = control.with_suffix(".new")
            pending.write_text(f"{sequence},{mode},arrow", encoding="ascii")
            pending.replace(control)
            for _ in range(80):
                try:
                    state = json.loads(state_file.read_text(encoding="ascii"))
                    if state["sequence"] == sequence:
                        return web.json_response(state)
                except (OSError, ValueError, KeyError):
                    pass
                await asyncio.sleep(0.1)
            raise web.HTTPServiceUnavailable(text="Interactive fixture did not respond.")

        async def os_state(_request):
            state = console_display_state()
            consent = {}
            if test == "uac" and uac_launcher is not None:
                consent = {"prompt": consent_in_session(policy["interactive"])}
                for file in (consent_file, consent_file.with_suffix(".json.launcher.json")):
                    try:
                        consent.update(json.loads(file.read_text(encoding="ascii")))
                    except (OSError, ValueError):
                        pass
                consent["launcherExit"] = uac_launcher.poll()
            return web.json_response({"console": state[1] if state else None, "markers": marker_states,
                                      "vncConnections": app[gateway.SESSIONS_KEY].active_vnc_connections,
                                      "consent": consent})

        async def request_uac(_request):
            nonlocal uac_launcher
            if test != "uac" or uac_launcher is not None:
                raise web.HTTPBadRequest()
            helper = Path(os.environ["RUNNER_TEMP"]) / "HostedCursorSecondApp.exe"
            credential = "Az7!" + "".join(secrets.choice(alphabet) for _ in range(20))
            uac_launcher = subprocess.Popen(
                powershell("-File", str(TESTS / "hosted_secure_platform.ps1"), "-Action", "start-uac",
                           "-RunTask", task, "-Helper", str(helper), "-StatePath", str(consent_file)),
                env={**os.environ, "RD_PROBE_UAC_PASSWORD": credential},
            )
            return web.json_response({"requested": True})

        app.router.add_post("/__probe/surface", surface_change)
        app.router.add_get("/__probe/os", os_state)
        app.router.add_post("/__probe/uac", request_uac)
        runner = web.AppRunner(app, access_log=None)
        try:
            await runner.setup()
            await web.TCPSite(runner, "127.0.0.1", 0).start()
            port = runner.addresses[0][1]
            browser = await asyncio.create_subprocess_exec("node", str(TESTS / "hosted_vnc_secure_probe.cjs"),
                cwd=ROOT, env={**environment, "RD_PROBE_URL": f"http://127.0.0.1:{port}"})
            try:
                return await asyncio.wait_for(browser.wait(), 135)
            finally:
                if browser.returncode is None:
                    browser.kill()
                    await asyncio.wait_for(browser.wait(), 5)
        finally:
            await runner.cleanup()
            if uac_launcher is not None:
                if uac_launcher.poll() is None:
                    uac_launcher.kill()
                    uac_launcher.wait(timeout=5)
                await asyncio.to_thread(platform, "cleanup-uac", "-RunTask", task)
            if surface.poll() is None:
                surface.kill()
                surface.wait(timeout=5)


if __name__ == "__main__":
    if (os.environ.get("RUNNER_ENVIRONMENT"), os.environ.get("RUNNER_OS")) != ("github-hosted", "Windows"):
        raise RuntimeError("Run only on a disposable GitHub-hosted Windows runner.")
    try:
        raise SystemExit(asyncio.run(main(Path(sys.argv[2]).resolve())))
    finally:
        subprocess.run(powershell("-Command", "Stop-Service uvnc_service -Force -ErrorAction SilentlyContinue"),
                       timeout=18, check=False)
