"""Authenticated end-to-end check from the local gateway to a VNC framebuffer."""

from __future__ import annotations

import asyncio
import struct
import sys
from pathlib import Path

from aiohttp import ClientSession, CookieJar, WSMsgType

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from pre_vnc.config import load_settings  # noqa: E402


async def _binary(ws) -> bytes:
    message = await ws.receive(timeout=10)
    if message.type is not WSMsgType.BINARY:
        raise RuntimeError(f"expected binary RFB data, received {message.type.name}")
    return bytes(message.data)


async def main() -> None:
    settings = load_settings(PROJECT_ROOT)
    base_url = f"http://{settings.host}:{settings.port}"
    async with ClientSession(cookie_jar=CookieJar(unsafe=True)) as session:
        async with session.post(
            f"{base_url}/login",
            data={"password": settings.gateway_password},
            allow_redirects=False,
        ) as response:
            if response.status != 302:
                raise RuntimeError(f"gateway login returned HTTP {response.status}")

        async with session.ws_connect(
            f"{base_url}/websockify",
            origin=base_url,
            timeout=10,
        ) as ws:
            if await _binary(ws) != b"RFB 003.008\n":
                raise RuntimeError("gateway did not present an RFB 3.8 banner")
            await ws.send_bytes(b"RFB 003.008\n")
            if await _binary(ws) != b"\x01\x01":
                raise RuntimeError("gateway did not offer its authenticated bridge security type")
            await ws.send_bytes(b"\x01")
            if await _binary(ws) != b"\x00\x00\x00\x00":
                raise RuntimeError("gateway bridge security negotiation failed")
            await ws.send_bytes(b"\x01")

            server_init = bytearray()
            while len(server_init) < 24:
                server_init.extend(await _binary(ws))
            width, height = struct.unpack(">HH", server_init[:4])
            name_length = struct.unpack(">I", server_init[20:24])[0]
            if name_length > 4096:
                raise RuntimeError("VNC server name is unreasonably large")
            while len(server_init) < 24 + name_length:
                server_init.extend(await _binary(ws))
            if width == 0 or height == 0:
                raise RuntimeError(f"VNC returned an invalid framebuffer size: {width}x{height}")
            print(f"LIVE_GATEWAY_RFB=PASS framebuffer={width}x{height}")


if __name__ == "__main__":
    asyncio.run(main())
