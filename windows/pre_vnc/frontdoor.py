"""Optional TCP SNI relay and authenticated LAN leases for Mac HTTPS routes."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import suppress
import hashlib
import hmac
from ipaddress import IPv4Address
import json
from pathlib import Path
import re
import secrets
import socket
import sys

DOMAIN = 'personal.serverregister.link'
LABEL = r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?'
HOST = re.compile(rf'{LABEL}(?:\.{LABEL})?\.{re.escape(DOMAIN)}', re.ASCII | re.I)
PC_LABEL = re.compile(r'r1-[a-z0-9](?:[a-z0-9-]{0,58}[a-z0-9])?')
CODE = re.compile(r'[0-9a-f]{32}')
HELLO_TIMEOUT = 2
CONNECT_TIMEOUT = 1
MAC_HANDSHAKE_BUDGET = 7.5
MAC_CONNECT_TIMEOUT = 1.5
MAC_REPLY_TIMEOUT = 3
MAC_RETRY_DELAY = 0.15
MAC_MAX_RETRY_DELAY = 0.6
IDLE_TIMEOUT = 7200
LEASE_SECONDS = 45
RENEW_SECONDS = 10
BUFFER = 64 * 1024
MAX_CLIENTS = 256
MAX_LEASES = 64
CONTROL_PORT = 9444
PUBLIC_LISTENER = 9443


class InvalidHello(ValueError):
    pass


class Fields:
    def __init__(self, data):
        self.data = data
        self.offset = 0

    def take(self, size):
        end = self.offset + size
        if end > len(self.data):
            raise InvalidHello
        value = self.data[self.offset:end]
        self.offset = end
        return value

    def number(self, size):
        return int.from_bytes(self.take(size), 'big')

    def vector(self, size):
        return self.take(self.number(size))

    def __bool__(self):
        return self.offset < len(self.data)


def hostname(hello):
    fields = Fields(hello)
    fields.take(34)  # Legacy version and random
    fields.vector(1)  # Session ID
    fields.vector(2)  # Cipher suites
    fields.vector(1)  # Compression methods
    if not fields:
        raise InvalidHello
    extensions = Fields(fields.vector(2))
    if fields:
        raise InvalidHello
    host = None
    while extensions:
        kind = extensions.number(2)
        payload = extensions.vector(2)
        if kind != 0:
            continue
        if host is not None:
            raise InvalidHello
        extension = Fields(payload)
        names = Fields(extension.vector(2))
        if extension:
            raise InvalidHello
        # RFC 6066 defines a single name type, host_name, in ServerNameList.
        if names.number(1) != 0:
            raise InvalidHello
        host = names.vector(2).decode('ascii', errors='replace').lower()
        if names:
            raise InvalidHello
    if host is None or HOST.fullmatch(host) is None:
        raise InvalidHello
    return host


async def read_hello(reader):
    """Read complete TLS records and retain exactly the bytes sent by the client."""
    wire = bytearray()
    handshake = bytearray()
    size = 4
    while len(handshake) < size:
        header = await reader.readexactly(5)
        length = int.from_bytes(header[3:], 'big')
        if (header[0] != 22 or header[1] != 3 or not 0 < length <= 16384
                or len(wire) + 5 + length > BUFFER):
            raise InvalidHello
        payload = await reader.readexactly(length)
        wire.extend(header)
        wire.extend(payload)
        handshake.extend(payload)
        if len(handshake) >= 4:
            size = 4 + int.from_bytes(handshake[1:4], 'big')
            if handshake[0] != 1 or size > BUFFER:
                raise InvalidHello
    return hostname(handshake[4:size]), wire


def is_pc_name(host):
    label = host.removesuffix('.' + DOMAIN)
    return PC_LABEL.fullmatch(label) is not None


async def exchange_hello(upstream, writer, hello, reply_timeout):
    writer.write(hello)
    await asyncio.wait_for(writer.drain(), CONNECT_TIMEOUT)
    return await asyncio.wait_for(upstream.read(BUFFER), reply_timeout)


async def connect_mac(backend, hello):
    delay = MAC_RETRY_DELAY
    async with asyncio.timeout(MAC_HANDSHAKE_BUDGET):
        while True:
            writer = None
            reply = b''
            try:
                async with asyncio.timeout(MAC_CONNECT_TIMEOUT):
                    upstream, writer = await asyncio.open_connection(*backend)
                keepalive(writer)
                reply = await exchange_hello(upstream, writer, hello, MAC_REPLY_TIMEOUT)
                if reply:
                    return upstream, writer, reply
            except (OSError, asyncio.TimeoutError):
                pass
            finally:
                if writer is not None and not reply:
                    # Discard the abandoned socket immediately. Only the buffered
                    # hello can be replayed, before the client gets any reply.
                    writer.transport.abort()
            await asyncio.sleep(delay)
            delay = min(delay * 2, MAC_MAX_RETRY_DELAY)


async def relay(client, upstream, client_writer, upstream_writer, first_reply):
    clock = asyncio.get_running_loop().time
    last_activity = clock()

    async def pump(reader, writer):
        nonlocal last_activity
        while data := await reader.read(BUFFER):
            writer.write(data)
            await asyncio.wait_for(writer.drain(), 15)
            last_activity = clock()
        writer.write_eof()

    if not first_reply:
        return
    client_writer.write(first_reply)
    await asyncio.wait_for(client_writer.drain(), HELLO_TIMEOUT)
    tasks = [asyncio.create_task(pump(client, upstream_writer)),
             asyncio.create_task(pump(upstream, client_writer))]
    try:
        # Either direction can remain quiet while the other streams. TCP keepalive
        # detects dead peers, while a half-close gets a short drain window.
        while (timeout := IDLE_TIMEOUT - (clock() - last_activity)) > 0:
            done, pending = await asyncio.wait(tasks, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            if done:
                if pending and all(task.exception() is None for task in done):
                    await asyncio.wait(pending, timeout=15)
                break
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def keepalive(writer):
    writer.get_extra_info('socket').setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)


async def close(writer):
    writer.close()
    with suppress(OSError, asyncio.TimeoutError):
        await asyncio.wait_for(writer.wait_closed(), CONNECT_TIMEOUT)


def mac_name(host):
    return isinstance(host, str) and HOST.fullmatch(host) and not is_pc_name(host)


def signature(code, nonce, value):
    message = json.dumps([nonce, value], ensure_ascii=True, separators=(',', ':')).encode()
    return hmac.new(bytes.fromhex(code), message, hashlib.sha256).hexdigest()


async def receive(reader):
    return json.loads(await reader.readline())


async def send(writer, value):
    writer.write(json.dumps(value, separators=(',', ':')).encode() + b'\n')
    await writer.drain()


class FrontDoor:
    def __init__(self, pc, code=None, legacy_mac=None):
        self.pc = pc
        self.code = code
        self.legacy_mac = legacy_mac
        self.leases = {}
        self.clients = 0
        self.controls = 0

    def backend(self, host):
        entry = self.leases.get(host)
        if entry and entry[2] > asyncio.get_running_loop().time():
            return entry[0]
        if self.legacy_mac and host.count('.') == DOMAIN.count('.') + 1 and not is_pc_name(host):
            return self.legacy_mac
        return self.pc

    async def proxy(self, reader, writer):
        if self.clients >= MAX_CLIENTS:
            writer.close()
            return
        self.clients += 1
        upstream_writer = None
        try:
            host, hello = await asyncio.wait_for(read_hello(reader), HELLO_TIMEOUT)
            backend = self.backend(host)
            if backend == self.pc:
                upstream, upstream_writer = await asyncio.wait_for(
                    asyncio.open_connection(*backend), CONNECT_TIMEOUT)
                keepalive(upstream_writer)
                first_reply = await exchange_hello(upstream, upstream_writer, hello, HELLO_TIMEOUT)
            else:
                upstream, upstream_writer, first_reply = await connect_mac(backend, hello)
            keepalive(writer)
            await relay(reader, upstream, writer, upstream_writer, first_reply)
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, InvalidHello):
            pass
        finally:
            try:
                if upstream_writer is not None:
                    await close(upstream_writer)
            finally:
                try:
                    await close(writer)
                finally:
                    self.clients -= 1

    async def control(self, reader, writer):
        if self.controls >= 16:
            writer.close()
            return
        self.controls += 1
        try:
            await asyncio.wait_for(self.exchange(reader, writer), HELLO_TIMEOUT)
        except (OSError, asyncio.TimeoutError, ValueError, TypeError):
            pass
        finally:
            try:
                await close(writer)
            finally:
                self.controls -= 1

    async def exchange(self, reader, writer):
        if self.code is None:
            return
        nonce = secrets.token_hex(16)
        await send(writer, [nonce, signature(self.code, nonce, 'frontdoor-v1')])
        request = await receive(reader)
        if not isinstance(request, list) or len(request) != 2 or not isinstance(request[1], str):
            return
        command, proof = request
        if not hmac.compare_digest(signature(self.code, nonce, command), proof):
            return
        if command == ['pair']:
            await send(writer, [True, signature(self.code, nonce, [True, command])])
            return
        if not isinstance(command, list) or len(command) != 4:
            return
        action, host, port, owner = command
        if (not mac_name(host) or type(port) is not int or not 1 <= port <= 65535
                or not isinstance(owner, str) or CODE.fullmatch(owner) is None):
            return
        host = host.lower()
        address = writer.get_extra_info('peername')[0]
        now = asyncio.get_running_loop().time()
        self.leases = {name: lease for name, lease in self.leases.items() if lease[2] > now}
        existing = self.leases.get(host)
        peer = (address, port)
        accepted = False
        if action == 'register' and (existing is None or existing[0][0] == address):
            if existing or len(self.leases) < MAX_LEASES:
                self.leases[host] = (peer, owner, now + LEASE_SECONDS)
                accepted = True
        elif action == 'remove' and existing and existing[:2] == (peer, owner):
            del self.leases[host]
            accepted = True
        response = [accepted, command]
        await send(writer, [accepted, signature(self.code, nonce, response)])


async def lease(pc, code, command):
    async def exchange():
        reader, writer = await asyncio.open_connection(pc, CONTROL_PORT, limit=2048)
        try:
            greeting = await receive(reader)
            if not isinstance(greeting, list) or len(greeting) != 2:
                return False
            nonce, proof = greeting
            if (not isinstance(nonce, str) or CODE.fullmatch(nonce) is None
                    or not isinstance(proof, str)
                    or not hmac.compare_digest(proof, signature(code, nonce, 'frontdoor-v1'))):
                return False
            await send(writer, [command, signature(code, nonce, command)])
            result = await receive(reader)
            return (isinstance(result, list) and len(result) == 2 and result[0] is True
                    and isinstance(result[1], str)
                    and hmac.compare_digest(result[1], signature(code, nonce, [True, command])))
        finally:
            await close(writer)
    try:
        return await asyncio.wait_for(exchange(), HELLO_TIMEOUT + CONNECT_TIMEOUT)
    except (OSError, asyncio.TimeoutError, ValueError, TypeError):
        return False


def endpoint(value):
    try:
        host, port = value.split(':')
        number = int(port)
        if 1 <= number <= 65535:
            return str(IPv4Address(host)), number
    except ValueError:
        pass
    raise argparse.ArgumentTypeError('Use an IPv4 address and TCP port.')


async def serve(args, code):
    router = FrontDoor(args.pc, code, args.legacy_mac)
    public = await asyncio.start_server(router.proxy, *args.listen)
    async with public:
        if code is None:
            await public.serve_forever()
        else:
            control = await asyncio.start_server(router.control, *args.control, limit=2048)
            async with control:
                await public.serve_forever()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--listen', type=endpoint, default=('0.0.0.0', PUBLIC_LISTENER))
    parser.add_argument('--pc', type=endpoint, default=('127.0.0.1', 8444))
    parser.add_argument('--legacy-mac', type=endpoint)
    parser.add_argument('--control', type=endpoint, default=('0.0.0.0', CONTROL_PORT))
    parser.add_argument('--pairing-file', type=Path)
    args = parser.parse_args()
    if (args.listen[1] == args.pc[1] or args.listen[1] == args.control[1]
            or args.legacy_mac and args.listen[1] == args.legacy_mac[1]):
        parser.error('Use different listener and backend ports.')
    code = None
    if args.pairing_file:
        try:
            code = args.pairing_file.read_text(encoding='ascii').strip()
        except (OSError, UnicodeError):
            parser.error('Cannot read the pairing file.')
        if CODE.fullmatch(code) is None:
            parser.error('The pairing file must contain the Windows host pairing code.')
    try:
        asyncio.run(serve(args, code))
    except KeyboardInterrupt:
        return 0
    except OSError:
        print('Could not bind the Remote Desktop HTTPS front door.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
