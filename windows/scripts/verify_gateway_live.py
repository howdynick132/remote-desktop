"""Verify that the running public HTTPS session delivers actual RFB pixels."""

from __future__ import annotations

import asyncio
import struct
import sys
from pathlib import Path

from aiohttp import ClientSession, ClientTimeout, WSMsgType

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from pre_vnc.background import control  # noqa: E402
from pre_vnc.config import load_settings  # noqa: E402


async def verify(url, password):
    async with ClientSession(timeout=ClientTimeout(total=15), trust_env=False) as session:
        async with session.post(url + "/login", data={"password": password},
                                headers={"Origin": url}, allow_redirects=False) as response:
            if response.status != 302:
                raise RuntimeError(f"Gateway login returned HTTP {response.status}")

        async with session.ws_connect(url + "/websockify", origin=url) as ws:
            buffer = bytearray()

            async def read(size):
                while len(buffer) < size:
                    message = await ws.receive(timeout=8)
                    if message.type != WSMsgType.BINARY:
                        raise RuntimeError(f"Expected binary RFB data, received {message.type.name}")
                    buffer.extend(message.data)
                value = bytes(buffer[:size])
                del buffer[:size]
                return value

            if await read(12) != b"RFB 003.008\n":
                raise RuntimeError("Gateway did not present an RFB 3.8 banner")
            await ws.send_bytes(b"RFB 003.008\n")
            if await read(2) != b"\x01\x01":
                raise RuntimeError("Gateway did not offer its bridge security type")
            await ws.send_bytes(b"\x01")
            if await read(4) != bytes(4):
                raise RuntimeError("Bridge security negotiation failed")
            await ws.send_bytes(b"\x01")

            header = await read(24)
            width, height = struct.unpack(">HH", header[:4])
            bits = header[4]
            name_length = struct.unpack(">I", header[20:24])[0]
            if not (0 < width <= 16384 and 0 < height <= 16384 and bits in {8, 16, 32} and name_length <= 4096):
                raise RuntimeError("Invalid RFB framebuffer metadata")
            await read(name_length)
            await ws.send_bytes(struct.pack(">BBHi", 2, 0, 1, 0))  # Raw encoding.
            await ws.send_bytes(struct.pack(">BBHHHH", 3, 0, 0, 0, min(width, 64), min(height, 64)))
            while True:
                kind = (await read(1))[0]
                if kind == 2:  # Bell.
                    continue
                if kind == 3:  # Clipboard, ignored and never logged.
                    length = struct.unpack(">xxxI", await read(7))[0]
                    if length > 1024 * 1024:
                        raise RuntimeError("Unexpected clipboard length")
                    await read(length)
                    continue
                if kind != 0:
                    raise RuntimeError("Unexpected RFB update")
                rectangles = struct.unpack(">xH", await read(3))[0]
                if not rectangles:
                    continue
                _, _, cols, rows, encoding = struct.unpack(">HHHHi", await read(12))
                size = cols * rows * (bits // 8)
                if encoding != 0 or not 0 < size <= 64 * 1024 * 1024:
                    raise RuntimeError("Invalid raw RFB rectangle")
                # Read pixels without saving or rendering a screenshot.
                await read(size)
                return width, height, size


async def main():
    state = control(PROJECT_ROOT)
    url = (state or {}).get("url", "")
    if not url.startswith("https://"):
        raise RuntimeError("Start a public HTTPS bridge before running the framebuffer check.")
    settings = load_settings(PROJECT_ROOT)
    async with asyncio.timeout(30):
        width, height, size = await verify(url, settings.gateway_password)
    print(f"LIVE_GATEWAY_RFB=PASS framebuffer={width}x{height} pixel_bytes={size}")


if __name__ == "__main__":
    asyncio.run(main())
