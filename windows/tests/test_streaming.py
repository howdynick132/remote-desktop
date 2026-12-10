import asyncio
import json
import time
from pathlib import Path

import pytest
from aiohttp import web, ClientSession, WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from pre_vnc.config import Settings
from pre_vnc.gateway import create_app, SESSIONS_KEY
from pre_vnc.streaming import StreamingController


def configured(tmp_path: Path) -> StreamingController:
    (tmp_path / "config").mkdir()
    # Preserve coverage of opt-out, browser-owned lease behavior too.
    (tmp_path / "config" / "streaming.json").write_text(json.dumps({"enabled": True, "keep_fast_desktop_ready": False}))
    return StreamingController(tmp_path)


@pytest.mark.parametrize('separate_host', [False, True])
async def test_host_resolution_is_independent_of_encoded_video(tmp_path, separate_host):
    controller = configured(tmp_path)
    controller.config.update(width=1920, height=1080)
    if separate_host:
        controller.config.update(host_width=2560, host_height=1440)
    requests = []

    async def agent(method, path, body=None):
        requests.append(body)
        return {'host_id': 1, 'app_id': 2}

    controller.agent = agent
    controller.client = True
    ready = await controller.prepare('owner', 'viewer')
    expected = (2560, 1440) if separate_host else (1920, 1080)
    assert (requests[0]['width'], requests[0]['height']) == expected
    assert (ready['profile']['width'], ready['profile']['height']) == (1920, 1080)
    assert (ready['profile']['host_width'], ready['profile']['host_height']) == expected
    resumed = await controller.prepare('owner', 'replacement')
    assert len(requests) == 1 and resumed['profile'] == ready['profile']


async def test_dynamic_game_resolution_does_not_force_desktop_1440p(tmp_path):
    controller = configured(tmp_path)
    controller.config.update(host_width=1920, host_height=1080, game_width=2560, game_height=1440)
    calls = []

    async def agent(method, path, body=None):
        calls.append(body)
        return {'host_id': 1, 'app_id': 2}

    controller.agent = agent
    controller.client = True
    ready = await controller.prepare('owner')
    assert (calls[0]['width'], calls[0]['height']) == (1920, 1080)
    assert (calls[0]['game_width'], calls[0]['game_height']) == (2560, 1440)
    assert (ready['profile']['width'], ready['profile']['height']) == (1920, 1080)


async def test_prepare_claim_is_exclusive(tmp_path):
    controller = configured(tmp_path)
    calls = []

    async def agent(method, path, body=None):
        calls.append((path, body))
        return {"host_id": 10, "app_id": 20}

    controller.agent = agent
    controller.client = True
    ready = await controller.prepare("one")
    assert ready["phase"] == "ready"
    resumed = await controller.prepare("one")
    assert resumed["phase"] == "ready" and resumed["host_id"] == ready["host_id"]
    with pytest.raises(RuntimeError, match="Another"):
        await controller.prepare("two")
    assert len(calls) == 1
    with pytest.raises(RuntimeError, match="matching"):
        await controller.restore("two")
    await controller.restore("one")
    await controller.restore("one")  # Browser/socket cleanup races are idempotent.
    assert controller.owner_session is None
    assert calls[-1][0] == "/restore"


async def test_start_failure_releases_lease_without_hiding_error(tmp_path):
    controller = configured(tmp_path)
    calls = []

    async def agent(method, path, body=None):
        calls.append(path)
        if path == "/prepare":
            raise RuntimeError("encoder failed")
        raise OSError("agent disconnected")

    controller.agent = agent
    controller.client = True
    with pytest.raises(RuntimeError, match="encoder failed"):
        await controller.prepare("one")
    assert calls == ["/prepare", "/restore"]
    assert controller.owner_session is None and controller.phase == "recovery"


def test_packet_or_heartbeat_is_not_a_presented_frame(tmp_path):
    controller = configured(tmp_path)
    controller.owner_session = "one"
    controller.phase = "ready"
    controller.ping("one", presented=True, frame_count=0)
    assert controller.phase == "ready"
    controller.ping("one", presented=True, frame_count=1)
    assert controller.phase == "streaming"
    before = controller.last_frame_at
    controller.ping("one", presented=True, frame_count=1)
    assert controller.last_frame_at == before
    with pytest.raises(RuntimeError):
        controller.ping("other", frame_count=100)


@pytest.mark.parametrize(
    "fault", ["browser", "session", "locked", "engine", "ipc"]
)
async def test_watch_restores_on_each_failure(tmp_path, fault):
    controller = configured(tmp_path)
    controller.owner_session, controller.nonce, controller.client = "one", "nonce", True
    controller.phase = "streaming"
    controller.last_browser_ping = controller.last_frame_at = time.monotonic()
    status = {"session": {"unlocked": True}, "engine_alive": True}
    if fault == "browser":
        controller.last_browser_ping -= 31
    if fault == "session":
        controller.validate_session = lambda _: False
    if fault == "locked":
        status["session"]["unlocked"] = False
    if fault == "engine":
        status["engine_alive"] = False
    if fault == "ipc":
        controller.ipc_failed_at = time.monotonic() - 11
    restored = asyncio.Event()
    calls = []

    async def agent(method, path, body=None):
        calls.append(path)
        if path == "/status":
            if fault == "ipc":
                raise OSError("lost IPC")
            return status
        if path == "/restore":
            restored.set()
        return {}

    controller.agent = agent

    async def no_task_mutation(**kwargs):
        pass

    controller.ensure_console_agent = no_task_mutation
    task = asyncio.create_task(controller._watch())
    try:
        await asyncio.wait_for(restored.wait(), 2)
        assert controller.owner_session is None
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("fault", ["hidden", "frames", "ipc", "preparing"])
async def test_transient_failures_keep_same_display_lease(tmp_path, fault):
    controller = configured(tmp_path)
    controller.owner_session, controller.nonce = "one", "same-native-lease"
    controller.phase = "streaming"
    controller.last_browser_ping = time.monotonic()
    controller.last_frame_at = time.monotonic() - 100
    controller.browser_visible = fault != "hidden"
    if fault == "preparing":
        controller.phase = "preparing"
        controller.last_browser_ping -= 40
    calls = []

    async def agent(method, path, body=None):
        calls.append(path)
        if fault == "ipc" and path == "/status":
            raise OSError("one transient lost response")
        return {"session": {"unlocked": True}, "engine_alive": True}

    controller.agent = agent
    await controller.check_once()
    assert controller.owner_session == "one" and controller.nonce == "same-native-lease"
    assert "/restore" not in calls and "/heartbeat" in calls


async def test_renderer_replacement_resets_progress_without_native_restart(tmp_path):
    controller = configured(tmp_path)
    calls = []

    async def agent(method, path, body=None):
        calls.append(path)
        return {"host_id": 10, "app_id": 20}

    controller.agent = agent
    controller.client = True
    await controller.prepare("one", "old-page")
    nonce = controller.nonce
    controller.ping("one", True, frame_count=5000, client_id="old-page")
    await controller.prepare("one", "new-page")
    assert calls == ["/prepare"] and controller.nonce == nonce
    assert controller.frame_count == 0 and controller.phase == "ready"
    await controller.restore("one", client_id="old-page")
    controller.ping("one", frame_count=6000, client_id="old-page")
    assert controller.nonce == nonce and controller.frame_count == 0
    controller.ping("one", True, frame_count=1, client_id="new-page")
    assert controller.phase == "streaming"
    await controller.restore("one", client_id="new-page")
    assert calls == ["/prepare", "/restore"]


async def test_cold_start_requests_missing_agent_without_stream_grace_delay(tmp_path, monkeypatch):
    monkeypatch.setattr("pre_vnc.streaming.console_user_present", lambda: True)
    controller = configured(tmp_path)
    started = []

    async def unavailable(*args, **kwargs):
        raise OSError("agent not running")

    async def start_agent(**kwargs):
        started.append(True)

    controller.agent = unavailable
    controller.ensure_console_agent = start_agent
    await controller.check_once()
    assert started == [True] and not controller.public_state()["available"]


class InertController(StreamingController):
    async def start(self):
        pass

    async def close(self):
        pass


@pytest.mark.parametrize(
    "path",
    [
        "api/login",
        "api/pair",
        "api/config",
        "api/host",
        "api/users",
        "index.html",
        "../../config/private.txt",
    ],
)
async def test_proxy_does_not_publish_admin_or_private_paths(tmp_path, path):
    root = tmp_path / "web"
    root.mkdir()
    (root / "login.html").write_text("login {{ERROR}}")
    controller = InertController(tmp_path)
    controller.enabled = True
    controller.config = {"backend": "http://127.0.0.1:1"}
    client = TestClient(
        TestServer(create_app(Settings(tmp_path, "fixture8", "12345678"), controller))
    )
    await client.start_server()
    try:
        await client.post("/login", data={"password": "fixture8"}, allow_redirects=False)
        response = await client.get("/stream/" + path, allow_redirects=False)
        assert response.status in (403, 404)
    finally:
        await client.close()


async def test_proxy_strips_identity_and_auth_headers(tmp_path):
    observed = {}

    async def upstream(request):
        observed.update(request.headers)
        return web.Response(text="export default {};", content_type="application/javascript")

    backend = web.Application()
    backend.router.add_get("/stream/config.js", upstream)
    server = TestServer(backend)
    await server.start_server()
    root = tmp_path / "web"
    root.mkdir()
    (root / "login.html").write_text("login {{ERROR}}")
    controller = InertController(tmp_path)
    controller.enabled = True
    controller.config = {"backend": str(server.make_url("")).rstrip("/"), "identity": "bridge"}
    client = TestClient(
        TestServer(create_app(Settings(tmp_path, "fixture8", "12345678"), controller))
    )
    await client.start_server()
    try:
        response = await client.get("/stream/config.js", allow_redirects=False)
        assert response.status == 302 and not observed
        await client.post("/login", data={"password": "fixture8"}, allow_redirects=False)
        response = await client.get(
            "/stream/config.js",
            headers={"X-PreVNC-User": "bridge-admin", "Authorization": "Bearer evil"},
        )
        assert response.status == 200
        assert observed["X-PreVNC-User"] == "bridge"
        assert "Authorization" not in observed and "Cookie" not in observed
        response = await client.post(
            "/api/bridge/start", headers={"Origin": "https://evil.example"}
        )
        assert response.status == 403
    finally:
        await client.close()
        await server.close()


async def test_idle_signaling_survives_moonlight_without_protocol_pong(tmp_path, monkeypatch):
    """Accelerated real WS reproduction of the formerly ~25s disconnect."""
    pings = []

    async def upstream(request):
        ws = web.WebSocketResponse(autoping=False)
        await ws.prepare(request)
        async for message in ws:
            if message.type == WSMsgType.PING:
                pings.append(message.data)  # Pinned Moonlight does not pong.
            elif message.type == WSMsgType.TEXT:
                await ws.send_str(message.data)
        return ws

    real_connect = ClientSession.ws_connect

    def accelerated_connect(self, *args, **kwargs):
        if kwargs.get("heartbeat"):
            kwargs["heartbeat"] = 0.04
        return real_connect(self, *args, **kwargs)

    monkeypatch.setattr(ClientSession, "ws_connect", accelerated_connect)
    backend = web.Application()
    backend.router.add_get("/stream/api/host/stream", upstream)
    server = TestServer(backend)
    await server.start_server()
    root = tmp_path / "web"
    root.mkdir()
    (root / "login.html").write_text("login {{ERROR}}")
    controller = InertController(tmp_path)
    controller.enabled = True
    controller.config = {"backend": str(server.make_url("")).rstrip("/")}
    client = TestClient(TestServer(create_app(Settings(tmp_path, "fixture8", "12345678"), controller)))
    await client.start_server()
    try:
        await client.post("/login", data={"password": "fixture8"}, allow_redirects=False)
        controller.owner_session = next(iter(client.server.app[SESSIONS_KEY].sessions))
        ws = await client.ws_connect("/stream/api/host/stream", origin=str(client.make_url("/")).rstrip("/"))
        await asyncio.sleep(0.2)
        await ws.send_json({"idle_probe": True})
        assert await asyncio.wait_for(ws.receive_json(), 1) == {"idle_probe": True}
        assert not pings
        await ws.close()
        assert controller.owner_session is not None  # Socket close != full display release.
    finally:
        await client.close()
        await server.close()
