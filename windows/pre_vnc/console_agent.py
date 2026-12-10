"""Interactive-console worker, launched at logon. Idle until a launcher claims it.

Local IPC is authenticated and loopback-only. It never exposes this API through
the public gateway. Engine children die with its Job Object; display recovery
has a separate native process and durable snapshot.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import hmac
import json
import os
import time
import logging
import sys
import socket
from ctypes import wintypes
from pathlib import Path

from aiohttp import web, ClientError

from .display import DisplayLease
from .engines import Engines
from .cursor_state import CursorSampler
from .microphone_channel import agent_microphone
from .video_status import ISSUES, VideoError, record_issue


class OwnerHandle:
    def __init__(self, pid: int):
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel = kernel
        self.handle = kernel.OpenProcess(0x100000, False, pid)
        if not self.handle:
            error = ctypes.get_last_error()
            if error != 5:
                raise ctypes.WinError(error)
            # The SSH launcher can have an elevated token/DACL even for the
            # same account. Do not elevate the console worker or weaken that
            # DACL: authenticated nonce heartbeats remain the bounded lease.
            logging.info("Launcher handle unavailable; using authenticated heartbeat lease")

    def alive(self):
        return not self.handle or self.kernel.WaitForSingleObject(self.handle, 0) == 258

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


class ConsoleAgent:
    def __init__(self, root: Path):
        self.root = root
        secrets = json.loads(
            (root / "logs" / "runtime" / "engine-secrets.json").read_text(encoding="utf-8")
        )
        self.token = secrets["agent_token"]
        self.display = DisplayLease(root)
        self.engines = Engines(root)
        self.owner: OwnerHandle | None = None
        self.owner_nonce: str | None = None
        self.last_ping = 0.0
        self.lock = asyncio.Lock()
        self.session = {}
        self.error: str | None = None
        self.video_issue: str | None = None
        self.preparing = False
        self.prepare_started = 0.0
        self.microphone_socket = None

    async def microphone(self, request):
        return await agent_microphone(self, request)

    async def status(self, request):
        return web.json_response(
            {
                "session": self.session,
                "active": self.owner is not None,
                "preparing": self.preparing,
                "engine_alive": self.engines.alive(),
                "error": self.error,
                "video_issue": self.video_issue,
                "host_id": self.engines.host_id,
                "app_id": self.engines.app_id,
                "cursor_protocol": 1,
                "cursor_capture_policy": 1,
                "fast_cursor_exclusion": self.engines.supports_hidden_cursor,
                "host_cursor_hidden": self.engines.cursor_hidden,
                "cursor_epoch": self.engines.cursor_epoch,
                "display_protocol": 3,
                "display": self.display.current_mode(),
                "microphone_protocol": 1,
                "owner_monitor": "process" if self.owner and self.owner.handle else "heartbeat",
            }
        )

    async def cursor(self, request):
        if not self.owner or not self.session.get('unlocked'):
            raise web.HTTPConflict(text='No active unlocked stream')
        sampler, previous = CursorSampler(), None
        ws = web.WebSocketResponse(heartbeat=5, max_msg_size=512)
        await ws.prepare(request)
        receive = asyncio.create_task(ws.receive())
        try:
            while not ws.closed and not receive.done() and self.owner and self.session.get('unlocked'):
                state = sampler.sample()
                if state != previous:
                    await asyncio.wait_for(ws.send_json(state), 1)
                    previous = state
                await asyncio.sleep(.04)
        except (ClientError, ConnectionError, asyncio.TimeoutError):
            pass  # Renderer/socket replacement is normal, not a worker failure.
        finally:
            receive.cancel()
            await asyncio.gather(receive, return_exceptions=True)
            await ws.close()
        return ws

    async def prepare(self, request):
        body = await request.json()
        async with self.lock:
            if self.owner:
                raise web.HTTPConflict(text="A stream already owns the console")
            try:
                session = await asyncio.to_thread(self.display.session)
            except Exception as exc:
                record_issue("display_probe")
                raise web.HTTPServiceUnavailable(text=ISSUES["display_probe"]) from exc
            if session.get("worker_session", session.get("session_id")) != session.get("session_id"):
                raise web.HTTPServiceUnavailable(text=ISSUES["agent_session"])
            if not session.get("unlocked"):
                raise web.HTTPConflict(text=ISSUES["desktop_locked"])
            self.owner_nonce = body["nonce"]
            self.last_ping = time.monotonic()
            self.preparing = True
            self.prepare_started = time.monotonic()
            self.error = None
            self.video_issue = None
            stage = "stream_prepare"
            try:
                self.owner = OwnerHandle(int(body["owner_pid"]))
                # Pairing/encoder preflight can fail transiently. Complete it
                # before touching the display, not once per failed mode cycle.
                engine_started = time.monotonic()
                stage = "native_timeout"
                hidden = body.get("host_cursor_hidden", False)
                if type(hidden) is not bool:
                    raise VideoError("fast_cursor_mode")
                starting = self.engines.start(cursor_hidden=True) if hidden else self.engines.start()
                engine = await asyncio.wait_for(starting, timeout=45)
                engine_ready = time.monotonic()
                stage = "display_mode"
                game_options = {}
                if body.get("game_width") and body.get("game_height"):
                    game_options = {"game_width": int(body["game_width"]), "game_height": int(body["game_height"])}
                display = await asyncio.to_thread(
                    self.display.acquire,
                    # Native guard watches this accessible console process.
                    # The agent detects launcher loss by handle where allowed,
                    # otherwise by the 15-second authenticated heartbeat lease.
                    os.getpid(),
                    int(body.get("width", 1920)),
                    int(body.get("height", 1080)),
                    **game_options,
                )
                # Startup must not succeed after a safety lease has expired.
                await asyncio.to_thread(self.display.heartbeat)
                if not self.owner.alive():
                    raise RuntimeError("Launcher exited during stream preparation")
                self.last_ping = time.monotonic()
                logging.info("Console stream ready; temporary display layout active")
                return web.json_response(
                    {**engine, "display": {"displays": display["actual"]["displays"]},
                     "prepare_timings_ms": {
                         "engine": round((engine_ready-engine_started)*1000),
                         "display": round((time.monotonic()-engine_ready)*1000),
                     }}
                )
            except Exception as exc:
                self.video_issue = exc.code if isinstance(exc, VideoError) else (
                    "stream_prepare" if stage == "native_timeout" and not isinstance(exc, TimeoutError) else stage
                )
                if stage == "display_mode" and "no active" in str(exc).lower():
                    self.video_issue = "display_inactive"
                self.error = ISSUES[self.video_issue]
                record_issue(self.video_issue)
                try:
                    await self._release()
                finally:
                    raise web.HTTPServiceUnavailable(text=self.error) from exc
            finally:
                self.preparing = False

    async def heartbeat(self, request):
        body = await request.json()
        if self.owner_nonce is None or not hmac.compare_digest(
            str(body.get("nonce", "")), self.owner_nonce
        ):
            raise web.HTTPConflict(text="No matching console lease")
        self.last_ping = time.monotonic()
        return web.json_response({"ok": True})

    async def capture_policy(self, request):
        body = await request.json()
        hidden = body.get("host_cursor_hidden")
        if type(hidden) is not bool:
            raise web.HTTPBadRequest(text="invalid cursor mode")
        async with self.lock:
            if (not self.owner or not self.owner_nonce
                    or not hmac.compare_digest(str(body.get("nonce", "")), self.owner_nonce)
                    or not self.session.get("unlocked") or not self.owner.alive()):
                raise web.HTTPConflict(text="No matching unlocked console lease")
            self.last_ping = self.prepare_started = time.monotonic()
            self.preparing = True
            try:
                engine = await asyncio.wait_for(self.engines.start(cursor_hidden=hidden), timeout=45)
                await asyncio.to_thread(self.display.heartbeat)
                if not self.session.get("unlocked") or not self.owner.alive():
                    raise web.HTTPConflict(text="Windows console changed during capture replacement")
                self.last_ping = time.monotonic()
                return web.json_response(engine)
            except (OSError, VideoError, TimeoutError) as exc:
                raise web.HTTPServiceUnavailable(text=ISSUES["fast_cursor_mode"]) from exc
            finally:
                self.preparing = False

    async def task_view(self, request):
        body = await request.json()
        if (not self.owner or not self.owner_nonce or not self.session.get('unlocked')
                or not hmac.compare_digest(str(body.get('nonce', '')), self.owner_nonce)):
            raise web.HTTPForbidden(text='Active unlocked stream required')
        now = time.monotonic()
        if now - getattr(self, 'last_task_view', float('-inf')) < 1:
            raise web.HTTPTooManyRequests(text='Task View is already opening')
        self.last_task_view = now
        try:
            return web.json_response(await asyncio.to_thread(self.display.command, 'task-view'))
        except (RuntimeError, OSError) as exc:
            raise web.HTTPServiceUnavailable(text=str(exc)) from exc

    async def restore(self, request):
        body = await request.json()
        if self.owner_nonce and not hmac.compare_digest(
            str(body.get("nonce", "")), self.owner_nonce
        ):
            raise web.HTTPConflict(text="No matching console lease")
        async with self.lock:
            await self._release()
        return web.json_response({"restored": True})

    async def _release(self):
        if self.microphone_socket is not None:
            await self.microphone_socket.close()
        if self.owner:
            logging.info("Releasing console engines/layout: %s", self.error or "Requested by gateway")
        try:
            await self.engines.stop()
        finally:
            try:
                await asyncio.to_thread(self.display.release)
            finally:
                if self.owner:
                    self.owner.close()
                self.owner = None
                self.owner_nonce = None

    async def watch(self):
        while True:
            try:
                try:
                    self.session = await asyncio.to_thread(self.display.session)
                except Exception:
                    self.session = {"unlocked": False}
                    if self.video_issue != "display_probe":
                        record_issue("display_probe")
                    self.video_issue = "display_probe"
                    raise
                if self.video_issue == "display_probe":
                    self.video_issue = self.error = None
                if self.owner:
                    reason = None
                    if not self.owner.alive():
                        reason = "Launcher process exited"
                    elif not self.session.get("unlocked"):
                        reason = "Windows login / protected desktop"
                    elif self.preparing:
                        if time.monotonic() - self.prepare_started > 60:
                            reason = "Native engine startup exceeded 60 seconds"
                    elif time.monotonic() - self.last_ping > 15:
                        reason = "Gateway heartbeat absent for 15 seconds"
                    elif not self.engines.alive():
                        reason = "Native video engine exited"
                    invalid = reason is not None
                    if invalid and not self.lock.locked():
                        async with self.lock:
                            self.error = reason
                            await self._release()
                    elif not invalid:
                        await asyncio.to_thread(self.display.heartbeat)
            except Exception:
                self.video_issue = self.video_issue or "display_mode"
                self.error = ISSUES[self.video_issue]
                # Never renew a broken guard. It will restore independently.
                if self.owner and not self.lock.locked():
                    async with self.lock:
                        await self._release()
            await asyncio.sleep(1)


def create_agent(root: Path):
    agent = ConsoleAgent(root)

    @web.middleware
    async def authenticate(request, handler):
        candidate = request.headers.get("Authorization", "")
        if request.remote not in {"127.0.0.1", "::1"} or not hmac.compare_digest(
            candidate, "Bearer " + agent.token
        ):
            raise web.HTTPForbidden()
        return await handler(request)

    app = web.Application(middlewares=[authenticate], client_max_size=4096)
    app.router.add_get("/status", agent.status)
    app.router.add_get("/cursor", agent.cursor)
    app.router.add_post("/capture-policy", agent.capture_policy)
    app.router.add_get("/microphone", agent.microphone)
    app.router.add_post("/prepare", agent.prepare)
    app.router.add_post("/heartbeat", agent.heartbeat)
    app.router.add_post("/task-view", agent.task_view)
    app.router.add_post("/restore", agent.restore)

    async def lifetime(app):
        await asyncio.to_thread(agent.display.recover)
        task = asyncio.create_task(agent.watch())
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            await agent._release()

    app.cleanup_ctx.append(lifetime)
    return app


def serve(root: Path):
    # Reserve IPC BEFORE app startup/recover(). A duplicate scheduled worker
    # must never restore another live worker's display journal before failing
    # to bind its port.
    from .video_status import streaming_settings

    config, _ = streaming_settings(root)
    port = config.get("agent_port", 6082)
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        listener.bind(("127.0.0.1", port))
    except OSError as exc:
        listener.close()
        logging.info("Console worker already running or IPC port unavailable: %s", exc)
        return
    listener.listen(128)
    listener.setblocking(False)
    try:
        web.run_app(create_agent(root), sock=listener, print=None, access_log=None)
    finally:
        listener.close()


def main():
    if os.name != "nt":
        raise SystemExit("Console agent requires Windows")
    root = Path(__file__).resolve().parents[1]
    logging.basicConfig(
        filename=root / "logs" / "console-agent.log",
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    if sys.stderr is None:
        sys.stderr = (root / "logs" / "console-agent-errors.log").open(
            "a", buffering=1, encoding="utf-8"
        )
    serve(root)


if __name__ == "__main__":
    main()
