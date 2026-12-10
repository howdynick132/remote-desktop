from __future__ import annotations

import asyncio
import struct
from dataclasses import dataclass

from Crypto.Cipher import DES


class RfbError(RuntimeError):
    pass


class RfbAuthError(RfbError):
    pass


class RfbCursorPolicyError(RfbError):
    pass


CURSOR_EXCLUDED_SUFFIX = b" [RemoteDesktop cursor-free v1]"


async def cursor_excluded_server_init(reader: asyncio.StreamReader) -> bytes:
    """Only forward ServerInit from the cursor-excluding recovery build."""
    header = await reader.readexactly(24)
    length = struct.unpack_from(">I", header, 20)[0]
    if length > 4096:
        raise RfbError("oversized desktop name")
    name = await reader.readexactly(length)
    if not name.endswith(CURSOR_EXCLUDED_SUFFIX):
        raise RfbCursorPolicyError("VNC did not confirm cursor-excluded capture")
    name = name.removesuffix(CURSOR_EXCLUDED_SUFFIX)
    return header[:20] + struct.pack(">I", len(name)) + name


def _reverse_bits(value: int) -> int:
    result = 0
    for _ in range(8):
        result = (result << 1) | (value & 1)
        value >>= 1
    return result


def vnc_auth_response(challenge: bytes, password: str) -> bytes:
    """Implement the classic VNC DES challenge response."""
    if len(challenge) != 16:
        raise ValueError("VNC challenge must be exactly 16 bytes")
    key_source = password.encode("ascii")[:8].ljust(8, b"\0")
    key = bytes(_reverse_bits(byte) for byte in key_source)
    return DES.new(key, DES.MODE_ECB).encrypt(challenge)


async def _read_reason(reader: asyncio.StreamReader) -> str:
    length = struct.unpack(">I", await reader.readexactly(4))[0]
    if length > 4096:
        return "server returned an oversized failure reason"
    return (await reader.readexactly(length)).decode("utf-8", errors="replace")


@dataclass
class RfbBackend:
    host: str
    port: int
    password: str
    reader: asyncio.StreamReader | None = None
    writer: asyncio.StreamWriter | None = None

    async def connect_and_authenticate(self) -> None:
        """Authenticate with classic VNC auth, falling back to RFB 3.3.

        Recent UltraVNC advertises proprietary security types under RFB 3.8
        even when its configured password is the classic VNC password.  Its
        RFB 3.3 compatibility path selects that classic type directly.
        """
        self.reader, self.writer = await asyncio.open_connection(self.host, self.port)
        server_version = await self.reader.readexactly(12)
        if not server_version.startswith(b"RFB 003.008"):
            raise RfbError(f"unsupported VNC protocol banner: {server_version!r}")
        self.writer.write(b"RFB 003.008\n")
        await self.writer.drain()

        count = (await self.reader.readexactly(1))[0]
        if count == 0:
            raise RfbError(await _read_reason(self.reader))
        security_types = await self.reader.readexactly(count)
        if 2 not in security_types:
            await self.close()
            await self._connect_rfb33()
            return
        self.writer.write(b"\x02")
        await self.writer.drain()
        await self._complete_vnc_auth()

    async def _connect_rfb33(self) -> None:
        self.reader, self.writer = await asyncio.open_connection(self.host, self.port)
        server_version = await self.reader.readexactly(12)
        if not server_version.startswith(b"RFB 003."):
            raise RfbError(f"unsupported VNC protocol banner: {server_version!r}")
        self.writer.write(b"RFB 003.003\n")
        await self.writer.drain()
        security_type = struct.unpack(">I", await self.reader.readexactly(4))[0]
        if security_type == 0:
            raise RfbError(await _read_reason(self.reader))
        if security_type != 2:
            raise RfbError(f"UltraVNC RFB 3.3 fallback selected security type {security_type}")
        await self._complete_vnc_auth()

    async def _complete_vnc_auth(self) -> None:
        assert self.reader is not None and self.writer is not None
        challenge = await self.reader.readexactly(16)
        self.writer.write(vnc_auth_response(challenge, self.password))
        await self.writer.drain()
        result = struct.unpack(">I", await self.reader.readexactly(4))[0]
        if result != 0:
            # RFB 3.3 has no trailing error string. Even with 3.8 some
            # backends close immediately after rejecting the challenge.
            raise RfbAuthError("UltraVNC rejected VNC authentication")

    async def close(self) -> None:
        if self.writer is not None:
            self.writer.close()
            try:
                await self.writer.wait_closed()
            except ConnectionError:
                pass
