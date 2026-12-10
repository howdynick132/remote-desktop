"""Terminal-independent lifetime, private local control, and daily cutoff.

No Windows boot/logon trigger is installed. Only an explicit CLI start creates
the worker; its retained file lock arbitrates simultaneous launches.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import datetime, timedelta
import hmac
import json
import os
from pathlib import Path
import secrets
import subprocess
import time
import urllib.error
import urllib.request

from aiohttp import web

from .display import atomic_json


def next_cutoff(now: datetime) -> datetime:
    cutoff = now.replace(hour=14, minute=45, second=0, microsecond=0)
    return cutoff if now < cutoff else cutoff + timedelta(days=1)


def state_path(root: Path) -> Path:
    return root / "logs" / "runtime" / "bridge-state.json"


def read_state(root: Path) -> dict:
    try:
        value = json.loads(state_path(root).read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Never forward a local control bearer token elsewhere.


def control(root: Path, operation="status") -> dict | None:
    saved = read_state(root)
    port, token = saved.get("control_port"), saved.get("control_token")
    if not isinstance(port, int) or not 1 <= port <= 65535 or not isinstance(token, str):
        return None
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/{operation}",
        headers={"Authorization": "Bearer " + token},
        method="POST" if operation in {"stop", "update"} else "GET",
        data=b"" if operation in {"stop", "update"} else None,
    )
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        with opener.open(request, timeout=2) as response:
            result = json.loads(response.read(65536))
        if not isinstance(result, dict) or result.get("instance") != saved.get("instance"):
            return None
        return result
    except (OSError, ValueError, urllib.error.URLError):
        return None


def push_update(root: Path, *, request=control, output=None):
    """Keep this CLI path independent of reloadable gateway imports."""
    before = request(root)
    if not before or before.get('phase') != 'running':
        raise RuntimeError('Start the bridge before pushing an update.')
    if not before.get('live_updates'):
        raise RuntimeError('This running bridge predates live updates. One initial restart is required; it was left running.')
    if not request(root, 'update'):
        raise RuntimeError('Update was not accepted. The existing bridge was left running.')
    if output is None:
        print('Applying update; keeping the tunnel URL. The viewer may briefly reconnect...', flush=True)
    else:
        output('The viewer may briefly reconnect')
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        current = request(root)
        if not current or current.get('instance') != before['instance']:
            raise RuntimeError('Bridge supervisor changed during update; check --status.')
        if current.get('update_state') == 'failed':
            raise RuntimeError('Update failed; tunnel preserved: ' + current.get('update_error', 'unknown error'))
        if current.get('update_state') == 'applied' and current.get('revision') != before.get('revision'):
            if current.get('url') != before.get('url'):
                raise RuntimeError('Unexpected tunnel URL change during update.')
            if output is None:
                print('Update applied. URL unchanged: ' + str(current['url']), flush=True)
            return
        time.sleep(.2)
    raise RuntimeError('Update still in progress; check --status. The tunnel was not restarted.')
class InstanceLock:
    def __init__(self, root: Path):
        self.path = state_path(root).with_name("bridge.lock")
        self.stream = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        stream = self.path.open("a+b")
        if not self.path.stat().st_size:
            stream.write(b"\0")
            stream.flush()
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            stream.close()
            return False
        self.stream = stream
        return True

    def close(self):
        if self.stream:
            # Retain the lock file itself; deleting it creates an inode/path
            # race with another launcher. Windows releases locks on process exit.
            self.stream.close()
            self.stream = None


class BridgeRuntime:
    def __init__(self, root: Path, *, now=datetime.now):
        self.root = root
        self.now = now
        self.lock = InstanceLock(root)
        self.stop_event = asyncio.Event()
        self.runner = None
        self.update_handler = None
        self.update_task = None
        started = now()
        self.cutoff = next_cutoff(started)
        self.state = {
            "schema": 1, "instance": secrets.token_hex(24), "pid": os.getpid(),
            "control_token": secrets.token_urlsafe(48), "phase": "starting", "url": None,
            "started_at": started.isoformat(), "stop_at": self.cutoff.isoformat(),
            "reason": None,
        }

    def publish(self, **changes):
        self.state.update(changes)
        atomic_json(state_path(self.root), self.state)

    def public_state(self):
        return {key: value for key, value in self.state.items() if key != "control_token"}

    async def open(self) -> bool:
        if not self.lock.acquire():
            return False

        @web.middleware
        async def auth(request, handler):
            if request.remote != "127.0.0.1" or not hmac.compare_digest(
                request.headers.get("Authorization", ""), "Bearer " + self.state["control_token"]
            ):
                raise web.HTTPForbidden()
            return await handler(request)

        async def status(request):
            return web.json_response(self.public_state(), headers={"Cache-Control": "no-store"})

        async def stop(request):
            self.request_stop("Stopped from launch.py --stop")
            return await status(request)

        async def update(request):
            if self.stop_event.is_set():
                raise web.HTTPConflict(text='Bridge is stopping')
            if self.update_handler is None:
                raise web.HTTPConflict(text='Live updates unavailable')
            if self.update_task and not self.update_task.done():
                raise web.HTTPConflict(text='Update already running')
            self.publish(update_state='queued', update_error=None)

            async def apply_update():
                try:
                    await self.update_handler()
                except Exception as exc:
                    self.publish(update_state='failed', update_error=str(exc))

            self.update_task = asyncio.create_task(apply_update())
            return web.json_response(self.public_state(), status=202, headers={'Cache-Control': 'no-store'})

        app = web.Application(middlewares=[auth], client_max_size=1024)
        app.router.add_get("/status", status)
        app.router.add_post("/stop", stop)
        app.router.add_post("/update", update)
        self.runner = web.AppRunner(app, access_log=None)
        try:
            await self.runner.setup()
            await web.TCPSite(self.runner, "127.0.0.1", 0).start()
            self.publish(control_port=self.runner.addresses[0][1])
            return True
        except BaseException:
            await self.close()
            raise

    def ready(self, url):
        self.publish(url=url, phase="running")

    def request_stop(self, reason):
        if not self.stop_event.is_set():
            self.stop_event.set()
            self.publish(phase="stopping", reason=reason)

    async def wait_for_stop(self):
        while not self.stop_event.is_set():
            # Compare local wall time rather than one long monotonic sleep:
            # resume from sleep and clock/timezone changes are checked promptly.
            if self.now() >= self.cutoff:
                self.request_stop("Daily 2:45 PM local-time cutoff")
                break
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.stop_event.wait(), 1)

    async def supervise(self, operation):
        worker = asyncio.create_task(operation)
        stop = asyncio.create_task(self.wait_for_stop())
        try:
            done, _ = await asyncio.wait([worker, stop], return_when=asyncio.FIRST_COMPLETED)
            if worker in done:
                return await worker
            worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await worker  # All tunnel/gateway/service cleanup completes first.
        finally:
            for task in (worker, stop):
                task.cancel()
            await asyncio.gather(worker, stop, return_exceptions=True)

    def finish(self, error=None):
        self.publish(phase="failed" if error else "stopped", error=error,
                     stopped_at=self.now().isoformat())

    async def close(self):
        try:
            if self.update_task and not self.update_task.done():
                self.update_task.cancel()
                await asyncio.gather(self.update_task, return_exceptions=True)
            if self.runner:
                await self.runner.cleanup()
        finally:
            self.lock.close()


def spawn_detached(command: list[str], root: Path) -> subprocess.Popen:
    log = root / "logs" / "background.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    kwargs = {"cwd": root, "stdin": subprocess.DEVNULL, "close_fds": True}
    if os.name == "nt":
        # The venv's Python redirector can open a console under DETACHED_PROCESS.
        # Windows ignores CREATE_NO_WINDOW if both flags are set. Keep the
        # worker outside the SSH terminal's kill-on-close job separately.
        kwargs["creationflags"] = (
            subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
            | subprocess.CREATE_BREAKAWAY_FROM_JOB
        )
    else:
        kwargs["start_new_session"] = True
    with log.open("ab", buffering=0) as output:
        try:
            return subprocess.Popen(command, stdout=output, stderr=output, **kwargs)
        except OSError as exc:
            raise RuntimeError(
                "Could not start an independent background worker. Use the normal Windows SSH "
                "or PowerShell session; no elevation prompt will be opened."
            ) from exc


def wait_ready(root: Path, process, previous_instance=None, timeout=270, *, on_fallback=None) -> dict:
    started = time.monotonic()
    deadline = started + timeout
    while time.monotonic() < deadline:
        status = control(root)
        saved = read_state(root)
        notice = (status or saved).get("fallback_notice")
        if on_fallback and notice and (status is not None or saved.get("instance") != previous_instance):
            on_fallback(notice)
            on_fallback = None
        if status and status["phase"] == "running":
            return status
        if saved.get("instance") != previous_instance and saved.get("phase") in {"failed", "stopped"}:
            raise RuntimeError(saved.get("error") or saved.get("reason") or "Bridge stopped during startup")
        if not status and process is not None and process.poll() is not None:
            # Another launcher can hold the lock just before publishing its
            # control address. Briefly allow that worker to announce itself.
            if process.poll() != 0 or time.monotonic() >= started + 2:
                raise RuntimeError("Bridge worker exited before it was ready. See logs/background.log and logs/launch.log.")
        time.sleep(0.2)
    raise RuntimeError("Still starting in background; run launch.py --status or check logs/background.log")
