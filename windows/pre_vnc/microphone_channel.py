"""Authenticated, lease-bound live microphone channels; no retained audio."""
import asyncio
import contextlib
import hmac
import time

from aiohttp import web, WSMsgType, ClientError

from .microphone import CableOutput, FRAME_BYTES


async def agent_microphone(agent, request):
    nonce = request.query.get('nonce', '')
    if (not agent.owner or not agent.session.get('unlocked') or not agent.owner_nonce
            or not hmac.compare_digest(nonce, agent.owner_nonce)):
        raise web.HTTPForbidden(text='Active unlocked console lease required')
    if getattr(agent, 'microphone_socket', None) is not None:
        raise web.HTTPConflict(text='A microphone is already connected')
    ws = web.WebSocketResponse(heartbeat=5, max_msg_size=2048)
    # Claim before device setup/handshake to serialize competing requests.
    agent.microphone_socket = ws
    output = None
    try:
        output = CableOutput()
        await ws.prepare(request)
        await ws.send_json({'ready': True, 'input': 'CABLE Output', 'sample_rate': 48000})
        last = time.monotonic()
        budget, refill = 10., last
        while (not ws.closed and agent.owner and agent.session.get('unlocked')
               and agent.owner_nonce == nonce):
            try:
                msg = await asyncio.wait_for(ws.receive(), .5)
            except asyncio.TimeoutError:
                if time.monotonic() - last > 10:
                    break
                continue
            if msg.type != WSMsgType.BINARY:
                break
            now = time.monotonic()
            budget = min(10., budget + (now - refill) * 50)
            refill = now
            if len(msg.data) != FRAME_BYTES or budget < 1:
                break
            budget -= 1
            last = now
            output.write(msg.data)
    except RuntimeError as exc:
        if not ws.prepared:
            raise web.HTTPServiceUnavailable(text=str(exc)) from exc
    finally:
        if output:
            output.close()
        if getattr(agent, 'microphone_socket', None) is ws:
            agent.microphone_socket = None
        if ws.prepared:
            await ws.close()
    return ws


async def relay_microphone(request, controller, session, valid):
    """Called only after gateway session/origin/current-client authorization."""
    if controller.client is None or not controller.nonce:
        raise web.HTTPServiceUnavailable(text='Console microphone is unavailable')
    ws = web.WebSocketResponse(heartbeat=5, max_msg_size=2048)
    url = f"http://127.0.0.1:{controller.config.get('agent_port', 6082)}/microphone"
    try:
        async with controller.client.ws_connect(url, params={'nonce': controller.nonce},
                                                heartbeat=5, max_msg_size=2048) as upstream:
            await ws.prepare(request)

            async def forward(source, dest, browser=False):
                while not source.closed and valid():
                    try:
                        message = await asyncio.wait_for(source.receive(), .5)
                    except asyncio.TimeoutError:
                        continue
                    if not valid():
                        return
                    if message.type == WSMsgType.BINARY and browser:
                        if len(message.data) != FRAME_BYTES:
                            return
                        await asyncio.wait_for(dest.send_bytes(message.data), 1)
                    elif message.type == WSMsgType.TEXT and not browser:
                        await asyncio.wait_for(dest.send_str(message.data), 1)
                    else:
                        return

            tasks = [asyncio.create_task(forward(ws, upstream, True)),
                     asyncio.create_task(forward(upstream, ws))]
            try:
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    except (OSError, asyncio.TimeoutError, ClientError):
        if not ws.prepared:
            raise web.HTTPServiceUnavailable(text='Console microphone unavailable; worker update may be needed')
    finally:
        if ws.prepared:
            with contextlib.suppress(ConnectionError):
                await ws.close()
    return ws
