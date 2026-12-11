import asyncio
from contextlib import asynccontextmanager
import ssl
import time

import pytest

from pre_vnc import frontdoor

MAC = 'fixture.' + frontdoor.DOMAIN
PC = 'r1-fixture.' + frontdoor.DOMAIN
LOOPBACK = '127.0.0.1'
# asyncio may run a scheduled callback up to one clock tick early.
CLOCK_RESOLUTION = time.get_clock_info('monotonic').resolution


def client_hello(host):
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    tls = ssl.create_default_context().wrap_bio(incoming, outgoing, server_hostname=host)
    with pytest.raises(ssl.SSLWantReadError):
        tls.do_handshake()
    return outgoing.read()


@asynccontextmanager
async def listen(handler):
    async with await asyncio.start_server(handler, LOOPBACK, 0) as server:
        yield server.sockets[0].getsockname()[:2]


async def request(router, hello):
    finished = asyncio.Event()

    async def proxy(reader, writer):
        await router.proxy(reader, writer)
        finished.set()

    async with listen(proxy) as endpoint:
        reader, writer = await asyncio.open_connection(*endpoint)
        try:
            writer.write(hello)
            await writer.drain()
            response = await asyncio.wait_for(reader.read(), 2)
        finally:
            await frontdoor.close(writer)
        await asyncio.wait_for(finished.wait(), 1)
        assert router.clients == 0
        return response


@pytest.fixture(autouse=True)
def short_timeouts(monkeypatch):
    monkeypatch.setattr(frontdoor, 'MAC_HANDSHAKE_BUDGET', 0.35)
    monkeypatch.setattr(frontdoor, 'MAC_CONNECT_TIMEOUT', 0.05)
    monkeypatch.setattr(frontdoor, 'MAC_REPLY_TIMEOUT', 0.08)
    monkeypatch.setattr(frontdoor, 'MAC_RETRY_DELAY', 0.01)
    monkeypatch.setattr(frontdoor, 'MAC_MAX_RETRY_DELAY', 0.02)
    monkeypatch.setattr(frontdoor, 'CONNECT_TIMEOUT', 0.05)


async def test_mac_retries_a_dropped_connect(monkeypatch):
    hello = client_hello(MAC)
    received = []
    attempts = []
    real_connect = asyncio.open_connection

    async def upstream(reader, writer):
        try:
            received.append(await asyncio.wait_for(reader.readexactly(len(hello)), 1))
            writer.write(b'reply')
            await writer.drain()
        finally:
            await frontdoor.close(writer)

    async with listen(upstream) as mac:
        async def connect(*endpoint):
            if endpoint == mac:
                attempts.append(endpoint)
                if len(attempts) == 1:
                    await asyncio.sleep(10)
            return await real_connect(*endpoint)

        monkeypatch.setattr(asyncio, 'open_connection', connect)
        router = frontdoor.FrontDoor((LOOPBACK, 1), legacy_mac=mac)
        assert await request(router, hello) == b'reply'
        assert attempts == [mac, mac]
        assert received == [hello]


@pytest.mark.parametrize('reply_on_retry', [True, False])
async def test_mac_retries_silent_backend_and_closes_all_attempts(reply_on_retry):
    hello = client_hello(MAC)
    received = []
    active = set()
    closed = asyncio.Event()

    async def upstream(reader, writer):
        active.add(writer)
        closed.clear()
        try:
            received.append(await asyncio.wait_for(reader.readexactly(len(hello)), 1))
            if reply_on_retry and len(received) == 2:
                writer.write(b'reply')
                await writer.drain()
            else:
                assert await asyncio.wait_for(reader.read(), 1) == b''
        finally:
            await frontdoor.close(writer)
            active.remove(writer)
            if not active:
                closed.set()

    async with listen(upstream) as mac:
        router = frontdoor.FrontDoor((LOOPBACK, 1), legacy_mac=mac)
        clock = asyncio.get_running_loop().time
        start = clock()
        assert await request(router, hello) == (b'reply' if reply_on_retry else b'')
        elapsed = clock() - start
        if reply_on_retry:
            assert received == [hello, hello]
        else:
            assert len(received) >= 2
            assert all(data == hello for data in received)
            assert frontdoor.MAC_HANDSHAKE_BUDGET - CLOCK_RESOLUTION <= elapsed < 0.7
        await asyncio.wait_for(closed.wait(), 1)


@pytest.mark.parametrize('host', [MAC, PC])
async def test_unreachable_backend_respects_route_budget(host, monkeypatch):
    backend = (LOOPBACK, 1)
    router = frontdoor.FrontDoor(backend, legacy_mac=(LOOPBACK, 2))
    attempts = []
    real_connect = asyncio.open_connection

    async def connect(*endpoint):
        if endpoint[1] in (1, 2):
            attempts.append(endpoint)
            await asyncio.sleep(10)
        return await real_connect(*endpoint)

    monkeypatch.setattr(asyncio, 'open_connection', connect)
    hello = client_hello(host)
    clock = asyncio.get_running_loop().time
    start = clock()
    assert await request(router, hello) == b''
    elapsed = clock() - start
    if host == PC:
        assert attempts == [backend]
        assert elapsed < frontdoor.MAC_HANDSHAKE_BUDGET
    else:
        assert len(attempts) >= 2
        assert set(attempts) == {router.legacy_mac}
        assert frontdoor.MAC_HANDSHAKE_BUDGET - CLOCK_RESOLUTION <= elapsed < 0.7
