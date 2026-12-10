import asyncio
import json
import time
from datetime import datetime
from unittest.mock import AsyncMock

import pytest
from aiohttp import ClientSession, CookieJar, web
from aiohttp.test_utils import TestServer

from pre_vnc.config import Settings
from pre_vnc.gateway import create_app
from pre_vnc.streaming import StreamingController


def warm_controller(tmp_path):
    (tmp_path/'config').mkdir()
    (tmp_path/'config/streaming.json').write_text('{"enabled":true}')
    controller = StreamingController(tmp_path)
    controller.config['backend'] = 'http://127.0.0.1:1'
    controller.client = True
    state = {'session': {'unlocked': True}, 'engine_alive': False, 'active': False,
             'cursor_protocol': 1, 'display_protocol': 3}
    calls = []

    async def agent(method, path, body=None):
        calls.append((path, body))
        if path == '/status':
            return dict(state)
        if path == '/prepare':
            state.update(engine_alive=True, active=True)
            return {'host_id': 10, 'app_id': 20, 'cursor_epoch': 'same-native-engine'}
        if path == '/restore':
            state.update(engine_alive=False, active=False)
        return {}

    controller.agent = agent
    controller.ensure_console_agent = AsyncMock()
    return controller, state, calls


async def test_warms_without_browser_and_reuses_across_disconnect_and_expiry(tmp_path):
    controller, state, calls = warm_controller(tmp_path)
    await controller.check_once()
    assert controller.host_ready and controller.owner_session is None
    nonce = controller.nonce
    for index in range(5):
        result = await controller.prepare('viewer', str(index))
        assert result['reused_host'] and result['host_ready']
        await controller.restore('viewer', client_id=str(index))
        assert controller.owner_session is None and controller.nonce == nonce
        await controller.check_once()
    await controller.prepare('viewer', 'stalled')
    controller.last_browser_ping -= 31
    socket = controller.active_socket = AsyncMock()
    await controller.check_once()
    socket.close.assert_awaited_once()
    assert controller.owner_session is None and controller.nonce == nonce
    assert sum(path == '/prepare' for path, _ in calls) == 1
    assert not any(path == '/restore' for path, _ in calls)
    assert sum(path == '/heartbeat' for path, _ in calls) >= 5


async def test_password_expiry_revokes_viewer_not_warm_native_lease(tmp_path):
    controller, state, calls = warm_controller(tmp_path)
    await controller.check_once()
    await controller.prepare('expired', 'page')
    controller.validate_session = lambda _: False
    await controller.check_once()
    assert controller.owner_session is None and controller.host_ready
    with pytest.raises(RuntimeError, match='matching'):
        controller.ping('expired', client_id='page')


async def test_stale_viewer_takeover_does_not_reprepare_or_allow_live_takeover(tmp_path):
    controller, state, calls = warm_controller(tmp_path)
    await controller.check_once()
    await controller.prepare('first', 'first-page')
    with pytest.raises(RuntimeError, match='Another'):
        await controller.prepare('second', 'second-page')
    controller.last_browser_ping -= 31
    result = await controller.prepare('second', 'second-page')
    assert result['reused_host']
    # Late old-client stop/heartbeat in the same authenticated session is inert.
    await controller.prepare('second', 'new-page')
    await controller.restore('second', client_id='second-page')
    assert controller.client_id == 'new-page'
    assert sum(path == '/prepare' for path, _ in calls) == 1


async def test_cursor_policy_swap_retires_the_renderer_and_keeps_the_display_lease(tmp_path):
    controller, state, calls = warm_controller(tmp_path)
    state['fast_cursor_exclusion'] = True
    original = controller.agent

    async def agent(method, path, body=None):
        if path == '/capture-policy':
            calls.append((path, body))
            return {'host_id': 10, 'app_id': 20, 'host_cursor_hidden': body['host_cursor_hidden']}
        return await original(method, path, body)

    controller.agent = agent
    await controller.check_once()
    nonce = controller.nonce
    visible = await controller.prepare('viewer', 'old-tab')
    socket = controller.active_socket = AsyncMock()
    hidden = await controller.prepare('viewer', 'new-tab', host_cursor_hidden=True)
    socket.close.assert_awaited_once()
    assert hidden['host_cursor_hidden'] is True
    assert hidden['renderer_generation'] > visible['renderer_generation']
    assert controller.nonce == nonce and controller.client_id == 'new-tab'
    assert ('/capture-policy', {'nonce': nonce, 'host_cursor_hidden': True}) in calls
    assert sum(path == '/prepare' for path, _ in calls) == 1
    assert not any(path == '/restore' for path, _ in calls)


async def test_timed_out_visible_swap_cannot_reuse_previous_hidden_policy(tmp_path):
    controller, state, calls = warm_controller(tmp_path)
    state.update(fast_cursor_exclusion=True, cursor_capture_policy=1)
    original = controller.agent

    async def agent(method, path, body=None):
        if path == '/capture-policy':
            calls.append((path, body))
            hidden = body['host_cursor_hidden']
            engine = {'host_id': 10, 'app_id': 20, 'cursor_epoch': str(len(calls)),
                      'host_cursor_hidden': hidden}
            state.update(engine, preparing=not hidden)
            if not hidden:
                raise asyncio.TimeoutError()
            return engine
        return await original(method, path, body)

    controller.agent = agent
    await controller.check_once()
    nonce = controller.nonce
    await controller.prepare('viewer', 'hidden', host_cursor_hidden=True)
    with pytest.raises(asyncio.TimeoutError):
        await controller.prepare('viewer', 'visible')
    assert controller.capture_policy_unknown and not controller.public_state()['host_ready']
    with pytest.raises(RuntimeError, match='exclude the host cursor'):
        await controller.prepare('viewer', 'retry', host_cursor_hidden=True)
    state['preparing'] = False
    result = await controller.prepare('viewer', 'retry', host_cursor_hidden=True)
    assert result['host_cursor_hidden'] is True and controller.nonce == nonce
    assert [body['host_cursor_hidden'] for path, body in calls if path == '/capture-policy'] == [
        True, False, True,
    ]


@pytest.mark.parametrize('fault', ['lock', 'engine', 'native-expired', 'session-change'])
async def test_real_host_fault_releases_and_recovers_without_browser(tmp_path, fault):
    controller, state, calls = warm_controller(tmp_path)
    await controller.check_once()
    old_nonce = controller.nonce
    if fault == 'lock':
        state['session'] = {'unlocked': False}
    elif fault == 'engine':
        state['engine_alive'] = False
    elif fault == 'native-expired':
        state['active'] = False
    else:
        state['session'] = {'unlocked': True, 'worker_session': 1, 'session_id': 2}
    await controller.check_once()
    assert controller.nonce is None
    assert any(path == '/restore' for path, _ in calls)
    if fault == 'lock':
        await controller.check_once()
        assert not controller.host_ready  # Do not prepare the protected desktop.
    state.update(session={'unlocked': True}, active=False, engine_alive=False)
    controller.next_warm_attempt = 0
    await controller.check_once()
    assert controller.host_ready and controller.nonce != old_nonce


async def test_candidate_preflight_cannot_prepare_or_restart_worker(tmp_path):
    controller, state, calls = warm_controller(tmp_path)
    controller.warmup_suspended = True
    await controller.check_once()
    assert calls == []
    controller.ensure_console_agent.assert_not_called()
    with pytest.raises(RuntimeError, match='activating'):
        await controller.prepare('viewer')
    controller.warmup_suspended = False
    await controller.check_once()
    assert controller.host_ready


async def test_warmup_does_not_steal_an_existing_agent_owner(tmp_path):
    controller, state, calls = warm_controller(tmp_path)
    state.update(active=True, engine_alive=True)
    await controller.check_once()
    assert calls == [('/status', None)] and not controller.host_ready


async def test_background_prepare_and_arriving_viewer_share_one_transaction(tmp_path):
    controller, state, calls = warm_controller(tmp_path)
    original = controller.agent
    entered, proceed = asyncio.Event(), asyncio.Event()

    async def agent(method, path, body=None):
        if path == '/prepare':
            entered.set()
            await proceed.wait()
        return await original(method, path, body)

    controller.agent = agent
    background = asyncio.create_task(controller.check_once())
    await entered.wait()
    viewer = asyncio.create_task(controller.prepare('viewer', 'page'))
    await asyncio.sleep(0)
    proceed.set()
    await background
    assert (await viewer)['reused_host']
    assert sum(path == '/prepare' for path, _ in calls) == 1


async def test_failed_background_prepare_has_bounded_retry_and_safety_restore(tmp_path):
    controller, state, calls = warm_controller(tmp_path)
    original = controller.agent

    async def agent(method, path, body=None):
        if path == '/prepare':
            calls.append((path, body))
            raise RuntimeError('owned encoder fixture failure')
        return await original(method, path, body)

    controller.agent = agent
    await controller.check_once()
    assert controller.nonce is None and controller.warm_failures == 1
    assert controller.next_warm_attempt > time.monotonic()
    await controller.check_once()
    assert sum(path == '/prepare' for path, _ in calls) == 1
    assert any(path == '/restore' for path, _ in calls)


async def test_close_releases_warm_host_even_without_viewer(tmp_path):
    controller, state, calls = warm_controller(tmp_path)
    await controller.check_once()
    controller.client = AsyncMock()
    await controller.close()
    assert controller.nonce is None and not controller.host_ready
    assert any(path == '/restore' for path, _ in calls)
    controller.client.close.assert_awaited_once()


async def test_daily_cutoff_stops_idle_warm_host_without_extending_lifetime(tmp_path):
    from pre_vnc.background import BridgeRuntime
    controller, state, calls = warm_controller(tmp_path)
    clock = [datetime(2026, 11, 9, 14, 44, 59)]
    runtime = BridgeRuntime(tmp_path, now=lambda: clock[0])
    prepared = asyncio.Event()

    async def operation():
        try:
            await controller.check_once()
            controller.client = AsyncMock()
            prepared.set()
            await asyncio.Event().wait()
        finally:
            await controller.close()

    task = asyncio.create_task(runtime.supervise(operation()))
    await prepared.wait()
    assert controller.host_ready and controller.owner_session is None
    clock[0] = datetime(2026, 11, 9, 14, 45, 0)
    await asyncio.wait_for(task, 2)
    assert runtime.cutoff == clock[0] and runtime.stop_event.is_set()
    assert not controller.host_ready
    assert sum(path == '/restore' for path, _ in calls) == 1


async def test_real_loopback_gateway_prepares_before_login_and_detaches_on_stop(tmp_path, monkeypatch):
    """Actual HTTP lifetime/auth/owner behavior; native desktop calls are inert."""
    monkeypatch.setattr('pre_vnc.streaming.engine_install_issue', lambda root: None)
    controller, state, calls = warm_controller(tmp_path)
    (tmp_path/'web').mkdir()
    (tmp_path/'web/login.html').write_text('owned fixture {{ERROR}}')
    runtime = tmp_path/'logs/runtime'
    runtime.mkdir(parents=True)
    (runtime/'engine-secrets.json').write_text(json.dumps({'agent_token': 'fixture-only'}))
    server = TestServer(create_app(Settings(tmp_path, 'fixture8', '12345678'), controller))
    await server.start_server()
    try:
        for _ in range(100):
            if controller.host_ready:
                break
            await asyncio.sleep(.01)
        assert controller.host_ready and controller.owner_session is None
        nonce = controller.nonce
        async with ClientSession(cookie_jar=CookieJar(unsafe=True)) as client:
            url = str(server.make_url('')).rstrip('/')
            assert (await client.get(url+'/api/bridge/state', allow_redirects=False)).status == 302
            await client.post(url+'/login', data={'password':'fixture8'}, allow_redirects=False)
            assert (await client.get(url+'/stream/api/host/stream', headers={'Origin':url})).status == 403
            for index in range(3):
                response = await client.post(url+'/api/bridge/start', json={'client_id':str(index)}, headers={'Origin':url})
                assert response.status == 200 and (await response.json())['reused_host']
                response = await client.post(url+'/api/bridge/stop', json={'client_id':str(index)}, headers={'Origin':url})
                assert response.status == 200
                assert controller.owner_session is None and controller.nonce == nonce
            assert sum(path == '/prepare' for path, _ in calls) == 1
    finally:
        await server.close()
    assert controller.nonce is None


async def test_detach_closes_actual_backend_media_socket_but_keeps_host_ready(tmp_path, monkeypatch):
    monkeypatch.setattr('pre_vnc.streaming.engine_install_issue', lambda root: None)
    closed = asyncio.Event()

    async def backend_stream(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        try:
            async for message in ws:
                await ws.send_str(message.data)
        finally:
            closed.set()
        return ws

    backend = web.Application()
    backend.router.add_get('/stream/api/host/stream', backend_stream)
    native_server = TestServer(backend)
    await native_server.start_server()
    controller, state, calls = warm_controller(tmp_path)
    controller.config['backend'] = str(native_server.make_url('')).rstrip('/')
    (tmp_path/'web').mkdir()
    (tmp_path/'web/login.html').write_text('owned fixture {{ERROR}}')
    runtime = tmp_path/'logs/runtime'
    runtime.mkdir(parents=True)
    (runtime/'engine-secrets.json').write_text('{"agent_token":"fixture-only"}')
    server = TestServer(create_app(Settings(tmp_path, 'fixture8', '12345678'), controller))
    await server.start_server()
    try:
        async with ClientSession(cookie_jar=CookieJar(unsafe=True)) as client:
            origin = str(server.make_url('')).rstrip('/')
            await client.post(origin+'/login', data={'password':'fixture8'}, allow_redirects=False)
            response = await client.post(origin+'/api/bridge/start', json={'client_id':'page'}, headers={'Origin':origin})
            assert response.status == 200
            nonce = controller.nonce
            ws = await client.ws_connect(origin+'/stream/api/host/stream', origin=origin)
            await ws.send_json({'owned_probe': True})
            assert await ws.receive_json(timeout=1) == {'owned_probe': True}
            response = await client.post(origin+'/api/bridge/stop', json={'client_id':'page'}, headers={'Origin':origin})
            assert response.status == 200
            await asyncio.wait_for(closed.wait(), 2)
            assert controller.host_ready and controller.nonce == nonce
            assert controller.owner_session is None
            assert (await client.get(origin+'/stream/api/host/stream', headers={'Origin':origin})).status == 403
            await ws.close()
    finally:
        await server.close()
        await native_server.close()


async def test_logged_out_console_keeps_vnc_available_without_retrying_agent(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    from pre_vnc.video_status import ISSUES

    controller = StreamingController(tmp_path)
    controller.enabled = True
    controller.agent = AsyncMock(side_effect=ConnectionRefusedError)
    controller.ensure_console_agent = AsyncMock()
    monkeypatch.setattr("pre_vnc.streaming.console_user_present", lambda: False)

    await controller.check_once()

    state = controller.public_state()
    assert state["available"] and not state["unlocked"]
    assert state["video_issue"] == ISSUES["desktop_locked"]
    controller.ensure_console_agent.assert_not_awaited()

    monkeypatch.setattr("pre_vnc.streaming.console_user_present", lambda: True)
    await controller.check_once()
    assert controller.public_state()["video_issue"] == ISSUES["agent_unavailable"]
    controller.ensure_console_agent.assert_awaited_once()
