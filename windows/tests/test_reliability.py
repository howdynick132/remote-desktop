from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web, ClientSession
from aiohttp.test_utils import TestClient, TestServer

from pre_vnc.config import Settings
from pre_vnc.console_agent import ConsoleAgent
from pre_vnc.engines import Engines
from pre_vnc.gateway import create_app, SESSIONS_KEY
from pre_vnc.streaming import StreamingController


def console(tmp_path):
    runtime = tmp_path / 'logs/runtime'
    runtime.mkdir(parents=True)
    (runtime / 'engine-secrets.json').write_text('{"agent_token":"test"}')
    agent = ConsoleAgent(tmp_path)
    agent.owner = MagicMock()
    agent.owner_nonce = 'lease'
    agent.session = {'unlocked': True}
    return agent


async def test_task_view_console_lease_rate_limit_and_no_display_write(tmp_path):
    agent = console(tmp_path)
    calls = []
    agent.display.command = lambda *args: calls.append(args) or {'sent': True}
    app = web.Application()
    app.router.add_post('/task-view', agent.task_view)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        assert (await client.post('/task-view', json={'nonce': 'wrong'})).status == 403
        agent.session['unlocked'] = False
        assert (await client.post('/task-view', json={'nonce': 'lease'})).status == 403
        assert not calls
        agent.session['unlocked'] = True
        response = await client.post('/task-view', json={'nonce': 'lease'})
        assert await response.json() == {'sent': True}
        assert calls == [('task-view',)]
        assert (await client.post('/task-view', json={'nonce': 'lease'})).status == 429
        assert len(calls) == 1
    finally:
        await client.close()


async def test_task_view_gateway_origin_and_current_page(tmp_path):
    class Controller(StreamingController):
        async def start(self): pass
        async def close(self): pass
    (tmp_path / 'web').mkdir()
    (tmp_path / 'web/login.html').write_text('login {{ERROR}}')
    controller = Controller(tmp_path)
    controller.client_id, controller.nonce = 'current', 'lease'
    controller.agent = AsyncMock(return_value={'sent': True})
    client = TestClient(TestServer(create_app(Settings(tmp_path, 'fixture8', '12345678'), controller)))
    await client.start_server()
    origin = str(client.make_url('/')).rstrip('/')
    try:
        await client.post('/login', data={'password': 'fixture8'}, allow_redirects=False)
        controller.owner_session = next(iter(client.server.app[SESSIONS_KEY].sessions))
        for site, viewer in [('https://evil.test', 'current'), (origin, 'old'), (origin, None)]:
            response = await client.post('/api/bridge/task-view', headers={'Origin':site}, json={'client_id':viewer})
            assert response.status == 403
        controller.agent.assert_not_called()
        response = await client.post('/api/bridge/task-view', headers={'Origin':origin}, json={'client_id':'current'})
        assert await response.json() == {'sent':True}
        controller.agent.assert_awaited_once_with('POST', '/task-view', {'nonce':'lease'})
    finally:
        await client.close()


async def test_pairing_failure_does_not_change_display(tmp_path, monkeypatch):
    agent = console(tmp_path)
    agent.owner = None
    monkeypatch.setattr('pre_vnc.console_agent.OwnerHandle', lambda pid: MagicMock())
    agent.display.session = lambda: {'unlocked': True}
    agent.display.acquire = MagicMock(side_effect=AssertionError('Display changed before engines ready'))
    agent.display.release = MagicMock(return_value={'restored':True})
    agent.engines.start = AsyncMock(side_effect=RuntimeError('Discovery warming up'))
    agent.engines.stop = AsyncMock()
    request = MagicMock()
    request.json = AsyncMock(return_value={'nonce':'lease','owner_pid':123})
    with pytest.raises(web.HTTPServiceUnavailable):
        await agent.prepare(request)
    agent.display.acquire.assert_not_called()


async def test_engine_discovery_retries_only_transient_reads():
    attempts = []
    async def read(request):
        attempts.append(request.path)
        if len(attempts) < 3:
            return web.Response(status=500)
        return web.json_response({'host': {'paired':'Paired'}})
    app = web.Application()
    app.router.add_get('/host', read)
    server = TestServer(app)
    await server.start_server()
    try:
        async with ClientSession() as client:
            result = await Engines._read_ready(client, str(server.make_url('/host')), 1, {})
            assert result == {'host':{'paired':'Paired'}}
            assert len(attempts) == 3
    finally:
        await server.close()


def test_pinned_canvas_has_no_stable_size_reallocations():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    source = (root / 'vendor/moonlight-web/package/static/stream/video/canvas.js').read_text()
    assert 'this.canvas.width === width && this.canvas.height === height' in source
    assert 'this.videoSize = [width, height]' in source


def test_unobserved_console_is_not_reported_as_locked(tmp_path):
    controller = StreamingController(tmp_path)
    controller.status = {'active': False, 'session': {}}
    assert controller.public_state()['available'] is False
    controller.status['session'] = {'unlocked': False}
    assert controller.public_state()['available'] is True
    controller.status['session'] = {'unlocked': True}
    assert controller.public_state()['available'] is True
