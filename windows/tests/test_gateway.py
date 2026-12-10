import asyncio
import struct
from pathlib import Path
from types import SimpleNamespace

from aiohttp import ClientConnectionError, WSServerHandshakeError, WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from pre_vnc.config import Settings
from pre_vnc.gateway import create_app, SESSIONS_KEY, STREAMING_KEY
from pre_vnc.rfb import vnc_auth_response
from pre_vnc.video_status import ISSUES


async def test_heartbeat_returns_current_state_to_the_viewer(tmp_path):
    app = create_app(Settings(tmp_path, "fixture", "fixture8"))
    token = app[SESSIONS_KEY].issue()
    controller = app[STREAMING_KEY]
    controller.owner_session = app[SESSIONS_KEY].validate(token)
    controller.client_id = "fixture-viewer"
    async with TestClient(TestServer(app)) as client:
        controller.status = {"session": {"unlocked": False}}
        origin = str(client.make_url("")).rstrip("/")
        response = await client.post("/api/bridge/heartbeat",
            headers={"Origin": origin, "Cookie": f"pre-vnc-local={token}"},
            json={"client_id": "fixture-viewer"})
        assert response.status == 200
        result = await response.json()
        assert result["ok"] is True
        assert result["state"]["available"] is True
        assert result["state"]["unlocked"] is False
        assert result["state"] == await (await client.get("/api/bridge/state",
            headers={"Cookie": f"pre-vnc-local={token}"})).json()


async def test_failed_websocket_upgrade_releases_the_recovery_viewer(tmp_path, monkeypatch):
    async def drop_upgrade(socket, request):
        request.transport.abort()
        raise ConnectionResetError

    monkeypatch.setattr(web.WebSocketResponse, "prepare", drop_upgrade)
    app = create_app(Settings(tmp_path, "fixture", "fixture8"))
    sessions = app[SESSIONS_KEY]
    token = sessions.issue()
    async with TestClient(TestServer(app)) as client:
        with pytest.raises(ClientConnectionError):
            await client.ws_connect(
                "/websockify", origin=str(client.make_url("")).rstrip("/"),
                headers={"Cookie": f"pre-vnc-local={token}"},
            )
        assert sessions.active_session is None


async def test_overlapping_recovery_sockets_hold_the_same_viewer_lease(tmp_path, monkeypatch):
    closed = asyncio.Queue()

    class Backend:
        def __init__(self, *_):
            self.reader = self.writer = object()

        async def connect_and_authenticate(self):
            pass

        async def close(self):
            closed.put_nowait(None)

    monkeypatch.setattr("pre_vnc.gateway.RfbBackend", Backend)
    app = create_app(Settings(tmp_path, "fixture", "fixture8"))
    sessions = app[SESSIONS_KEY]
    first_token, other_token = sessions.issue(), sessions.issue()
    async with TestClient(TestServer(app)) as client:
        origin = str(client.make_url("")).rstrip("/")

        def connect(token):
            return client.ws_connect("/websockify", origin=origin,
                                     headers={"Cookie": f"pre-vnc-local={token}"})

        async with connect(first_token) as first, connect(first_token) as replacement:
            assert (await first.receive(timeout=2)).data == b"RFB 003.008\n"
            assert (await replacement.receive(timeout=2)).data == b"RFB 003.008\n"
            await first.close()
            await asyncio.wait_for(closed.get(), timeout=2)
            with pytest.raises(WSServerHandshakeError) as blocked:
                async with connect(other_token):
                    pytest.fail("The replacement socket lost its viewer lease")
            assert blocked.value.status == 409
        await asyncio.wait_for(closed.get(), timeout=2)
        async with connect(other_token) as viewer:
            assert (await viewer.receive(timeout=2)).data == b"RFB 003.008\n"


async def test_stream_assets_reuse_backend_connection_and_revalidate(tmp_path):
    traffic = []

    async def asset(request):
        assert request.headers["X-PreVNC-User"] == "bridge"
        assert "Cookie" not in request.headers
        traffic.append(request.transport)
        if request.headers.get("If-None-Match") == '"fixture"':
            return web.Response(status=304, headers={"ETag": '"fixture"'})
        return web.Response(text="export {};", content_type="application/javascript",
                            headers={"ETag": '"fixture"', "Set-Cookie": "engine=fixture"})

    engine = web.Application()
    engine.router.add_get("/stream/{name}", asset)
    async with TestServer(engine) as server:
        app = create_app(Settings(tmp_path, "fixture", "fixture8"))
        token = app[SESSIONS_KEY].issue()
        async with TestClient(TestServer(app)) as client:
            controller = app[STREAMING_KEY]
            controller.enabled = True
            controller.config["backend"] = str(server.make_url("")).rstrip("/")
            unauthenticated = await client.get("/stream/first.js", allow_redirects=False)
            assert unauthenticated.status == 302
            assert not traffic
            headers = {"Cookie": f"pre-vnc-local={token}"}
            for name in ("first.js", "second.js"):
                response = await client.get("/stream/" + name, headers=headers)
                assert response.status == 200
                assert await response.text() == "export {};"
                assert response.headers["ETag"] == '"fixture"'
                assert "Set-Cookie" not in response.headers
            cached = await client.get("/stream/first.js",
                                      headers={**headers, "If-None-Match": '"fixture"'})
            assert cached.status == 304
            assert cached.headers["Cache-Control"] == "private, no-cache"
            assert traffic == [traffic[0]] * 3


@pytest.mark.parametrize("fault", ["authentication", "unavailable"])
async def test_vnc_failure_survives_reconnect_and_is_visible_in_bridge_state(tmp_path, monkeypatch, fault):
    (tmp_path / "web").mkdir()
    (tmp_path / "web/login.html").write_text("<form>login</form>{{ERROR}}", encoding="utf-8")

    async def reject(reader, writer):
        try:
            writer.write(b"RFB 003.008\n")
            await reader.readexactly(12)
            writer.write(b"\x01\x02")
            await reader.readexactly(1)
            writer.write(bytes(16))
            await reader.readexactly(16)
            # UltraVNC can reject the challenge and close without a reason.
            writer.write(b"\x00\x00\x00\x01")
            await writer.drain()
        finally:
            writer.close()

    backend = await asyncio.start_server(reject, "127.0.0.1", 0)
    port = backend.sockets[0].getsockname()[1]
    if fault == "unavailable":
        async def refuse_connection(_backend):
            raise ConnectionRefusedError

        monkeypatch.setattr("pre_vnc.gateway.RfbBackend.connect_and_authenticate", refuse_connection)
    settings = Settings(tmp_path, "fixture", "fixture8", vnc_port=port)
    try:
        async with TestClient(TestServer(create_app(settings))) as client:
            await client.post("/login", data={"password": settings.gateway_password}, allow_redirects=False)
            origin = str(client.make_url("")).rstrip("/")
            for _ in range(2):
                async with client.ws_connect("/websockify", origin=origin) as ws:
                    assert (await ws.receive(timeout=2)).type == WSMsgType.CLOSE
                response = await client.get("/api/bridge/state")
                state = await response.json()
                assert state["vnc_issue"] == ISSUES["vnc_auth" if fault == "authentication" else "vnc_unavailable"]
                assert state["video_issue"] == ISSUES["stream_unconfigured"]
    finally:
        backend.close()
        await backend.wait_closed()


@pytest.mark.parametrize("stage", ["version", "security"])
async def test_viewer_closing_during_rfb_negotiation_does_not_report_video_failure(tmp_path, monkeypatch, stage):
    class Backend:
        def __init__(self, *_):
            self.reader = self.writer = object()

        async def connect_and_authenticate(self):
            return None

        async def close(self):
            return None

    (tmp_path / "web").mkdir()
    (tmp_path / "web/login.html").write_text("<form>{{ERROR}}</form>")
    monkeypatch.setattr("pre_vnc.gateway.RfbBackend", Backend)
    app = create_app(Settings(tmp_path, "fixture", "fixture8"))
    async with TestClient(TestServer(app)) as client:
        await client.post("/login", data={"password": "fixture"}, allow_redirects=False)
        async with client.ws_connect("/websockify", origin=str(client.make_url("")).rstrip("/")) as ws:
            assert (await ws.receive(timeout=2)).data == b"RFB 003.008\n"
            if stage == "security":
                await ws.send_bytes(b"RFB 003.008\n")
                assert (await ws.receive(timeout=2)).data == b"\x01\x01"
            await ws.close()
        state = await (await client.get("/api/bridge/state")).json()
        assert state["vnc_issue"] is None


async def test_login_protects_desktop(tmp_path: Path) -> None:
    web = tmp_path / "web"
    (web / "assets").mkdir(parents=True)
    (web / "public").mkdir(parents=True)
    (web / "login.html").write_text("<form>login</form>{{ERROR}}", encoding="utf-8")
    (web / "desktop.html").write_text("desktop", encoding="utf-8")
    (web / "assets" / "app.css").write_text("", encoding="utf-8")
    (web / "public" / "login.css").write_text("", encoding="utf-8")
    settings = Settings(tmp_path, "a sufficiently long gateway secret", "abcdefgh")
    server = TestServer(create_app(settings))
    client = TestClient(server)
    await client.start_server()
    try:
        response = await client.get("/desktop", allow_redirects=False)
        assert response.status == 302
        response = await client.post("/login", data={"password": settings.gateway_password}, allow_redirects=False)
        assert response.status == 302
        assert "pre-vnc-local" in response.cookies
    finally:
        await client.close()


async def test_login_rate_limit(tmp_path: Path, monkeypatch) -> None:
    now = [1000.0]
    monkeypatch.setattr("pre_vnc.gateway.time", SimpleNamespace(time=lambda: now[0]))
    web = tmp_path / "web"
    (web / "assets").mkdir(parents=True)
    (web / "public").mkdir(parents=True)
    (web / "login.html").write_text("<form>login</form>{{ERROR}}", encoding="utf-8")
    (web / "desktop.html").write_text("desktop", encoding="utf-8")
    (web / "public" / "login.css").write_text("", encoding="utf-8")
    settings = Settings(tmp_path, "a sufficiently long gateway secret", "abcdefgh")
    server = TestServer(create_app(settings))
    client = TestClient(server)
    await client.start_server()
    try:
        for attempts in (1, 2):
            response = await client.post("/login", data={"password": "wrong"})
            assert response.status == 401
            body = await response.text()
            assert "<form>login</form>" in body
            assert f"{3 - attempts} attempt" in body
        response = await client.post("/login", data={"password": "wrong"})
        assert response.status == 429
        body = await response.text()
        assert "<form>login</form>" in body
        assert "Too many failed attempts" in body
        assert "30 seconds" in body
        now[0] = 1029.99
        response = await client.post("/login", data={"password": settings.gateway_password}, allow_redirects=False)
        assert response.status == 429
        # Another source is independent, and blocked retries do not extend the window.
        response = await client.post("/login", data={"password": settings.gateway_password},
                                     headers={"CF-Connecting-IP": "192.0.2.5"}, allow_redirects=False)
        assert response.status == 302
        now[0] = 1030.0
        response = await client.post("/login", data={"password": settings.gateway_password}, allow_redirects=False)
        assert response.status == 302
    finally:
        await client.close()


@pytest.mark.parametrize("hidden,marked", [(False, False), (True, False), (True, True)])
async def test_websocket_checks_cursor_policy_after_ultravnc_rfb33_fallback(
    tmp_path: Path, hidden: bool, marked: bool,
) -> None:
    from pre_vnc.rfb import CURSOR_EXCLUDED_SUFFIX

    web = tmp_path / "web"
    (web / "assets").mkdir(parents=True)
    (web / "public").mkdir(parents=True)
    (web / "login.html").write_text("<form>login</form>{{ERROR}}", encoding="utf-8")
    (web / "desktop.html").write_text("desktop", encoding="utf-8")
    (web / "public" / "login.css").write_text("", encoding="utf-8")
    password = "abcdefgh"
    challenge = bytes(range(16))
    connections = 0
    backend_completed = asyncio.Event()

    async def fake_ultravnc(reader, writer) -> None:
        nonlocal connections
        connections += 1
        writer.write(b"RFB 003.008\n")
        await writer.drain()
        if connections == 1:
            assert await reader.readexactly(12) == b"RFB 003.008\n"
            writer.write(b"\x03\x11rh")
            await writer.drain()
            await reader.read()
            writer.close()
            return

        assert await reader.readexactly(12) == b"RFB 003.003\n"
        writer.write(b"\x00\x00\x00\x02" + challenge)
        await writer.drain()
        assert await reader.readexactly(16) == vnc_auth_response(challenge, password)
        writer.write(b"\x00\x00\x00\x00")
        await writer.drain()
        assert await reader.readexactly(1) == b"\x01"
        name = b"Test framebuffer"
        if marked:
            name += CURSOR_EXCLUDED_SUFFIX
        server_init = struct.pack(
            ">HHBBBBHHHBBBxxxI",
            800,
            600,
            32,
            24,
            0,
            1,
            255,
            255,
            255,
            16,
            8,
            0,
            len(name),
        ) + name
        writer.write(server_init + (b"pending-frame" if hidden and not marked else b""))
        await writer.drain()
        backend_completed.set()
        await reader.read()
        writer.close()

    backend_server = await asyncio.start_server(fake_ultravnc, "127.0.0.1", 0)
    backend_port = backend_server.sockets[0].getsockname()[1]
    settings = Settings(tmp_path, "gateway-secret", password, vnc_port=backend_port)
    server = TestServer(create_app(settings))
    client = TestClient(server)
    await client.start_server()
    try:
        login = await client.post(
            "/login",
            data={"password": settings.gateway_password},
            allow_redirects=False,
        )
        cookie = login.cookies["pre-vnc-local"].value
        origin = str(client.make_url("")).rstrip("/")
        ws = await client.ws_connect(
            "/websockify?cursor=hidden" if hidden else "/websockify",
            headers={
                "Origin": origin,
                "Cookie": f"pre-vnc-local={cookie}",
            },
        )
        assert (await ws.receive(timeout=1)).data == b"RFB 003.008\n"
        await ws.send_bytes(b"RFB 003.008\n")
        assert (await ws.receive(timeout=1)).data == b"\x01\x01"
        await ws.send_bytes(b"\x01")
        assert (await ws.receive(timeout=1)).data == b"\x00\x00\x00\x00"
        await ws.send_bytes(b"\x01")
        server_init = await ws.receive(timeout=1)
        if hidden and not marked:
            assert server_init.type is WSMsgType.CLOSE
            state = await (await client.get("/api/bridge/state")).json()
            assert "exclude the host cursor" in state["vnc_issue"]
        else:
            assert server_init.type is WSMsgType.BINARY
            assert server_init.data.startswith(struct.pack(">HH", 800, 600))
            assert server_init.data.endswith(b"Test framebuffer")
            assert CURSOR_EXCLUDED_SUFFIX not in server_init.data
        await asyncio.wait_for(backend_completed.wait(), timeout=1)
        await ws.close()
    finally:
        await client.close()
        backend_server.close()
        await backend_server.wait_closed()


@pytest.mark.parametrize("switch_console", [False, True])
async def test_websocket_can_reconnect_after_ultravnc_backend_restart(
    tmp_path: Path,
    monkeypatch,
    switch_console,
) -> None:
    web = tmp_path / "web"
    (web / "assets").mkdir(parents=True)
    (web / "public").mkdir(parents=True)
    (web / "login.html").write_text("<form>login</form>{{ERROR}}", encoding="utf-8")
    (web / "desktop.html").write_text("desktop", encoding="utf-8")
    (web / "public" / "login.css").write_text("", encoding="utf-8")
    password = "abcdefgh"
    console = (1, "locked")
    monkeypatch.setattr("pre_vnc.gateway.console_display_state", lambda: console)
    challenge = bytes(range(16))
    connections = 0
    keep_second_open = asyncio.Event()
    name = b"Winlogon framebuffer"
    server_init = struct.pack(
        ">HHBBBBHHHBBBxxxI",
        1024,
        768,
        32,
        24,
        0,
        1,
        255,
        255,
        255,
        16,
        8,
        0,
        len(name),
    ) + name

    async def fake_ultravnc(reader, writer) -> None:
        nonlocal connections
        connections += 1
        this_connection = connections
        writer.write(b"RFB 003.008\n")
        await writer.drain()
        assert await reader.readexactly(12) == b"RFB 003.008\n"
        writer.write(b"\x01\x02" + challenge)
        await writer.drain()
        assert await reader.readexactly(1) == b"\x02"
        assert await reader.readexactly(16) == vnc_auth_response(challenge, password)
        writer.write(b"\x00\x00\x00\x00")
        await writer.drain()
        assert await reader.readexactly(1) == b"\x01"
        writer.write(server_init)
        await writer.drain()
        if this_connection == 1:
            if switch_console:
                # UltraVNC kept its old desktop socket open during this handoff.
                await reader.read()
            writer.close()
            await writer.wait_closed()
            return
        await keep_second_open.wait()
        writer.close()
        await writer.wait_closed()

    async def connect_browser(client, cookie, origin):
        ws = await client.ws_connect(
            "/websockify",
            headers={
                "Origin": origin,
                "Cookie": f"pre-vnc-local={cookie}",
            },
        )
        assert (await ws.receive(timeout=1)).data == b"RFB 003.008\n"
        await ws.send_bytes(b"RFB 003.008\n")
        assert (await ws.receive(timeout=1)).data == b"\x01\x01"
        await ws.send_bytes(b"\x01")
        assert (await ws.receive(timeout=1)).data == b"\x00\x00\x00\x00"
        await ws.send_bytes(b"\x01")
        init = await ws.receive(timeout=1)
        assert init.type is WSMsgType.BINARY
        assert init.data.startswith(struct.pack(">HH", 1024, 768))
        return ws

    backend_server = await asyncio.start_server(fake_ultravnc, "127.0.0.1", 0)
    backend_port = backend_server.sockets[0].getsockname()[1]
    settings = Settings(tmp_path, "gateway-secret", password, vnc_port=backend_port)
    server = TestServer(create_app(settings))
    client = TestClient(server)
    await client.start_server()
    try:
        login = await client.post(
            "/login",
            data={"password": settings.gateway_password},
            allow_redirects=False,
        )
        cookie = login.cookies["pre-vnc-local"].value
        origin = str(client.make_url("")).rstrip("/")

        first = await connect_browser(client, cookie, origin)
        if switch_console:
            console = (1, "unlocked")
        closed = await first.receive(timeout=3)
        assert closed.type in {WSMsgType.CLOSE, WSMsgType.CLOSED}
        if switch_console:
            assert closed.extra == "Windows console changed"

        second = await connect_browser(client, cookie, origin)
        assert connections == 2
        keep_second_open.set()
        await second.close()
    finally:
        keep_second_open.set()
        await client.close()
        backend_server.close()
        await backend_server.wait_closed()
