from __future__ import annotations

import asyncio
import base64
import html
import hashlib
import hmac
import json
import logging
import secrets
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from aiohttp import ClientError, ClientSession, ClientTimeout, DummyCookieJar, WSMsgType, web

from .config import Settings, load_settings
from .display import console_display_state
from .rfb import RfbAuthError, RfbBackend, RfbCursorPolicyError, RfbError, cursor_excluded_server_init
from .streaming import StreamingController
from .microphone_channel import relay_microphone
from .media_relay import MediaRelay
from .video_status import BROWSER_ISSUES, ISSUES, record_issue

LOG = logging.getLogger("pre_vnc.gateway")
COOKIE_NAME = "__Host-pre-vnc"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


class SessionStore:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.signing_key = secrets.token_bytes(32)
        self.sessions: dict[str, dict[str, float]] = {}
        self.active_session: str | None = None
        self.active_vnc_connections = 0
        self.vnc_issue: str | None = None

    def issue(self) -> str:
        now = time.time()
        session_id = secrets.token_urlsafe(24)
        self.sessions[session_id] = {"created": now, "last_input": now}
        payload = _b64(json.dumps({"id": session_id}).encode("utf-8"))
        signature = _b64(hmac.new(self.signing_key, payload.encode("ascii"), hashlib.sha256).digest())
        return f"{payload}.{signature}"

    def validate(self, token: str | None) -> str | None:
        if not token or "." not in token:
            return None
        payload, signature = token.rsplit(".", 1)
        expected = _b64(hmac.new(self.signing_key, payload.encode("ascii"), hashlib.sha256).digest())
        if not hmac.compare_digest(signature, expected):
            return None
        try:
            session_id = json.loads(_unb64(payload))["id"]
            state = self.sessions[session_id]
        except (KeyError, ValueError, json.JSONDecodeError):
            return None
        now = time.time()
        if now - state["created"] > self.settings.absolute_seconds:
            self.sessions.pop(session_id, None)
            return None
        if now - state["last_input"] > self.settings.idle_seconds:
            self.sessions.pop(session_id, None)
            return None
        return session_id

    def record_input(self, session_id: str) -> None:
        if session_id in self.sessions:
            self.sessions[session_id]["last_input"] = time.time()

    def valid_id(self, session_id: str) -> bool:
        state = self.sessions.get(session_id)
        return bool(state and time.time() - state["created"] <= self.settings.absolute_seconds
                    and time.time() - state["last_input"] <= self.settings.idle_seconds)

    def claim_vnc(self, session_id: str) -> bool:
        if self.active_session not in (None, session_id):
            return False
        self.active_session = session_id
        self.active_vnc_connections += 1
        return True

    def release_vnc(self) -> None:
        self.active_vnc_connections -= 1
        if not self.active_vnc_connections:
            self.active_session = None


class LoginThrottle:
    MAX_FAILURES = 3
    WINDOW_SECONDS = 30

    def __init__(self) -> None:
        self.failures: dict[str, deque[float]] = defaultdict(deque)

    def allowed(self, client: str) -> bool:
        now = time.time()
        attempts = self.failures[client]
        while attempts and now - attempts[0] >= self.WINDOW_SECONDS:
            attempts.popleft()
        return len(attempts) < self.MAX_FAILURES

    def failed(self, client: str) -> int:
        self.failures[client].append(time.time())
        return len(self.failures[client])

    def success(self, client: str) -> None:
        self.failures.pop(client, None)


SETTINGS_KEY = web.AppKey("settings", Settings)
SESSIONS_KEY = web.AppKey("sessions", SessionStore)
THROTTLE_KEY = web.AppKey("throttle", LoginThrottle)
STREAMING_KEY = web.AppKey("streaming", StreamingController)
STREAM_ASSETS_KEY = web.AppKey("stream_assets", ClientSession)


def _client_ip(request: web.Request) -> str:
    return request.headers.get("CF-Connecting-IP") or request.remote or "unknown"


def _safe_origin(request: web.Request) -> bool:
    origin = request.headers.get("Origin")
    if not origin:
        return False
    host = request.host
    if origin == f"https://{host}":
        return True
    return host.startswith(("127.0.0.1", "localhost")) and origin == f"http://{host}"


def _secure_cookie(request: web.Request) -> bool:
    """Permit local HTTP browser verification; all tunneled hosts keep Secure cookies."""
    return not request.host.startswith(("127.0.0.1", "localhost"))


def _cookie_name(request: web.Request) -> str:
    return COOKIE_NAME if _secure_cookie(request) else "pre-vnc-local"


def _session(request: web.Request) -> str | None:
    return request.app[SESSIONS_KEY].validate(request.cookies.get(_cookie_name(request)))


async def _require_session(request: web.Request) -> str:
    session_id = _session(request)
    if session_id is None:
        raise web.HTTPFound("/login")
    return session_id


def _login_page(request: web.Request, *, status: int = 200, error: str = "") -> web.Response:
    path = request.app[SETTINGS_KEY].web_dir / "login.html"
    text = path.read_text(encoding="utf-8").replace("{{ERROR}}", html.escape(error))
    return web.Response(text=text, content_type="text/html", status=status)


def _html(path: Path) -> web.Response:
    return web.Response(text=path.read_text(encoding="utf-8"), content_type="text/html")


GATEWAY_ID = web.AppKey("gateway_id", str)


async def login_get(request: web.Request) -> web.Response:
    if _session(request):
        raise web.HTTPFound("/desktop")
    response = _login_page(request)
    response.headers["X-Remote-Desktop-Gateway"] = request.app[GATEWAY_ID]
    response.headers["Cache-Control"] = "no-store"
    return response


async def login_post(request: web.Request) -> web.Response:
    settings: Settings = request.app[SETTINGS_KEY]
    throttle: LoginThrottle = request.app[THROTTLE_KEY]
    client = _client_ip(request)
    if not throttle.allowed(client):
        return _login_page(
            request,
            status=429,
            error="Too many failed attempts. Try again in 30 seconds.",
        )
    form = await request.post()
    candidate = str(form.get("password", ""))
    if not hmac.compare_digest(candidate.encode("utf-8"), settings.gateway_password.encode("utf-8")):
        attempts = throttle.failed(client)
        if attempts >= LoginThrottle.MAX_FAILURES:
            return _login_page(
                request,
                status=429,
                error="Too many failed attempts. Try again in 30 seconds.",
            )
        remaining = LoginThrottle.MAX_FAILURES - attempts
        return _login_page(
            request,
            status=401,
            error=f"Incorrect bridge password. {remaining} attempt{'s' if remaining != 1 else ''} remaining.",
        )
    throttle.success(client)
    response = web.HTTPFound("/desktop")
    response.set_cookie(_cookie_name(request), request.app[SESSIONS_KEY].issue(), httponly=True,
                        secure=_secure_cookie(request),
                        samesite="Strict", path="/")
    raise response


async def desktop(request: web.Request) -> web.Response:
    await _require_session(request)
    response = _html(request.app[SETTINGS_KEY].web_dir / "desktop.html")
    response.headers["Cache-Control"] = "no-store"
    return response


async def authenticated_static(request: web.Request) -> web.StreamResponse:
    await _require_session(request)
    root: Path = request.app[SETTINGS_KEY].web_dir / "assets"
    filename = request.match_info["filename"]
    target = (root / filename).resolve()
    if root.resolve() not in target.parents or not target.is_file():
        raise web.HTTPNotFound()
    return web.FileResponse(target, headers={"Cache-Control": "no-cache"})


async def public_static(request: web.Request) -> web.StreamResponse:
    root: Path = request.app[SETTINGS_KEY].web_dir / "public"
    filename = request.match_info["filename"]
    target = (root / filename).resolve()
    if root.resolve() not in target.parents or not target.is_file():
        raise web.HTTPNotFound()
    return web.FileResponse(target)


async def novnc_static(request: web.Request) -> web.StreamResponse:
    await _require_session(request)
    root: Path = request.app[SETTINGS_KEY].novnc_dir.resolve()
    relative = request.match_info["filename"]
    target = (root / relative).resolve()
    if root not in target.parents or not target.is_file():
        raise web.HTTPNotFound()
    return web.FileResponse(target)


async def diagnostic(request: web.Request) -> web.Response:
    await _require_session(request)
    if not _safe_origin(request):
        raise web.HTTPForbidden(text="origin mismatch")
    body: dict[str, Any] = await request.json()
    code = body.get("code")
    if isinstance(code, str) and code in BROWSER_ISSUES:
        record_issue(code)
    return web.json_response({"recorded": True})


def _bridge_state(request: web.Request, session: str) -> dict:
    sessions = request.app[SESSIONS_KEY]
    issue = "vnc_busy" if sessions.active_session not in (None, session) else sessions.vnc_issue
    return {**request.app[STREAMING_KEY].public_state(), "vnc_issue": ISSUES.get(issue)}


async def bridge_state(request: web.Request) -> web.Response:
    session = await _require_session(request)
    return web.json_response(_bridge_state(request, session), headers={"Cache-Control": "no-store"})


async def bridge_cursor(request: web.Request) -> web.StreamResponse:
    session = await _require_session(request)
    controller = request.app[STREAMING_KEY]
    client_id = request.query.get('client_id')
    if not _safe_origin(request) or session != controller.owner_session or client_id != controller.client_id:
        raise web.HTTPForbidden(text='Active stream owner required')
    if controller.client is None:
        raise web.HTTPServiceUnavailable()
    ws = web.WebSocketResponse(heartbeat=5, max_msg_size=512)
    base = f"http://127.0.0.1:{controller.config.get('agent_port', 6082)}/cursor"
    try:
        async with controller.client.ws_connect(base, heartbeat=5, max_msg_size=512) as upstream:
            await ws.prepare(request)
            receive = asyncio.create_task(ws.receive())
            try:
                while not ws.closed and not receive.done():
                    if (not request.app[SESSIONS_KEY].valid_id(session)
                            or session != controller.owner_session or client_id != controller.client_id):
                        break
                    try:
                        message = await asyncio.wait_for(upstream.receive(), 1)
                    except asyncio.TimeoutError:
                        continue
                    if message.type == WSMsgType.TEXT:
                        await asyncio.wait_for(ws.send_str(message.data), 1)
                    elif message.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.ERROR):
                        break
            finally:
                receive.cancel()
                await asyncio.gather(receive, return_exceptions=True)
    except (OSError, asyncio.TimeoutError, ClientError):
        if not ws.prepared:
            raise web.HTTPServiceUnavailable()
    finally:
        if ws.prepared:
            await ws.close()
    return ws


async def bridge_microphone(request: web.Request) -> web.StreamResponse:
    session = await _require_session(request)
    controller = request.app[STREAMING_KEY]
    client_id = request.query.get('client_id')

    def valid():
        return (bool(client_id) and request.app[SESSIONS_KEY].valid_id(session)
                and session == controller.owner_session and client_id == controller.client_id)

    if not _safe_origin(request) or not valid():
        raise web.HTTPForbidden(text='Active stream owner required')
    return await relay_microphone(request, controller, session, valid)


async def bridge_action(request: web.Request) -> web.Response:
    session = await _require_session(request)
    if not _safe_origin(request):
        raise web.HTTPForbidden(text="origin mismatch")
    controller = request.app[STREAMING_KEY]
    operation = request.match_info["operation"]
    try:
        if operation == "start":
            body = await request.json() if request.can_read_body else {}
            client_id = body.get("client_id")
            if client_id is not None and (not isinstance(client_id, str) or len(client_id) > 80):
                raise web.HTTPBadRequest(text="Invalid client identifier")
            hidden = body.get("host_cursor_hidden", False)
            if type(hidden) is not bool:
                raise web.HTTPBadRequest(text="Invalid host cursor mode")
            result = await (controller.prepare(session, client_id, host_cursor_hidden=True)
                            if hidden else controller.prepare(session, client_id))
        elif operation == "heartbeat":
            body = await request.json()
            if body.get("input"):
                request.app[SESSIONS_KEY].record_input(session)
            controller.ping(session, presented=body.get("presented", False), visible=body.get("visible", True),
                            frame_count=max(0, min(2**53, int(body.get("frame_count", 0)))),
                            client_id=body.get("client_id"), health=body.get('health'))
            result = {"ok": True, "state": _bridge_state(request, session)}
        elif operation == "stop":
            body = await request.json() if request.can_read_body else {}
            await controller.restore(session, client_id=body.get("client_id"))
            result = controller.public_state()
        elif operation == 'task-view':
            body = await request.json()
            if (session != controller.owner_session or not body.get('client_id')
                    or body.get('client_id') != controller.client_id or not controller.nonce):
                raise web.HTTPForbidden(text='Active stream owner required')
            result = await controller.agent('POST', '/task-view', {'nonce': controller.nonce})
            request.app[SESSIONS_KEY].record_input(session)
        else:
            raise web.HTTPNotFound()
    except (RuntimeError, OSError) as exc:
        raise web.HTTPServiceUnavailable(text=str(exc)) from exc
    return web.json_response(result, headers={"Cache-Control": "no-store"})


async def stream_proxy(request: web.Request) -> web.StreamResponse:
    """Narrow authenticated proxy. Public clients never see setup/admin APIs."""
    session = await _require_session(request)
    controller = request.app[STREAMING_KEY]
    if not controller.enabled:
        raise web.HTTPNotFound()
    path = request.match_info["path"]
    if ".." in path or "\\" in path or path.startswith("/"):
        raise web.HTTPNotFound()
    is_socket = path == "api/host/stream"
    allowed = (path == "config.js" or (not path.startswith("api/") and
               Path(path).suffix in {".js", ".css", ".wasm", ".json", ".svg", ".png", ".woff2"}))
    if not (allowed or is_socket) or request.method != "GET":
        raise web.HTTPForbidden(text="Only streaming assets and signaling are published")
    backend = controller.config["backend"] + "/stream/" + path
    headers = {"X-PreVNC-User": controller.config.get("identity", "bridge")}
    if is_socket:
        client_id = request.query.get("client_id")
        generation = request.query.get("generation")

        def authorized():
            if (not request.app[SESSIONS_KEY].valid_id(session) or session != controller.owner_session
                    or controller.capture_policy_unknown or controller.phase == "preparing"):
                return False
            if client_id is None and generation is None:
                return controller.stream_info.get("host_cursor_hidden") is not True
            return (bool(client_id) and client_id == controller.client_id and
                    generation == str(controller.renderer_generation))

        if not _safe_origin(request) or not authorized():
            raise web.HTTPForbidden(text="same-origin active gaming lease required")
        if getattr(controller, "active_socket", None) is not None:
            # The authenticated owner may replace a half-open socket after a
            # network change/reload. Other password sessions are rejected above.
            await controller.active_socket.close(code=1001, message=b"Replaced by owner")
        if not authorized():
            raise web.HTTPForbidden(text="Renderer lease changed")
        # H264/Opus are already compressed. Deflate adds CPU/latency without
        # improving stream quality; no transport-control frames are repurposed.
        ws = web.WebSocketResponse(heartbeat=15, max_msg_size=32 * 1024 * 1024, compress=False)
        await ws.prepare(request)
        if not authorized():
            await ws.close(code=1008, message=b"Renderer lease changed")
            return ws
        controller.active_socket = ws
        relay = MediaRelay()
        controller.active_relay = relay
        try:
            async with ClientSession(headers=headers) as client:
                # Pinned Moonlight's signaling endpoint does not answer WS
                # control-frame PINGs. aiohttp heartbeat=15 killed healthy
                # WebRTC streams ~25s later with "No PONG received". Keep
                # browser ping/pong above; local process + lease health is
                # monitored separately by the controller/console agent.
                async with asyncio.timeout(5):
                    upstream = await client.ws_connect(backend, max_msg_size=32 * 1024 * 1024, compress=0)
                async with upstream:
                    async def browser_to_backend():
                        async for message in ws:
                            if not authorized():
                                return
                            if message.type == WSMsgType.TEXT:
                                value = json.loads(message.data)
                                if "Init" in value:
                                    init = value["Init"]
                                    if (init.get("host_id") != controller.stream_info.get("host_id")
                                            or init.get("app_id") != controller.stream_info.get("app_id")):
                                        raise RuntimeError("Stream target mismatch")
                                    init["video_frame_queue_size"] = 2 if init.get("video_frame_queue_size") == 2 else 1
                                    init["audio_sample_queue_size"] = 8 if init.get("audio_sample_queue_size") == 8 else 4
                                if "StartStream" in value:
                                    options = value["StartStream"]["settings"]
                                    profile = controller.stream_profile()
                                    low_resolution = (options.get("width"), options.get("height")) == (1280, 720)
                                    width, height = (1280, 720) if low_resolution else (profile["width"], profile["height"])
                                    bitrate = min(profile["bitrate"], 8000) if low_resolution else profile["bitrate"]
                                    options.update(fps=profile["fps"], width=width,
                                                   height=height, bitrate_kbps=bitrate,
                                                   hdr=False)
                                await upstream.send_str(json.dumps(value))
                            elif message.type == WSMsgType.BINARY:
                                if relay.consume_echo(message.data):
                                    continue
                                await upstream.send_bytes(message.data)
                    async def backend_to_browser():
                        async for message in upstream:
                            if not authorized():
                                return
                            if message.type == WSMsgType.TEXT:
                                relay.offer(message.data)
                            elif message.type == WSMsgType.BINARY:
                                relay.offer(message.data)
                    tasks = [asyncio.create_task(browser_to_backend()), asyncio.create_task(backend_to_browser()),
                             asyncio.create_task(relay.send(ws.send_bytes, ws.send_str)),
                             asyncio.create_task(relay.monitor(upstream.send_bytes))]
                    try:
                        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                        for task in done:
                            task.result()
                    finally:
                        LOG.info("Video socket relay ended: browser_code=%s upstream_code=%s browser_error=%s upstream_error=%s",
                                 ws.close_code, upstream.close_code, ws.exception(), upstream.exception())
                        for task in tasks:
                            task.cancel()
                        await asyncio.gather(*tasks, return_exceptions=True)
        except Exception:
            record_issue("fast_signal")
        finally:
            LOG.info("Encoded socket relay summary: %s", relay.snapshot())
            relay.close()
            if getattr(controller, "active_relay", None) is relay:
                controller.active_relay = None
            if getattr(controller, "active_socket", None) is ws:
                controller.active_socket = None
                # Browser lease expiry handles abandoned pages. Signaling loss
                # alone must not tear down healthy engines or bounce the monitors.
                LOG.info("Video signaling closed; retaining display lease for browser reconnect")
            await ws.close()
        return ws
    for name in ("If-None-Match", "If-Modified-Since"):
        if name in request.headers:
            headers[name] = request.headers[name]
    try:
        async with request.app[STREAM_ASSETS_KEY].get(backend, headers=headers, allow_redirects=False) as response:
            asset_headers = {"Cache-Control": "private, no-cache"}
            for name in ("Content-Type", "ETag", "Last-Modified"):
                if name in response.headers:
                    asset_headers[name] = response.headers[name]
            return web.Response(body=await response.read(), status=response.status, headers=asset_headers)
    except (ClientError, OSError, asyncio.TimeoutError) as exc:
        raise web.HTTPServiceUnavailable(text="Gaming engine is unavailable") from exc


async def _wait_for_console_transition(initial: tuple[int, str] | None) -> None:
    while True:
        await asyncio.sleep(1)
        state = console_display_state()
        if state is not None:
            if initial is not None and state != initial:
                return
            initial = state


async def websocket(request: web.Request) -> web.WebSocketResponse:
    session_id = _session(request)
    if session_id is None or not _safe_origin(request):
        raise web.HTTPForbidden(text="valid same-origin session required")
    cursor_mode = request.query.get("cursor", "visible")
    if cursor_mode not in {"visible", "hidden"}:
        raise web.HTTPBadRequest(text="invalid cursor mode")
    sessions: SessionStore = request.app[SESSIONS_KEY]
    ws = web.WebSocketResponse(heartbeat=20, max_msg_size=32 * 1024 * 1024)
    backend = RfbBackend(request.app[SETTINGS_KEY].vnc_host, request.app[SETTINGS_KEY].vnc_port,
                         request.app[SETTINGS_KEY].vnc_password)
    if not sessions.claim_vnc(session_id):
        record_issue("vnc_busy")
        raise web.HTTPConflict(text="another desktop session is active")
    authenticating = True
    try:
        await ws.prepare(request)
        console_at_connect = console_display_state()
        await asyncio.wait_for(backend.connect_and_authenticate(), timeout=10)
        assert backend.reader is not None and backend.writer is not None
        # Present a normal RFB 3.8 server with "None" security to noVNC. The gateway
        # has already authenticated the backend and only relays a private loopback stream.
        await ws.send_bytes(b"RFB 003.008\n")
        message = await ws.receive(timeout=10)
        if message.type in {WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED}:
            return ws
        if message.type is not WSMsgType.BINARY or message.data != b"RFB 003.008\n":
            raise RfbError("browser did not negotiate RFB 3.8")
        await ws.send_bytes(b"\x01\x01")
        message = await ws.receive(timeout=10)
        if message.type in {WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED}:
            return ws
        if message.type is not WSMsgType.BINARY or message.data != b"\x01":
            raise RfbError("browser did not choose bridge security")
        await ws.send_bytes(b"\x00\x00\x00\x00")
        authenticating = False
        if cursor_mode == "hidden":
            message = await ws.receive(timeout=10)
            if message.type in {WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED}:
                return ws
            if message.type is not WSMsgType.BINARY or message.data not in (b"\x00", b"\x01"):
                raise RfbError("browser did not initialize RFB")
            backend.writer.write(message.data)
            await backend.writer.drain()
            init = await asyncio.wait_for(cursor_excluded_server_init(backend.reader), timeout=10)
            await ws.send_bytes(init)
        sessions.vnc_issue = None

        async def browser_to_vnc() -> None:
            async for message in ws:
                if message.type is WSMsgType.BINARY:
                    backend.writer.write(message.data)
                    await backend.writer.drain()
                    sessions.record_input(session_id)
                elif message.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.ERROR):
                    return

        async def vnc_to_browser() -> None:
            while True:
                chunk = await backend.reader.read(64 * 1024)
                if not chunk:
                    return
                await ws.send_bytes(chunk)

        left = asyncio.create_task(browser_to_vnc())
        right = asyncio.create_task(vnc_to_browser())
        transition = asyncio.create_task(_wait_for_console_transition(console_at_connect))
        tasks = (left, right, transition)
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            pending = [task for task in tasks if not task.done()]
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            exception = task.exception()
            if exception is not None:
                raise exception
        if transition in done and not ws.closed:
            # UltraVNC can leave the old socket open while its desktop changes.
            await ws.close(code=1012, message=b"Windows console changed")
        elif right in done and not ws.closed:
            # UltraVNC deliberately replaces its desktop-side process when
            # Windows switches between Winlogon and a user's desktop. Close
            # the browser socket immediately so desktop.js starts its one-
            # second reconnect loop instead of remaining stuck on Connecting.
            sessions.vnc_issue = "vnc_ended"
            record_issue(sessions.vnc_issue)
            await ws.close(code=1012, message=b"VNC backend restarted")
    except (OSError, asyncio.IncompleteReadError, RfbError) as exc:
        if not ws.prepared:
            raise
        if isinstance(exc, RfbAuthError):
            code = "vnc_auth"
        elif isinstance(exc, RfbCursorPolicyError):
            code = "vnc_cursor_mode"
        elif isinstance(exc, TimeoutError):
            code = "vnc_timeout"
        elif authenticating and isinstance(exc, OSError):
            code = "vnc_unavailable"
        else:
            code = "vnc_protocol"
        if sessions.vnc_issue != code:
            record_issue(code)
        sessions.vnc_issue = code
        await ws.close(code=1011, message=ISSUES[code].encode())
    finally:
        try:
            await backend.close()
        finally:
            sessions.release_vnc()
    return ws


def create_app(settings: Settings, controller: StreamingController | None = None) -> web.Application:
    app = web.Application()
    app[SETTINGS_KEY] = settings
    app[GATEWAY_ID] = secrets.token_hex(24)
    app[SESSIONS_KEY] = SessionStore(settings)
    app[THROTTLE_KEY] = LoginThrottle()
    app[STREAMING_KEY] = controller or StreamingController(settings.project_root)
    app[STREAMING_KEY].validate_session = app[SESSIONS_KEY].valid_id

    async def streaming_lifetime(app):
        async with ClientSession(timeout=ClientTimeout(total=15), cookie_jar=DummyCookieJar()) as assets:
            app[STREAM_ASSETS_KEY] = assets
            await app[STREAMING_KEY].start()
            try:
                yield
            finally:
                socket = getattr(app[STREAMING_KEY], "active_socket", None)
                if socket:
                    await socket.close(code=1001, message=b"Launcher stopped")
                await app[STREAMING_KEY].close()

    app.cleanup_ctx.append(streaming_lifetime)
    app.router.add_get("/", login_get)
    app.router.add_get("/login", login_get)
    app.router.add_post("/login", login_post)
    app.router.add_get("/desktop", desktop)
    app.router.add_post("/api/diagnostic", diagnostic)
    app.router.add_get("/api/bridge/state", bridge_state)
    app.router.add_get("/api/bridge/cursor", bridge_cursor)
    app.router.add_get("/api/bridge/microphone", bridge_microphone)
    app.router.add_post("/api/bridge/{operation}", bridge_action)
    app.router.add_route("*", "/stream/{path:.*}", stream_proxy)
    app.router.add_get("/websockify", websocket)
    app.router.add_get("/public/{filename}", public_static)
    app.router.add_get("/assets/{filename}", authenticated_static)
    app.router.add_get("/novnc/{filename:.*}", novnc_static)
    return app


def main() -> None:
    import argparse
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=6080)
    parser.add_argument("--project-root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    settings = load_settings(args.project_root)
    settings = Settings(**{**settings.__dict__, "host": args.host, "port": args.port})
    web.run_app(create_app(settings), host=settings.host, port=settings.port)


if __name__ == "__main__":
    main()
