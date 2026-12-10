"""Synthetic RFB fixture. No real desktop, service, tunnel or private config.

Used by browser_client.cjs on random loopback ports. Ctrl+C stops both servers.
"""

from __future__ import annotations

import asyncio
import contextlib
import struct
import sys
import os
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aiohttp import web  # noqa: E402

from pre_vnc.config import Settings, derive_vnc_password  # noqa: E402
from pre_vnc.gateway import create_app  # noqa: E402
from pre_vnc.rfb import vnc_auth_response  # noqa: E402
from pre_vnc.streaming import StreamingController  # noqa: E402

WIDTH, HEIGHT = 5120, 1440
PASSWORD = "fixture8"


async def main() -> None:
    state = {"connections": 0, "inputs": 0}
    cursor_clients: set[asyncio.StreamWriter] = set()
    cursor_revision = 0
    cursor_test = "--cursor-shapes" in sys.argv
    release_frame = asyncio.Event()
    if "--hold-frame" not in sys.argv:
        release_frame.set()
    # BGRA bands and a white perimeter make clipping/aspect errors visible.
    edge = b"\xff\xff\xff\x00" * WIDTH
    row = b"\xc0\x55\x20\x00" * (WIDTH // 2) + b"\x50\xb0\x30\x00" * (WIDTH // 2)
    row = edge[:32] + row[32:-32] + edge[-32:]
    pixels = edge * 8 + row * (HEIGHT - 16) + edge * 8
    pixel_format = struct.pack(">4B3H3B3x", 32, 24, 0, 1, 255, 255, 255, 16, 8, 0)

    def cursor_update() -> bytes:
        size = 8 + cursor_revision
        shape = struct.pack(">HHHHi", 2, 2, size, size, -239)
        color = b"\x20\x30\xfa\x00" if cursor_revision % 2 else b"\xd0\xc0\x10\x00"
        mask = (b"\xff" * ((size + 7) // 8)) * size
        position = struct.pack(">HHHHi", 80 + cursor_revision, 120, 0, 0, -232)
        return b"\x00\x00\x00\x02" + shape + color * (size * size) + mask + position

    async def backend(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        state["connections"] += 1
        try:
            writer.write(b"RFB 003.008\n")
            await writer.drain()
            assert await reader.readexactly(12) == b"RFB 003.008\n"
            writer.write(b"\x01\x02")
            await writer.drain()
            assert await reader.readexactly(1) == b"\x02"
            challenge = bytes(range(16))
            writer.write(challenge)
            await writer.drain()
            assert await reader.readexactly(16) == vnc_auth_response(
                challenge, derive_vnc_password(PASSWORD)
            )
            writer.write(b"\x00\x00\x00\x00")
            await writer.drain()
            await reader.readexactly(1)  # ClientInit
            name = b"Synthetic remote desktop - not the real PC [RemoteDesktop cursor-free v1]"
            writer.write(
                struct.pack(">HH", WIDTH, HEIGHT)
                + pixel_format
                + struct.pack(">I", len(name))
                + name
            )
            await writer.drain()
            sent = False
            while True:
                kind = (await reader.readexactly(1))[0]
                if kind == 0:
                    await reader.readexactly(19)
                elif kind == 2:
                    count = struct.unpack(">xH", await reader.readexactly(3))[0]
                    encoding_data = await reader.readexactly(count * 4)
                    if cursor_test:
                        encodings = struct.unpack(f">{count}i", encoding_data)
                        assert -239 in encodings and -232 in encodings
                        state["cursor_negotiations"] = state.get("cursor_negotiations", 0) + 1
                elif kind == 3:
                    request = await reader.readexactly(9)
                    if not sent or not request[0]:
                        await release_frame.wait()
                        writer.write(
                            b"\x00\x00\x00\x01"
                            + struct.pack(">HHHHi", 0, 0, WIDTH, HEIGHT, 0)
                            + pixels
                        )
                        if cursor_test and not sent:
                            writer.write(cursor_update())
                            cursor_clients.add(writer)
                        await writer.drain()
                        sent = True
                elif kind == 4:
                    await reader.readexactly(7)
                    state["inputs"] += 1
                elif kind == 5:
                    await reader.readexactly(5)
                    state["inputs"] += 1
                elif kind == 6:
                    length = struct.unpack(">3xI", await reader.readexactly(7))[0]
                    await reader.readexactly(length)
                else:
                    raise AssertionError(f"Unexpected client message {kind}")
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            cursor_clients.discard(writer)
            writer.close()
            with contextlib.suppress(ConnectionError):
                await writer.wait_closed()

    server = await asyncio.start_server(backend, "127.0.0.1", 0)
    assert server.sockets
    settings = Settings(
        Path(__file__).resolve().parents[1],
        PASSWORD,
        derive_vnc_password(PASSWORD),
        port=0,
        vnc_port=server.sockets[0].getsockname()[1],
    )
    controller = StreamingController(settings.project_root)
    handoff = "--handoff" in sys.argv
    controller.enabled = handoff  # Explicit live option; otherwise no monitor changes.
    simulated = {"unlocked": False, "available": True}
    if handoff:
        original_state = controller.public_state

        def simulated_state():
            value = original_state()
            value["unlocked"] = simulated["unlocked"] and value["unlocked"]
            value["available"] = simulated["available"]
            return value

        controller.public_state = simulated_state
        if os.environ.get("PREVNC_TEST_OWNER_PID"):
            controller.owner_pid = int(os.environ["PREVNC_TEST_OWNER_PID"])
    app = create_app(settings, controller)

    async def fixture_state(request):
        return web.json_response(state)

    app.router.add_get("/__fixture/state", fixture_state)
    if cursor_test:
        async def change_cursor(_request):
            nonlocal cursor_revision
            cursor_revision += 1
            for writer in cursor_clients:
                if not writer.is_closing():
                    writer.write(cursor_update())
            return web.json_response({"revision": cursor_revision})

        app.router.add_post("/__fixture/cursor", change_cursor)
    if "--hold-frame" in sys.argv:
        async def allow_frame(_request):
            release_frame.set()
            return web.json_response({"released": True})

        app.router.add_post("/__fixture/release-frame", allow_frame)
    if handoff:

        async def console_state(request):
            if request.remote != "127.0.0.1":
                raise web.HTTPForbidden()
            body = await request.json()
            simulated.update(
                unlocked=bool(body.get("unlocked")), available=bool(body.get("available", True))
            )
            return web.json_response(simulated)

        app.router.add_post("/__fixture/console", console_state)
    runner = web.AppRunner(app, access_log=None)
    try:
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = runner.addresses[0][1]
        print(f"http://127.0.0.1:{port}", flush=True)
        await asyncio.Event().wait()
    finally:
        release_frame.set()
        server.close()
        await server.wait_closed()
        await runner.cleanup()


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main())
