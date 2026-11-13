"""Owned loopback-only codec/relay impairment probe, never touches live engines.

Started by browser_relay_recovery.cjs. Encoded synthetic frames come from its
browser, not a host capture. Delays affect only this test socket's send wrapper.
"""
import argparse
import asyncio
from contextlib import suppress
import json
from pathlib import Path
import sys

from aiohttp import WSMsgType, web

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pre_vnc.media_relay import MediaRelay  # noqa: E402


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--candidate', type=Path, required=True)
    parser.add_argument('--baseline', type=Path, required=True)
    args = parser.parse_args()
    states = {}

    async def index(request):
        return web.Response(content_type='text/html', text='''<title>Owned relay recovery test</title>
<h1>Controlled synthetic media</h1><p>No personal desktop or host input</p>
<canvas width="1920" height="1080" style="width:45%"></canvas>
<canvas width="1920" height="1080" style="width:45%"></canvas>''')

    async def state(request):
        return web.json_response(states.get(request.match_info['mode'], {}))

    async def socket(request):
        mode = request.match_info['mode']
        ws = web.WebSocketResponse(compress=False, max_msg_size=16 * 1024 * 1024)
        await ws.prepare(request)
        relay = MediaRelay() if mode == 'candidate' else None
        fifo = asyncio.Queue()
        delay = 0.0
        peak = 0
        offered = sent = 0

        async def send(data):
            nonlocal sent
            if data and data[0] == 2:
                if delay:
                    await asyncio.sleep(delay)
                sent += 1
            await ws.send_bytes(data)

        async def legacy_sender():
            while True:
                await send(await fifo.get())

        async def request_idr(data):
            assert data == bytes((2, 0))
            await ws.send_str('{"requestIdr":true}')

        tasks = [asyncio.create_task(relay.send(send, ws.send_str) if relay else legacy_sender())]
        if relay:
            tasks.append(asyncio.create_task(relay.monitor(request_idr)))
        try:
            async for message in ws:
                if message.type == WSMsgType.BINARY:
                    data = message.data
                    if relay and relay.consume_echo(data):
                        continue
                    if not data or data[0] not in (2, 3):
                        continue
                    offered += data[0] == 2
                    if relay:
                        relay.offer(data)
                    else:
                        fifo.put_nowait(data)
                        peak = max(peak, fifo.qsize())
                elif message.type == WSMsgType.TEXT:
                    value = json.loads(message.data)
                    delay = min(.100, max(0.0, value.get('delayMs', 0) / 1000))
                states[mode] = {
                    'scope': 'Isolated actual WebSocket and synthetic encoded media; not live WAN',
                    'offeredVideo': offered, 'sentVideo': sent,
                    'peakLegacyQueue': peak,
                    **(relay.snapshot() if relay else {}),
                }
        finally:
            if relay:
                relay.close()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        return ws

    app = web.Application()
    app.router.add_get('/', index)
    app.router.add_get('/state/{mode:baseline|candidate}', state)
    app.router.add_get('/ws/{mode:baseline|candidate}', socket)
    app.router.add_static('/candidate/static/', args.candidate)
    app.router.add_static('/baseline/static/', args.baseline)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, '127.0.0.1', 0)
    await site.start()
    print(json.dumps({'port': runner.addresses[0][1]}), flush=True)
    try:
        # The venv launcher can have a second Windows Python process. Parent
        # terminate alone may orphan it; EOF on the owned pipe stops both.
        await asyncio.to_thread(sys.stdin.buffer.read, 1)
    finally:
        with suppress(Exception):
            await runner.cleanup()


if __name__ == '__main__':
    asyncio.run(main())
