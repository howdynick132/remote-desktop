import asyncio
import struct

import pytest

from pre_vnc.rfb import (
    CURSOR_EXCLUDED_SUFFIX, RfbBackend, RfbCursorPolicyError, cursor_excluded_server_init,
    vnc_auth_response,
)


async def test_hidden_rfb_requires_cursor_capability_before_forwarding():
    desktop_name = b"Windows desktop"
    header = bytes(range(20))
    for trailer in (CURSOR_EXCLUDED_SUFFIX, b""):
        name = desktop_name + trailer
        reader = asyncio.StreamReader()
        reader.feed_data(header + struct.pack(">I", len(name)) + name + b"pending-frame")
        if trailer:
            init = await cursor_excluded_server_init(reader)
            assert init == header + struct.pack(">I", len(desktop_name)) + desktop_name
        else:
            with pytest.raises(RfbCursorPolicyError):
                await cursor_excluded_server_init(reader)
        assert await reader.readexactly(13) == b"pending-frame"


def test_classic_vnc_challenge_response_is_stable() -> None:
    challenge = bytes(range(16))
    assert vnc_auth_response(challenge, "password").hex() == "b866924125c8eebb9debc1db61c538e2"


def test_challenge_must_be_16_bytes() -> None:
    with pytest.raises(ValueError):
        vnc_auth_response(b"bad", "password")


async def test_backend_performs_classic_vnc_authentication() -> None:
    password = "password"
    challenge = bytes(range(16))

    async def fake_vnc(reader, writer) -> None:
        writer.write(b"RFB 003.008\n")
        await writer.drain()
        assert await reader.readexactly(12) == b"RFB 003.008\n"
        writer.write(b"\x01\x02")
        await writer.drain()
        assert await reader.readexactly(1) == b"\x02"
        writer.write(challenge)
        await writer.drain()
        assert await reader.readexactly(16) == vnc_auth_response(challenge, password)
        writer.write(b"\x00\x00\x00\x00")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(fake_vnc, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    backend = RfbBackend("127.0.0.1", port, password)
    try:
        await backend.connect_and_authenticate()
    finally:
        await backend.close()
        server.close()
        await server.wait_closed()


async def test_backend_falls_back_to_rfb33_for_ultravnc() -> None:
    password = "password"
    challenge = bytes(range(16))
    connections = 0
    authenticated = asyncio.Event()

    async def fake_ultravnc(reader, writer) -> None:
        nonlocal connections
        connections += 1
        writer.write(b"RFB 003.008\n")
        await writer.drain()
        if connections == 1:
            assert await reader.readexactly(12) == b"RFB 003.008\n"
            writer.write(b"\x03\x11uh")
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
        authenticated.set()
        writer.close()

    server = await asyncio.start_server(fake_ultravnc, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    backend = RfbBackend("127.0.0.1", port, password)
    try:
        await asyncio.wait_for(backend.connect_and_authenticate(), timeout=1)
        await asyncio.wait_for(authenticated.wait(), timeout=1)
        assert connections == 2
    finally:
        await backend.close()
        server.close()
        await server.wait_closed()
