import asyncio
import json
from unittest.mock import MagicMock, AsyncMock

import pytest
from aiohttp import web, ClientSession, WSServerHandshakeError, WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from pre_vnc.config import Settings
from pre_vnc.console_agent import ConsoleAgent
from pre_vnc.engines import Engines
from pre_vnc.gateway import create_app, SESSIONS_KEY
from pre_vnc.streaming import StreamingController


class InertController(StreamingController):
    async def start(self):
        pass

    async def close(self):
        pass


async def test_cursor_relay_requires_live_session_origin_and_current_viewer(tmp_path):
    connected = []

    async def cursor(request):
        assert request.headers.get('Authorization') == 'Bearer fixture-agent'
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        connected.append(True)
        await ws.send_json({'available': True, 'relative': True, 'shape': 'crosshair'})
        async for _ in ws:
            pass
        return ws

    backend = web.Application()
    backend.router.add_get('/cursor', cursor)
    server = TestServer(backend)
    await server.start_server()
    (tmp_path / 'web').mkdir()
    (tmp_path / 'web/login.html').write_text('login {{ERROR}}')
    controller = InertController(tmp_path)
    controller.config['agent_port'] = server.port
    controller.client_id = 'current-viewer'
    controller.client = ClientSession(headers={'Authorization': 'Bearer fixture-agent'})
    client = TestClient(TestServer(create_app(Settings(tmp_path, 'fixture8', '12345678'), controller)))
    await client.start_server()
    origin = str(client.make_url('/')).rstrip('/')
    try:
        with pytest.raises(WSServerHandshakeError):
            await client.ws_connect('/api/bridge/cursor?client_id=current-viewer', origin=origin)
        await client.post('/login', data={'password': 'fixture8'}, allow_redirects=False)
        controller.owner_session = next(iter(client.server.app[SESSIONS_KEY].sessions))
        for viewer, site in [('wrong-viewer', origin), ('current-viewer', 'https://evil.example')]:
            with pytest.raises(WSServerHandshakeError) as failure:
                await client.ws_connect('/api/bridge/cursor?client_id=' + viewer, origin=site)
            assert failure.value.status == 403
        assert not connected
        ws = await client.ws_connect('/api/bridge/cursor?client_id=current-viewer', origin=origin)
        assert await ws.receive_json(timeout=1) == {'available': True, 'relative': True, 'shape': 'crosshair'}
        # Replaced pages immediately lose access, even if the host state is idle.
        controller.client_id = 'replacement-viewer'
        assert (await ws.receive(timeout=2)).type in (WSMsgType.CLOSE, WSMsgType.CLOSED)
        await ws.close()
        assert connected == [True]
    finally:
        await client.close()
        await controller.client.close()
        await server.close()


async def test_native_channel_sends_only_changes_and_stops_with_owner(tmp_path, monkeypatch):
    runtime = tmp_path / 'logs/runtime'
    runtime.mkdir(parents=True)
    (runtime / 'engine-secrets.json').write_text(json.dumps({'agent_token': 'fixture'}))
    agent = ConsoleAgent(tmp_path)
    agent.owner = MagicMock()
    agent.session = {'unlocked': True}
    state = {'available': True, 'relative': False, 'shape': 'default'}
    sampled = []

    class Sampler:
        def sample(self):
            sampled.append(True)
            return dict(state)

    monkeypatch.setattr('pre_vnc.console_agent.CursorSampler', Sampler)
    app = web.Application()
    app.router.add_get('/cursor', agent.cursor)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        ws = await client.ws_connect('/cursor')
        assert await ws.receive_json(timeout=1) == state
        await asyncio.sleep(.15)
        assert len(sampled) >= 3
        state.update(relative=True, shape='text')
        # If unchanged samples had been sent this would still contain the old state.
        assert await ws.receive_json(timeout=1) == state
        agent.owner = None
        assert (await ws.receive(timeout=1)).type in (WSMsgType.CLOSE, WSMsgType.CLOSED)
        await ws.close()
        assert (await client.get('/cursor')).status == 409
    finally:
        await client.close()


@pytest.mark.parametrize('active', [False, True])
async def test_source_upgrade_replaces_only_idle_legacy_worker(tmp_path, active):
    controller = StreamingController(tmp_path)
    controller.agent = AsyncMock(return_value={'active': active, 'session': {'unlocked': True}})
    controller.ensure_console_agent = AsyncMock()
    await controller.check_once()
    if active:
        controller.ensure_console_agent.assert_not_called()
    else:
        controller.ensure_console_agent.assert_awaited_once_with(restart=True)


async def test_engine_cursor_epoch_survives_renderer_reconnect(tmp_path, monkeypatch):
    runtime = tmp_path / 'logs/runtime'
    runtime.mkdir(parents=True)
    (runtime / 'engine-secrets.json').write_text('{}')
    (runtime / 'sunshine-state.json').write_text('{}')
    (runtime / 'sunshine.conf').write_text('controller = disabled\n')
    engines = Engines(tmp_path)
    monkeypatch.setattr('pre_vnc.engines.OwnedJob', MagicMock)
    monkeypatch.setattr('pre_vnc.engines.engine_install_issue', lambda root: None)

    def spawn(*_):
        process = MagicMock()
        process.poll.return_value = None
        engines.processes.append(process)

    engines._spawn = spawn
    async def pair(*_):
        engines.host_id, engines.app_id = 1, 2

    engines._pair = pair
    client = MagicMock()
    client.__aenter__.return_value = client
    response = client.get.return_value.__aenter__.return_value
    response.raise_for_status = MagicMock()
    monkeypatch.setattr('pre_vnc.engines.aiohttp.ClientSession', lambda **_: client)
    result = await engines.start()
    assert len(result['cursor_epoch']) == 24
    assert await engines.start() == result
    assert len(engines.processes) == 2
