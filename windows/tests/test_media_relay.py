import asyncio
from contextlib import suppress
import struct
import json
from types import SimpleNamespace

import pytest
from aiohttp import ClientSession, WSMsgType, WSServerHandshakeError, web
from aiohttp.test_utils import TestClient, TestServer

from pre_vnc.config import Settings
from pre_vnc.gateway import create_app, SESSIONS_KEY, STREAMING_KEY
from pre_vnc.live_update import GatewayManager
from pre_vnc.media_relay import MediaRelay, MAX_VIDEO_BYTES


def packet(key=False, size=100):
    return bytes((2, int(key))) + bytes(size - 2)


def stats_packet(kind, value):
    payload = json.dumps({kind: value}).encode()
    return b'\x01' + struct.pack('>H', len(payload)) + payload


def echo(relay, clock, duration):
    probe = struct.pack('>BBQ', 26, 1, 1)
    relay.pending_probe = (probe, clock[0])
    clock[0] += duration
    assert relay.consume_echo(probe)


def test_clean_frames_byte_identical_and_no_unnecessary_drops():
    clock = [1.0]
    relay = MediaRelay(clock=lambda: clock[0])
    for index in range(36000):
        frame = packet(index % 60 == 0)
        relay.offer(frame)
        assert relay.next_message().data is frame
        clock[0] += 1 / 60
    assert relay.video_dropped == relay.recoveries == 0
    assert relay.peak_video_frames == 1
    assert relay.snapshot()['rttMs'] is None
    relay.close()
    relay.close()


def test_probe_is_end_to_end_and_native_rtt_is_not_consumed():
    clock = [0.0]
    relay = MediaRelay(clock=lambda: clock[0])
    assert not relay.consume_echo(bytes((26, 0, 0, 1)))
    assert not relay.consume_echo(bytes((26, 1, 0)))
    echo(relay, clock, .020)
    assert relay.snapshot()['rttMs'] == 20
    relay.offer(packet(True))
    relay.pending_probe = (struct.pack('>BBQ', 26, 1, 2), clock[0])
    clock[0] += .150
    relay.next_message()
    assert relay.congested and relay.wait_keyframe
    assert relay.snapshot()['extraDelayMs'] >= 129
    assert not relay.video
    for _ in range(10000):
        relay.offer(packet())
    assert not relay.video
    # Even a very long missing echo must not rebase or resume itself.
    clock[0] += 100
    relay.next_message()
    assert relay.congested
    relay.consume_echo(relay.pending_probe[0])
    echo(relay, clock, .020)
    assert not relay.congested
    relay.offer(packet())
    assert relay.next_message() is None
    key = packet(True)
    relay.offer(key)
    assert relay.next_message().data is key
    assert relay.recoveries == 1


def test_stable_route_change_recovers_but_not_from_one_delayed_reply():
    clock = [0.0]
    relay = MediaRelay(clock=lambda: clock[0])
    echo(relay, clock, .020)
    echo(relay, clock, .250)
    assert relay.congested
    for _ in range(4):
        clock[0] += .1
        echo(relay, clock, .250)
    assert not relay.congested
    assert relay.snapshot()['extraDelayMs'] == 0


def test_setup_or_legacy_browser_never_invents_network_measurements():
    clock = [0.0]
    relay = MediaRelay(clock=lambda: clock[0])
    relay.pending_probe = (b'legacy-ignored', 0.0)
    clock[0] = 100
    relay.offer(packet(True))
    assert relay.next_message() is not None
    assert not relay.congested and relay.snapshot()['rttMs'] is None


def test_queue_overflow_age_and_audio_retention_are_bounded():
    clock = [0.0]
    relay = MediaRelay(clock=lambda: clock[0])
    for index in range(10000):
        relay.offer(packet(index % 60 == 0, 1024))
        relay.offer(b'\x03owned-opus')
        relay.offer(stats_packet('BrowserRtt', index))
    assert len(relay.video) <= 5 and relay.video_bytes <= MAX_VIDEO_BYTES
    assert len(relay.audio) <= 64
    assert relay.stats['BrowserRtt'].data == stats_packet('BrowserRtt', 9999)
    relay.offer('essential-control')
    assert relay.next_message().data == 'essential-control'
    assert relay.next_message().data == stats_packet('BrowserRtt', 9999)
    clock[0] = 1
    assert relay.next_message() is None
    assert relay.wait_keyframe and not relay.video and not relay.audio
    relay.close()
    assert not relay.control and not relay.video and not relay.audio


def test_partial_stats_are_coalesced_per_kind_without_erasing_other_metrics():
    relay = MediaRelay()
    for index in range(1000):
        for kind in ('Rtt', 'Video', 'BrowserRtt'):
            relay.offer(stats_packet(kind, index))
    assert len(relay.stats) == 3
    assert [relay.next_message().data for _ in range(3)] == [
        stats_packet(kind, 999) for kind in ('Rtt', 'Video', 'BrowserRtt')]
    future = stats_packet('FutureUpdate', 123)
    relay.offer(future)
    assert relay.next_message().data == future


async def test_real_async_blocked_sender_keeps_control_and_requests_fresh_key():
    relay = MediaRelay()
    gate, entered = asyncio.Event(), asyncio.Event()
    sent, requests = [], []

    async def send(data):
        if not entered.is_set():
            entered.set()
            await gate.wait()
        sent.append(data)

    async def request(data):
        requests.append(data)

    tasks = [asyncio.create_task(relay.send(send, send)), asyncio.create_task(relay.monitor(request))]
    try:
        relay.offer(packet(True))
        await asyncio.wait_for(entered.wait(), 1)
        for _ in range(10000):
            relay.offer(packet())
        relay.offer('essential-control')
        relay.offer(bytes((26, 0, 0, 1)))
        await asyncio.sleep(.120)
        assert relay.peak_video_frames <= 5
        gate.set()
        async with asyncio.timeout(1):
            while not requests:
                await asyncio.sleep(.01)
        assert requests[0] == bytes((2, 0))
        assert 'essential-control' in sent and bytes((26, 0, 0, 1)) in sent
        assert not any(isinstance(data, bytes) and data[:2] == b'\x02\x00' for data in sent)
        relay.offer(packet(True))
        await asyncio.sleep(.020)
        assert relay.recoveries == 1
    finally:
        relay.close()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def test_missing_probe_is_replaced_without_resuming_stale_video():
    clock = [0.0]
    relay = MediaRelay(clock=lambda: clock[0])
    probes = asyncio.Queue()
    key_requests = asyncio.Queue()

    async def send(data):
        if data.startswith(bytes((26, 1))):
            probes.put_nowait(data)

    async def request_idr(data):
        key_requests.put_nowait(data)

    tasks = [asyncio.create_task(relay.send(send, send)),
             asyncio.create_task(relay.monitor(request_idr))]
    try:
        relay.offer(packet(True))
        initial = await asyncio.wait_for(probes.get(), 1)
        clock[0] += .020
        assert relay.consume_echo(initial)
        clock[0] += .11
        missed = await asyncio.wait_for(probes.get(), 1)
        clock[0] += 1.01
        retry = await asyncio.wait_for(probes.get(), 1)
        assert retry != missed
        assert relay.congested and relay.wait_keyframe
        assert relay.consume_echo(missed)
        assert relay.congested, 'A delayed reply to a retired probe cannot resume video'
        clock[0] += .020
        assert relay.consume_echo(retry)
        assert not relay.congested and relay.wait_keyframe
        assert await asyncio.wait_for(key_requests.get(), 1) == bytes((2, 0))
    finally:
        relay.close()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.parametrize("hidden", [False, True])
async def test_actual_two_proxy_websocket_echo_and_identity(tmp_path, hidden):
    """Real supervisor+gateway WS hops, owned native endpoint, no host engines."""
    native_received = []
    start_options = asyncio.Queue()
    native_ready = asyncio.Event()

    async def native(request):
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        await socket.send_str('{"owned":"signaling"}')
        await socket.send_bytes(packet(True))
        await socket.send_bytes(bytes((26, 0, 0, 1)))
        native_ready.set()
        async for message in socket:
            if message.type == WSMsgType.BINARY:
                native_received.append(message.data)
            elif message.type == WSMsgType.TEXT:
                start_options.put_nowait(json.loads(message.data)["StartStream"]["settings"])
        return socket

    native_app = web.Application()
    native_app.router.add_get('/stream/api/host/stream', native)
    native_server = TestServer(native_app)
    await native_server.start_server()
    app = create_app(Settings(tmp_path, 'owned-only', 'owned-vnc'))
    controller = app[STREAMING_KEY]
    controller.enabled = True
    controller.config = {'backend': str(native_server.make_url('')).rstrip('/'),
                         'width': 2560, 'height': 1440, 'fps': 120, 'bitrate_kbps': 40000}
    token = app[SESSIONS_KEY].issue()
    controller.owner_session = app[SESSIONS_KEY].validate(token)
    controller.client_id = "current-viewer"
    controller.renderer_generation = 2
    controller.phase = "ready"
    controller.stream_info["host_cursor_hidden"] = hidden
    child = TestServer(app)
    # Avoid create_app's native startup hooks; this is an owned fake engine.
    app.on_startup.clear()
    app.on_cleanup.clear()
    await child.start_server()
    manager = GatewayManager(Settings(tmp_path, 'owned-only', 'owned-vnc', port=0))
    manager.active = SimpleNamespace(port=child.port, process=SimpleNamespace(returncode=None))
    manager.client = ClientSession()
    proxy = TestClient(TestServer(manager.app()))
    await proxy.start_server()
    socket = None
    try:
        origin = str(proxy.make_url('')).rstrip('/')
        for cookie, site in [(token, 'https://untrusted.example'), (app[SESSIONS_KEY].issue(), origin)]:
            with pytest.raises(WSServerHandshakeError) as denied:
                await proxy.ws_connect('/stream/api/host/stream',
                    headers={'Origin': site, 'Cookie': f'pre-vnc-local={cookie}'})
            # The stable supervisor deliberately sanitizes upstream handshake
            # failures to 503. Both origins still MUST refuse the upgrade.
            assert denied.value.status in (403, 503)
        endpoint = '/stream/api/host/stream'
        headers = {'Origin': origin, 'Cookie': f'pre-vnc-local={token}'}
        if hidden:
            for query in ("", "?client_id=old-viewer&generation=2",
                          "?client_id=current-viewer&generation=1"):
                with pytest.raises(WSServerHandshakeError):
                    await proxy.ws_connect(endpoint + query, headers=headers)
            endpoint += '?client_id=current-viewer&generation=2'
            controller.capture_policy_unknown = True
            with pytest.raises(WSServerHandshakeError):
                await proxy.ws_connect(endpoint, headers=headers)
            controller.capture_policy_unknown = False
        socket = await proxy.ws_connect(endpoint, compress=15, headers=headers)
        assert socket.compress == 0, 'Already encoded media negotiated deflate'
        assert (await socket.receive(timeout=2)).data == '{"owned":"signaling"}'
        await socket.send_json({"StartStream": {"settings": {"width": 800, "height": 600, "fps": 30}}})
        assert await asyncio.wait_for(start_options.get(), 2) == {
            "width": 1920, "height": 1080, "fps": 60, "bitrate_kbps": 30000, "hdr": False,
        }
        seen_video = seen_native_rtt = False
        async with asyncio.timeout(2):
            while not (controller.active_relay.probe_supported and seen_video and seen_native_rtt):
                message = await socket.receive(timeout=.5)
                if message.type == WSMsgType.BINARY:
                    if message.data[:2] == bytes((26, 1)):
                        await socket.send_bytes(message.data)
                    elif message.data[0] == 26:
                        seen_native_rtt = True
                        await socket.send_bytes(message.data)
                    elif message.data[0] == 2:
                        assert message.data == packet(True)
                        seen_video = True
                await asyncio.sleep(.01)
        assert bytes((26, 0, 0, 1)) in native_received
        assert not any(data[:2] == bytes((26, 1)) for data in native_received)
        assert controller.public_state()['ws_relay']['probeSupported']
    finally:
        if socket:
            with suppress(Exception):
                await socket.close()
        await proxy.close()
        await manager.client.close()
        await child.close()
        await native_server.close()
