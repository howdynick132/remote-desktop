"""Local QA only. Never loaded by launch.py or deployed as a capture fallback."""
import asyncio
import json
from pathlib import Path
import sys
import os
SOURCE_ROOT = Path(os.environ.get('REMOTE_DESKTOP_ROOT', str(Path(__file__).resolve().parents[1])))
sys.path.insert(0, str(SOURCE_ROOT))
from aiohttp import web
from mac_remote.gateway import create_app

ROOT = SOURCE_ROOT
fixture = Path(sys.argv[1]).read_bytes()
writers = set()
packets = []
offset = 0
while offset < len(fixture):
    length = int.from_bytes(fixture[offset:offset+4], 'big'); offset += 4
    packets.append(fixture[offset:offset+length]); offset += length
class Fake:
    @staticmethod
    async def status(root): return {'ready': True, 'message': 'SYNTHETIC CODEC TEST — NOT A LIVE MAC SCREEN'}
    @staticmethod
    async def packet(reader):
        from mac_remote.native import packet
        return await packet(reader)
    @staticmethod
    async def connect(root, operation, *, cursor_hidden=True):
        reader, writer = await asyncio.open_connection('127.0.0.1', 16091)
        writer.write(b'hidden\n' if cursor_hidden else b'visible\n')
        await writer.drain()
        return reader, writer
async def stream(reader, writer):
    from mac_remote.native import MAX_PACKET
    writers.add(writer)
    try:
        hidden = await asyncio.wait_for(reader.readline(), 2) == b'hidden\n'
        cursor = b'\1' + json.dumps({'type': 'cursor', 'hidden': hidden, 'id': 0, 'ok': True, 'initial': True}).encode()
        writer.write(len(cursor).to_bytes(4, 'big') + cursor)
        await writer.drain()
        for _ in range(50):
            for packet in packets:
                writer.write(len(packet).to_bytes(4,'big') + packet); await writer.drain()
                if packet[0] == 2: await asyncio.sleep(1/60)
    except (OSError, asyncio.CancelledError): pass
    finally: writers.discard(writer); writer.close()
async def main():
    server = await asyncio.start_server(stream, '127.0.0.1', 16091)
    app=create_app(ROOT, 'test-only-password', backend=Fake)
    async def disconnect(request):
        for writer in tuple(writers): writer.close()
        return web.json_response({'testOnly': True})
    app.router.add_post('/api/test/disconnect', disconnect)
    runner=web.AppRunner(app, access_log=None)
    await runner.setup(); await web.TCPSite(runner, '127.0.0.1', 16080).start()
    print('Synthetic QA http://127.0.0.1:16080; NOT live desktop',flush=True)
    try: await asyncio.Future()
    finally: server.close();await runner.cleanup()
asyncio.run(main())
