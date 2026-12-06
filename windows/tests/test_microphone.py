import asyncio
from types import SimpleNamespace

import pytest
from aiohttp import web, ClientSession, WSServerHandshakeError, WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from pre_vnc.microphone import cable_device, FRAME_BYTES, CableOutput, MAX_PENDING
from pre_vnc.microphone_channel import agent_microphone
from pre_vnc.gateway import create_app, SESSIONS_KEY
from pre_vnc.config import Settings
from pre_vnc.streaming import StreamingController


def test_never_plays_into_speakers_or_ambiguous_cables():
    assert cable_device([(3, 'Speakers'), (7, 'CABLE Input (VB-Audio Virtual Ca')]) == 7
    for names in ([], [(0, 'Speakers')], [(1, 'CABLE In 16ch (VB-Audio')],
                  [(1, 'CABLE Input (VB-Audio A)'), (2, 'CABLE Input (VB-Audio B)')]):
        with pytest.raises(RuntimeError):
            cable_device(names)


def test_pcm_queue_and_format_are_bounded():
    output = object.__new__(CableOutput)
    output.api = SimpleNamespace()
    output.handle = None
    output.pending = [(SimpleNamespace(flags=0), object()) for _ in range(MAX_PENDING)]
    assert output.write(bytes(FRAME_BYTES)) is False
    with pytest.raises(ValueError):
        output.write(bytes(2))
    assert len(output.pending) == MAX_PENDING


@pytest.fixture
def output(monkeypatch):
    instances = []

    class Output:
        def __init__(self):
            self.frames = []; self.closed = False; instances.append(self)

        def write(self, frame):
            self.frames.append(frame)

        def close(self):
            self.closed = True

    monkeypatch.setattr('pre_vnc.microphone_channel.CableOutput', Output)
    return instances


async def agent_client():
    agent = SimpleNamespace(owner=object(), owner_nonce='lease', session={'unlocked': True},
                            microphone_socket=None)
    app = web.Application()
    async def microphone(request):
        return await agent_microphone(agent, request)
    app.router.add_get('/microphone', microphone)
    client = TestClient(TestServer(app))
    await client.start_server()
    return agent, client


async def test_agent_lease_single_connection_and_release(output):
    agent, client = await agent_client()
    try:
        with pytest.raises(WSServerHandshakeError):
            await client.ws_connect('/microphone?nonce=wrong')
        assert not output
        ws = await client.ws_connect('/microphone?nonce=lease')
        assert (await ws.receive_json())['input'] == 'CABLE Output'
        with pytest.raises(WSServerHandshakeError) as failure:
            await client.ws_connect('/microphone?nonce=lease')
        assert failure.value.status == 409
        await ws.send_bytes(bytes(FRAME_BYTES))
        for _ in range(20):
            if output[0].frames: break
            await asyncio.sleep(.01)
        assert len(output[0].frames) == 1
        agent.owner_nonce = 'replacement'
        assert (await ws.receive(timeout=2)).type in (WSMsgType.CLOSE, WSMsgType.CLOSED)
        assert output[0].closed
        assert agent.microphone_socket is None
    finally:
        await client.close()


@pytest.mark.parametrize('case', ['locked', 'malformed', 'flood', 'disconnect'])
async def test_agent_failure_closes_audio(output, case):
    agent, client = await agent_client()
    try:
        ws = await client.ws_connect('/microphone?nonce=lease')
        await ws.receive_json()
        if case == 'locked': agent.session['unlocked'] = False
        elif case == 'malformed': await ws.send_bytes(b'bad')
        elif case == 'flood':
            for _ in range(14): await ws.send_bytes(bytes(FRAME_BYTES))
        else: await ws.close()
        if case != 'disconnect':
            assert (await ws.receive(timeout=2)).type in (WSMsgType.CLOSE, WSMsgType.CLOSED)
        for _ in range(30):
            if output[0].closed: break
            await asyncio.sleep(.01)
        assert output[0].closed
        assert len(output[0].frames) <= 10
    finally:
        await client.close()


async def test_gateway_authorization_forwarding_and_session_expiry(tmp_path, output):
    agent, backend = await agent_client()
    class Controller(StreamingController):
        async def start(self): pass
        async def close(self): pass
    (tmp_path / 'web').mkdir()
    (tmp_path / 'web/login.html').write_text('login {{ERROR}}')
    controller = Controller(tmp_path)
    controller.config['agent_port'] = backend.server.port
    controller.nonce = 'lease'
    controller.client_id = 'viewer'
    controller.client = ClientSession()
    client = TestClient(TestServer(create_app(Settings(tmp_path, 'fixture8', '12345678'), controller)))
    await client.start_server()
    origin = str(client.make_url('/')).rstrip('/')
    try:
        with pytest.raises(WSServerHandshakeError):
            await client.ws_connect('/api/bridge/microphone?client_id=viewer', origin=origin)
        await client.post('/login', data={'password':'fixture8'}, allow_redirects=False)
        sessions = client.server.app[SESSIONS_KEY]
        controller.owner_session = next(iter(sessions.sessions))
        for viewer, site in [('wrong', origin), ('viewer', 'https://evil.test'), ('', origin)]:
            with pytest.raises(WSServerHandshakeError) as failure:
                await client.ws_connect('/api/bridge/microphone?client_id='+viewer, origin=site)
            assert failure.value.status == 403
        assert not output
        ws = await client.ws_connect('/api/bridge/microphone?client_id=viewer', origin=origin)
        assert (await ws.receive_json())['ready']
        await ws.send_bytes(bytes(FRAME_BYTES))
        for _ in range(30):
            if output[0].frames: break
            await asyncio.sleep(.01)
        assert output[0].frames == [bytes(FRAME_BYTES)]
        sessions.sessions.clear()
        assert (await ws.receive(timeout=2)).type in (WSMsgType.CLOSE, WSMsgType.CLOSED)
        for _ in range(30):
            if output[0].closed: break
            await asyncio.sleep(.01)
        assert output[0].closed
    finally:
        await client.close(); await controller.client.close(); await backend.close()
