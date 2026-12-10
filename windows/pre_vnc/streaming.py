"""Gateway-side streaming controller. No capture work or display APIs here."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import secrets
import time
import subprocess
import logging
from pathlib import Path
from collections import deque

import aiohttp

from .performance import sanitize_health
from .display import atomic_json, console_user_present
from .video_status import ISSUES, VideoError, console_task_state, engine_install_issue, record_issue, streaming_settings

LOG = logging.getLogger(__name__)
BROWSER_LEASE_SECONDS = 30
STARTUP_GRACE_SECONDS = 75
IPC_GRACE_SECONDS = 10
STREAM_WIDTH, STREAM_HEIGHT, STREAM_FPS = 1920, 1080, 60
DEFAULT_BITRATE_KBPS = 20_000
MAX_BITRATE_KBPS = 30_000


class StreamingController:
    def __init__(self, root: Path):
        self.root = root
        self.config, self.issue = streaming_settings(root)
        self.enabled = self.config.get("enabled", False)
        self.client: aiohttp.ClientSession | None = None
        self.task: asyncio.Task | None = None
        self.nonce: str | None = None
        self.owner_session: str | None = None
        self.last_browser_ping = 0.0
        self.phase = "recovery"
        self.reason = ISSUES[self.issue] if self.issue else "Waiting for capture agent"
        self.status: dict = {}
        self.stream_info: dict = {}
        self.lock = asyncio.Lock()
        self.validate_session = lambda session: True
        self.browser_visible = True
        self.frame_count = 0
        self.last_frame_at = 0.0
        self.pending_releases: set[asyncio.Task] = set()
        self.owner_pid = os.getpid()
        self.last_agent_restart = float("-inf")
        self.client_id = None
        self.renderer_generation = 0
        self.capture_policy_unknown = False
        self.client_health = {}
        self.active_relay = None
        self.health_history = deque(maxlen=120)
        self.client_health_at = 0.0
        self.health_saved_at = float('-inf')
        self.health_task = None
        self.health_pending = None
        self.ipc_failed_at = None
        # The bridge process owns native preparation; a browser owns only its
        # authenticated input/media connection. Candidate builds defer warming
        # until the supervisor promotes them, so preflight cannot touch displays.
        self.warmup_suspended = False
        self.closing = False
        self.next_warm_attempt = 0.0
        self.warm_failures = 0

    @property
    def keep_ready(self):
        return self.enabled and self.config.get('keep_fast_desktop_ready', True)

    @property
    def host_ready(self):
        return bool(self.nonce and 'host_id' in self.stream_info and 'app_id' in self.stream_info)

    async def start(self):
        if not self.enabled:
            return
        issue = engine_install_issue(self.root)
        if issue:
            self.enabled = False
            self.set_issue(issue)
            return
        try:
            secret = json.loads(
                (self.root / "logs" / "runtime" / "engine-secrets.json").read_text(encoding="utf-8-sig")
            )
            token = secret["agent_token"]
            if not isinstance(token, str) or not token or not token.isascii() or not all(
                char.isalnum() or char in "-_" for char in token
            ):
                raise ValueError("Invalid console agent credentials")
        except (OSError, ValueError, KeyError, TypeError):
            # An optional gaming setup issue must never strand Winlogon access.
            self.enabled = False
            self.set_issue("stream_secrets")
            return
        self.client = aiohttp.ClientSession(
            headers={"Authorization": "Bearer " + token},
            timeout=aiohttp.ClientTimeout(total=45),
        )
        self.task = asyncio.create_task(self._watch())

    def set_issue(self, code):
        if code != self.issue and code != "desktop_locked":
            record_issue(code)
        self.issue = code
        self.reason = ISSUES[code]

    async def agent(self, method, path, body=None):
        assert self.client
        base = f"http://127.0.0.1:{self.config.get('agent_port', 6082)}"
        async with self.client.request(
            method,
            base + path,
            json=body,
            timeout=aiohttp.ClientTimeout(total=65 if path in {"/prepare", "/capture-policy"} else 3),
        ) as response:
            if response.status == 403:
                raise VideoError("agent_auth")
            if response.status >= 400:
                reason = (await response.text())[:300]
                code = next((code for code, text in ISSUES.items() if text == reason), None)
                if code:
                    raise VideoError(code)
                if path == "/prepare":
                    raise RuntimeError(
                        "The capture agent is busy" if response.status == 409 else
                        "The capture agent could not prepare video"
                    )
                raise RuntimeError("The capture agent rejected the request")
            return await response.json()

    def stream_profile(self):
        bitrate = self.config.get("bitrate_kbps")
        if type(bitrate) is not int or bitrate <= 0:
            bitrate = DEFAULT_BITRATE_KBPS
        return {"width": STREAM_WIDTH, "height": STREAM_HEIGHT, "fps": STREAM_FPS,
                "bitrate": min(bitrate, MAX_BITRATE_KBPS)}

    def public_state(self):
        return {
            "enabled": self.enabled,
            "phase": self.phase,
            "host_ready": self.host_ready and not self.capture_policy_unknown,
            "viewer_attached": self.owner_session is not None,
            "keep_fast_desktop_ready": bool(self.keep_ready),
            "ws_relay": self.active_relay.snapshot() if self.active_relay else None,
            "client_health": ({**self.client_health,
                'ageMs': round((time.monotonic() - self.client_health_at) * 1000)}
                if self.client_health else None),
            "reason": ISSUES[self.issue] if self.issue else self.reason,
            "video_issue": ISSUES[self.issue] if self.issue else None,
            "unlocked": self.status.get("session", {}).get("unlocked", False),
            # An agent HTTP response is not yet a console-state observation.
            # Startup session={} must not flash a Winlogon/recovery renderer.
            "available": 'unlocked' in self.status.get('session', {}),
            "fast_cursor_exclusion": self.status.get("fast_cursor_exclusion") is True,
            "profile": {
                **self.stream_profile(),
                "host_width": self.config.get("host_width", self.config.get("width", STREAM_WIDTH)),
                "host_height": self.config.get("host_height", self.config.get("height", STREAM_HEIGHT)),
                "game_width": self.config.get("game_width", 0),
                "game_height": self.config.get("game_height", 0),
            },
            **self.stream_info,
        }

    async def prepare(self, session: str, client_id=None, *, host_cursor_hidden=False):
        if not self.enabled:
            raise VideoError(self.issue or "stream_off")
        async with self.lock:
            if self.closing or self.warmup_suspended:
                raise RuntimeError('Fast desktop is activating or stopping')
            if host_cursor_hidden and self.status.get("fast_cursor_exclusion") is not True:
                raise VideoError("fast_cursor_mode")
            if self.capture_policy_unknown:
                await self._confirm_current_capture_policy()
            if (self.keep_ready and self.owner_session and self.owner_session != session
                    and (not self.validate_session(self.owner_session)
                         or time.monotonic() - self.last_browser_ping > BROWSER_LEASE_SECONDS)):
                await self._detach_viewer('Previous viewer disconnected')
            if self.owner_session:
                if self.owner_session != session:
                    raise RuntimeError("Another session owns the gaming stream")
                if (self.stream_info.get("host_cursor_hidden") is True) != host_cursor_hidden:
                    await self._detach_viewer("Replacing the cursor capture policy")
                    await self._change_cursor_policy(host_cursor_hidden)
                    self.owner_session = session
                # A replacement renderer/page resumes the existing native lease.
                # Its counters start at zero; do not compare them with the old page.
                self.client_id = client_id
                self.renderer_generation += 1
                self.client_health = {}
                self.health_saved_at = float('-inf')
                self.last_browser_ping = self.last_frame_at = time.monotonic()
                self.frame_count = 0
                self.phase = "ready"
                self.reason = "Reconnecting video without changing the display layout"
                LOG.info("Resuming hardware stream on existing display lease")
                return {**self.public_state(), 'reused_host': self.host_ready,
                        'renderer_generation': self.renderer_generation}
            self.health_history.clear()
            self.owner_session = session
            self.client_id = client_id
            self.last_browser_ping = time.monotonic()
            reused = self.host_ready
            try:
                if not reused:
                    if host_cursor_hidden:
                        await self._prepare_native(True)
                    else:
                        await self._prepare_native()
                elif (self.stream_info.get("host_cursor_hidden") is True) != host_cursor_hidden:
                    await self._change_cursor_policy(host_cursor_hidden)
                self.phase = "ready"
                self.last_browser_ping = time.monotonic()
                self.browser_visible = True
                self.frame_count = 0
                self.last_frame_at = time.monotonic()
                self.reason = "Connecting to ready fast desktop" if reused else "Waiting for the first presented video frame"
                LOG.info("Viewer attached; reused native preparation=%s", reused)
                self.renderer_generation += 1
                return {**self.public_state(), 'reused_host': reused,
                        'renderer_generation': self.renderer_generation}
            except BaseException as exc:
                with contextlib.suppress(Exception):
                    if reused:
                        await self._detach_viewer("Capture replacement failed")
                    else:
                        await self._restore(str(exc))
                raise

    async def _change_cursor_policy(self, hidden):
        """Replace the capture job while preserving the console display lease."""
        self.phase = "preparing"
        self.capture_policy_unknown = True
        try:
            engine = await self.agent("POST", "/capture-policy", {
                "nonce": self.nonce, "host_cursor_hidden": hidden,
            })
            if engine.get("host_cursor_hidden") is not hidden:
                raise VideoError("fast_cursor_mode")
        except BaseException:
            self.phase = "recovery"
            raise
        self.stream_info.update(engine)
        self.capture_policy_unknown = False
        self.issue = None

    async def _confirm_current_capture_policy(self):
        # A control timeout does not prove that the console kept the old mode.
        # Re-read native state before serving either mode again.
        status = await self.agent("GET", "/status")
        if (status.get("cursor_capture_policy") != 1 or status.get("preparing")
                or not status.get("active") or not status.get("engine_alive")
                or type(status.get("host_cursor_hidden")) is not bool
                or not isinstance(status.get("cursor_epoch"), str)
                or type(status.get("host_id")) is not int or type(status.get("app_id")) is not int):
            raise VideoError("fast_cursor_mode")
        for key in ("host_id", "app_id", "host_cursor_hidden", "cursor_epoch"):
            self.stream_info[key] = status[key]
        self.capture_policy_unknown = False

    async def _prepare_native(self, host_cursor_hidden=False):
        """Caller holds lock. Works without any browser/password session."""
        self.nonce = secrets.token_hex(24)
        self.phase = 'preparing'
        self.reason = 'Preparing fast desktop in the background'
        try:
            options = {
                'owner_pid': self.owner_pid, 'nonce': self.nonce,
                'width': self.config.get('host_width', self.config.get('width', STREAM_WIDTH)),
                'height': self.config.get('host_height', self.config.get('height', STREAM_HEIGHT)),
                'game_width': self.config.get('game_width', 0),
                'game_height': self.config.get('game_height', 0),
            }
            if host_cursor_hidden:
                options["host_cursor_hidden"] = True
            self.stream_info = await self.agent('POST', '/prepare', options)
            if host_cursor_hidden and self.stream_info.get("host_cursor_hidden") is not True:
                raise VideoError("fast_cursor_mode")
        except (OSError, asyncio.TimeoutError) as exc:
            failure = VideoError("native_timeout" if isinstance(exc, asyncio.TimeoutError) else "agent_unavailable")
            self.set_issue(failure.code)
            raise failure from exc
        except VideoError as exc:
            self.set_issue(exc.code)
            raise
        self.issue = None
        timings = self.stream_info.get('prepare_timings_ms', {})
        LOG.info('Native fast desktop ready; viewer_present=%s engine_ms=%s display_ms=%s',
                 bool(self.owner_session), timings.get('engine'), timings.get('display'))
        self.phase = 'ready'
        self.reason = 'Fast desktop ready; waiting for a viewer'
        self.warm_failures = 0
        self.next_warm_attempt = 0.0

    async def _keep_warm(self):
        if (not self.keep_ready or self.closing or self.warmup_suspended or self.host_ready
                or self.lock.locked() or time.monotonic() < self.next_warm_attempt):
            return
        async with self.lock:
            if self.host_ready or self.closing:
                return
            try:
                await self._prepare_native()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.warm_failures += 1
                self.next_warm_attempt = time.monotonic() + min(30, 2 ** min(self.warm_failures, 5))
                with contextlib.suppress(Exception):
                    await self._restore('Fast desktop prewarm retry: ' + str(exc)[:160])

    async def _detach_viewer(self, reason):
        """Revoke all viewer capabilities without releasing the native lease."""
        had_viewer = self.owner_session is not None
        self.owner_session = self.client_id = None
        self.client_health = {}
        if had_viewer:
            self._save_health({'active': False, 'samples': list(self.health_history)})
        self.frame_count = 0
        socket = getattr(self, 'active_socket', None)
        self.active_socket = None
        if socket is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(socket.close(code=1001, message=b'Viewer detached'), 1.5)
        # Cursor/microphone relays recheck viewer identity every <=1 second.
        self.phase = 'ready' if self.host_ready else 'recovery'
        self.reason = reason

    def ping(
        self, session: str, presented: bool = False, visible: bool = True, frame_count: int = 0,
        client_id=None, health=None,
    ):
        if session != self.owner_session:
            raise RuntimeError("No matching gaming lease")
        if client_id != self.client_id:
            return  # A late heartbeat from the replaced page must not affect it.
        self.last_browser_ping = time.monotonic()
        if health is not None:
            self.client_health = sanitize_health(health)
            self.client_health_at = time.monotonic()
            if self.client_health:
                self.health_history.append({'received_at': time.time(), 'metrics': self.client_health})
            if self.client_health and self.client_health_at - self.health_saved_at >= 5:
                self._save_health({'active': True, 'received_at': time.time(),
                                   'metrics': self.client_health, 'samples': list(self.health_history)})
                self.health_saved_at = self.client_health_at
        self.browser_visible = visible
        if frame_count > self.frame_count:
            self.frame_count = frame_count
            self.last_frame_at = time.monotonic()
        if presented and self.frame_count:
            self.phase = "streaming"
            self.reason = "Hardware video active"

    def _save_health(self, value):
        # One small replace-in-place diagnostic, never an unbounded session log.
        # Optional telemetry must never break heartbeat/input/media recovery.
        # Disk/antivirus stalls must not block the gateway's media/input loop.
        # Coalesce pending writes: at most one worker and one latest snapshot.
        self.health_pending = value
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self.health_task is None or self.health_task.done():
            self.health_task = loop.create_task(self._flush_health())

    async def _flush_health(self):
        while self.health_pending is not None:
            value, self.health_pending = self.health_pending, None
            with contextlib.suppress(OSError):
                await asyncio.to_thread(atomic_json, self.root / 'logs/runtime/client-health.json', value)

    async def restore(self, session: str | None = None, reason="Returned to recovery", *,
                      client_id=None):
        async with self.lock:
            if (
                session is not None
                and self.owner_session is not None
                and session != self.owner_session
            ):
                raise RuntimeError("No matching gaming lease")
            if session is not None and client_id != self.client_id:
                return
            if session is not None and self.keep_ready and not self.closing:
                await self._detach_viewer(reason)
                return
            await self._restore(reason)

    async def _restore(self, reason):
        if self.owner_session:
            LOG.info("Releasing hardware/display lease: %s", reason)
        try:
            await self._detach_viewer(reason)
            if self.nonce and self.client:
                await self.agent("POST", "/restore", {"nonce": self.nonce})
        finally:
            self.owner_session = self.nonce = None
            self.client_id = None
            self.stream_info = {}
            self.capture_policy_unknown = False
            self.phase = "recovery"
            self.reason = reason

    async def check_once(self):
        """Control-plane glitches are not an instruction to reset the monitors."""
        if self.closing or self.warmup_suspended:
            return
        try:
            status = await self.agent("GET", "/status")
            self.status = status
            if self.nonce and status.get('display'):
                self.stream_info['display'] = status['display']
            self.ipc_failed_at = None
            # Source upgrades take effect on the user's next launcher restart.
            # Never replace a worker while it or this gateway owns a stream.
            if (not status.get("cursor_protocol") or status.get("display_protocol", 0) < 3) and status.get("active") is False and not self.nonce and not self.owner_session:
                await self.ensure_console_agent(restart=True)
                self.status = {}
                self.reason = "Updating idle console worker for cursor/display support"
                return
            session = status.get("session", {})
            if session.get("worker_session") is not None and session.get(
                "worker_session"
            ) != session.get("session_id"):
                if self.nonce and not self.lock.locked():
                    await self.restore(reason="Windows console session changed")
                await self.ensure_console_agent(restart=True)
                self.status = {}
                self.set_issue("agent_session")
                return
            native_issue = status.get("video_issue")
            if native_issue not in ISSUES:
                native_issue = None
            if session.get("unlocked") is False and not self.nonce:
                self.set_issue(native_issue or "desktop_locked")
            elif self.issue and (self.issue.startswith("agent_") or self.issue in {"desktop_locked", "display_probe"}):
                self.issue = None
            if self.nonce:
                reason = None
                if not session.get('unlocked'):
                    reason = 'Windows login / protected desktop'
                elif status.get('engine_alive') is False or status.get('active') is False:
                    reason = status.get('error') or 'Native video engine exited'
                if reason and not self.lock.locked():
                    self.set_issue("desktop_locked" if not session.get("unlocked") else
                                   native_issue or "native_exit")
                    await self.restore(reason=reason)
                    self.next_warm_attempt = time.monotonic() + 2
                    return
                # Renew even with no viewer, but never after a safety failure.
                await self.agent('POST', '/heartbeat', {'nonce': self.nonce})
            if self.owner_session:
                reason = None
                if not self.validate_session(self.owner_session):
                    reason = "Bridge password session expired"
                elif time.monotonic() - self.last_browser_ping > (
                    STARTUP_GRACE_SECONDS if self.phase == "preparing" else BROWSER_LEASE_SECONDS
                ):
                    reason = "Browser heartbeat absent for 30 seconds"
                elif not session.get("unlocked"):
                    reason = "Windows login / protected desktop"
                elif self.phase in {"ready", "streaming"} and not status.get("engine_alive"):
                    reason = status.get("error") or "Native video engine exited"
                # Frame progress is handled by the browser's renderer retry. Hidden
                # tabs may intentionally stop presenting frames. Neither condition
                # should release a healthy native display lease.
                if reason and not self.lock.locked():
                    if self.keep_ready and reason in {
                            'Bridge password session expired', 'Browser heartbeat absent for 30 seconds'}:
                        async with self.lock:
                            await self._detach_viewer(reason)
                    else:
                        await self.restore(reason=reason)
            if session.get('unlocked') and not self.nonce and status.get('active') is False:
                await self._keep_warm()
        except Exception as exc:
            if not self.nonce and not self.owner_session and console_user_present() is False:
                self.ipc_failed_at = None
                self.status = {'session': {'unlocked': False}}
                self.phase = 'recovery'
                self.set_issue('desktop_locked')
                return
            now = time.monotonic()
            if self.ipc_failed_at is None:
                self.ipc_failed_at = now
                LOG.warning("Console IPC interrupted; preserving lease during recovery: %s", exc)
            if self.nonce and now - self.ipc_failed_at < IPC_GRACE_SECONDS:
                # A lost status response must not also suppress the independent
                # authenticated native heartbeat. This remains bounded by the
                # existing IPC grace; never renew an indefinitely unknown host.
                with contextlib.suppress(Exception):
                    await self.agent('POST', '/heartbeat', {'nonce': self.nonce})
            if not self.nonce:
                # Cold unlocked startup should not wait out the active-stream
                # grace period before starting its missing interactive task.
                self.status = {}
            if not self.nonce or now - self.ipc_failed_at >= IPC_GRACE_SECONDS:
                self.status = {}
                if self.issue not in {"agent_task_missing", "agent_task_disabled", "agent_task_other"}:
                    self.set_issue(exc.code if isinstance(exc, VideoError) else "agent_unavailable")
                if self.nonce and not self.lock.locked():
                    with contextlib.suppress(Exception):
                        await self.restore(reason=self.reason)
                await self.ensure_console_agent()

    async def _watch(self):
        while True:
            await self.check_once()
            await asyncio.sleep(1)

    async def ensure_console_agent(self, restart=False):
        """Recover the installed owned task without prompts or elevation.

        Before login the interactive task cannot run; VNC remains available.
        After login, retries also recover a missed logon trigger.
        """
        now = time.monotonic()
        if os.name != "nt" or now - self.last_agent_restart < 15:
            return
        self.last_agent_restart = now

        task = await asyncio.to_thread(console_task_state, self.root)
        issue = {"Missing": "agent_task_missing", "Disabled": "agent_task_disabled",
                 "Different installation or user": "agent_task_other"}.get(task)
        if issue:
            self.set_issue(issue)
            return
        if task not in {"Ready", "Running", "Queued"}:
            return

        def start_task():
            task_name = os.environ.get("PREVNC_CONSOLE_TASK") or "PreVNC-ConsoleAgent"
            commands = [["schtasks.exe", "/Run", "/TN", task_name]]
            if restart:
                commands.insert(0, ["schtasks.exe", "/End", "/TN", task_name])
            for command in commands:
                subprocess.run(
                    command,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=8,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if restart and command[1] == "/End":
                    time.sleep(1)

        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            await asyncio.to_thread(start_task)

    async def close(self):
        self.closing = True
        for release in self.pending_releases:
            release.cancel()
        await asyncio.gather(*self.pending_releases, return_exceptions=True)
        self.pending_releases.clear()
        if self.task:
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.task
        try:
            await self.restore(reason="Launcher stopped")
        finally:
            if self.client:
                await self.client.close()
            if self.health_task:
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(asyncio.shield(self.health_task), 1)
