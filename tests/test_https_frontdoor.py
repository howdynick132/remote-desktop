import asyncio
from contextlib import AsyncExitStack, suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path
import ssl
import sys
import tempfile
import unittest
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from windows.pre_vnc import frontdoor

PC = 'r1-fixture.' + frontdoor.DOMAIN
MAC = 'fixture.owner.' + frontdoor.DOMAIN
CODE = '76' * 16
OWNER = '15' * 16


def tls_contexts(directory, hostname):
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(hours=1)).not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False)
            .sign(key, hashes.SHA256()))
    pem = cert.public_bytes(serialization.Encoding.PEM)
    cert_path, key_path = directory / 'cert.pem', directory / 'key.pem'
    cert_path.write_bytes(pem)
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(cert_path, key_path)
    client = ssl.create_default_context(cadata=pem.decode())
    return server, client


class FrontDoorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.stack = AsyncExitStack()
        await self.stack.__aenter__()
        self.addAsyncCleanup(self.stack.aclose)
        self.temp = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))

    async def listen(self, handler, context=None):
        server = await asyncio.start_server(handler, '127.0.0.1', 0, ssl=context)
        await self.stack.enter_async_context(server)
        return server.sockets[0].getsockname()[1]

    async def echo(self, reader, writer):
        try:
            writer.write(await asyncio.wait_for(reader.readexactly(5), 2))
            await writer.drain()
        finally:
            await frontdoor.close(writer)

    async def verify(self, port, host, context):
        reader, writer = await asyncio.wait_for(asyncio.open_connection(
            '127.0.0.1', port, ssl=context, server_hostname=host), 3)
        try:
            writer.write(b'hello')
            await writer.drain()
            self.assertEqual(await asyncio.wait_for(reader.readexactly(5), 2), b'hello')
        finally:
            await frontdoor.close(writer)

    async def test_pairing_routes_two_real_tls_backends_and_removes_lease(self):
        pc_context, pc_trust = tls_contexts(self.temp, PC)
        mac_context, mac_trust = tls_contexts(self.temp, MAC)
        pc = await self.listen(self.echo, pc_context)
        mac = await self.listen(self.echo, mac_context)
        relay = frontdoor.FrontDoor(('127.0.0.1', pc), CODE)
        public = await self.listen(relay.proxy)
        control = await self.listen(relay.control)
        request = [MAC, mac, OWNER]
        with patch.object(frontdoor, 'CONTROL_PORT', control):
            self.assertFalse(await frontdoor.lease('127.0.0.1', '89' * 16, ['register', *request]))
            self.assertTrue(await frontdoor.lease('127.0.0.1', CODE, ['pair']))
            self.assertFalse(await frontdoor.lease('127.0.0.1', CODE, ['register', PC, mac, OWNER]))
            self.assertTrue(await frontdoor.lease('127.0.0.1', CODE, ['register', *request]))
            self.assertEqual(relay.backend(MAC), ('127.0.0.1', mac))
            await self.verify(public, PC, pc_trust)
            await self.verify(public, MAC, mac_trust)
            self.assertFalse(await frontdoor.lease('127.0.0.1', CODE, ['remove', MAC, mac, '92' * 16]))
            self.assertTrue(await frontdoor.lease('127.0.0.1', CODE, ['remove', *request]))
            self.assertEqual(relay.backend(MAC), ('127.0.0.1', pc))

    async def test_clienthello_across_tls_records(self):
        incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
        context = ssl.create_default_context()
        client = context.wrap_bio(incoming, outgoing, server_hostname=MAC.upper())
        with self.assertRaises(ssl.SSLWantReadError):
            client.do_handshake()
        hello = outgoing.read()
        payload = hello[5:]
        parts = (payload[:2], payload[2:17], payload[17:])
        fragmented = b''.join(hello[:3] + len(part).to_bytes(2, 'big') + part for part in parts)
        stream = asyncio.StreamReader()
        stream.feed_data(fragmented + b'earlier-read application bytes')
        self.assertEqual(await frontdoor.read_hello(stream), (MAC, fragmented))
        self.assertEqual(await stream.read(100), b'earlier-read application bytes')

    async def test_unavailable_backend_is_bounded_and_cleans_up(self):
        resolver = frontdoor.FrontDoor(('127.0.0.1', 1))
        listener = await self.listen(resolver.proxy)
        client_reader, client_writer = await asyncio.open_connection('127.0.0.1', listener)
        incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
        tls = ssl.create_default_context().wrap_bio(incoming, outgoing, server_hostname=PC)
        with self.assertRaises(ssl.SSLWantReadError):
            tls.do_handshake()

        async def unreachable(*args):
            await asyncio.sleep(10)

        start = asyncio.get_running_loop().time()
        with patch.object(frontdoor.asyncio, 'open_connection', unreachable):
            client_writer.write(outgoing.read())
            await client_writer.drain()
            with suppress(ConnectionResetError):
                self.assertEqual(await asyncio.wait_for(client_reader.read(1), 1.8), b'')
        self.assertLess(asyncio.get_running_loop().time() - start, 1.8)
        await frontdoor.close(client_writer)
        for _ in range(10):
            if resolver.clients == 0:
                break
            await asyncio.sleep(.02)
        self.assertEqual(resolver.clients, 0)
