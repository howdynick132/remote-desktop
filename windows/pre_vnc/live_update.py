"""Stable HTTP/WS origin with replaceable, preflighted gateway builds.

The launcher owns the public tunnel across gateway updates.
Failed candidate startup leaves the old gateway and its live sockets untouched.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile

from aiohttp import ClientSession, ClientTimeout, ClientError, WSMsgType, web
from multidict import CIMultiDict

HOP = {'connection', 'upgrade', 'keep-alive', 'proxy-authenticate', 'proxy-authorization',
       'te', 'trailer', 'transfer-encoding', 'content-length'}
MAX_IPC = 1024 * 1024
LOG = logging.getLogger(__name__)


def _discard_snapshot(root: Path, path: Path) -> None:
    parent = root.resolve() / 'logs' / 'runtime' / 'update-builds'
    if not path.name.startswith('build-') or path.resolve() != parent / path.name:
        LOG.warning('Refusing to remove a gateway snapshot outside the build directory')
        return
    try:
        shutil.rmtree(path)
    except FileNotFoundError:
        pass
    except OSError:
        LOG.warning('Could not remove retired gateway snapshot', exc_info=True)


def snapshot_source(root: Path) -> Path:
    parent = root / 'logs/runtime/update-builds'
    parent.mkdir(parents=True, exist_ok=True)
    target = Path(tempfile.mkdtemp(prefix='build-', dir=parent))
    try:
        for directory in ('pre_vnc', 'web'):
            directory_root = root / directory
            if directory_root.is_symlink() or (hasattr(directory_root, 'is_junction') and directory_root.is_junction()):
                raise RuntimeError('Linked application source directory')
            resolved_root = directory_root.resolve()
            for source in directory_root.rglob('*'):
                if source.is_symlink() or (hasattr(source, 'is_junction') and source.is_junction()):
                    raise RuntimeError('Linked application sources are not supported for live updates')
                if not source.is_file() or '__pycache__' in source.parts:
                    continue
                if source.suffix not in {'.py', '.js', '.css', '.html', '.svg'}:
                    continue
                if not source.resolve().is_relative_to(resolved_root):
                    raise RuntimeError('Application source escaped its directory')
                data = source.read_bytes()
                if source.suffix == '.py':
                    compile(data.decode('utf-8-sig'), str(source), 'exec')
                destination = target / source.relative_to(root)
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(data)
    except BaseException:
        _discard_snapshot(root, target)
        raise
    return target


async def _snapshot_child(root: Path):
    copying = asyncio.create_task(asyncio.to_thread(snapshot_source, root))
    try:
        build = await asyncio.shield(copying)
    except asyncio.CancelledError:
        (result,) = await asyncio.gather(copying, return_exceptions=True)
        if isinstance(result, Path):
            await asyncio.to_thread(_discard_snapshot, root, result)
        raise
    return GatewayChild(root, build)


class GatewayChild:
    def __init__(self, root, build):
        self.root, self.build = root, build
        self.process = None
        self.port = None
        self.lock = asyncio.Lock()

    async def start(self):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
        # The build's package must win over a caller's PYTHONPATH.
        env.pop('PYTHONPATH', None)
        with (self.root / 'logs/gateway-update.log').open('ab', buffering=0) as log:
            self.process = await asyncio.create_subprocess_exec(
                sys.executable, '-u', '-m', 'pre_vnc.live_gateway', '--root', str(self.root),
                '--owner', str(os.getpid()), cwd=self.build, env=env,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=log, limit=MAX_IPC + 1,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        try:
            ready = await self.receive()
            self.prewarm_protocol = ready.get('prewarm_protocol', 0)
            self.port = ready['port']
            if not isinstance(self.port, int) or not 1 <= self.port <= 65535:
                raise RuntimeError('Invalid gateway port')
            async with ClientSession(timeout=ClientTimeout(total=3)) as probe:
                async with probe.get(f'http://127.0.0.1:{self.port}/login', allow_redirects=False) as response:
                    if response.status != 200 or response.content_type != 'text/html':
                        raise RuntimeError('Candidate login page failed health check')
                    await response.read()
        except BaseException as exc:
            await self.stop()
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise RuntimeError('New gateway failed preflight; see logs/gateway-update.log') from None

    async def receive(self):
        line = await asyncio.wait_for(self.process.stdout.readline(), 30)
        if not line or len(line) > MAX_IPC:
            raise RuntimeError('Gateway IPC closed')
        result = json.loads(line)
        if 'error' in result:
            raise RuntimeError(result['error'])
        return result

    async def command(self, operation, **data):
        async with self.lock:
            self.process.stdin.write((json.dumps({'op': operation, **data}) + '\n').encode())
            await asyncio.wait_for(self.process.stdin.drain(), 3)
            return await self.receive()

    async def stop(self):
        if not self.process:
            return
        if self.process.returncode is None:
            with contextlib.suppress(BrokenPipeError, ConnectionError):
                self.process.stdin.write(b'{"op":"stop"}\n')
                await self.process.stdin.drain()
            self.process.stdin.close()
            try:
                await asyncio.wait_for(self.process.wait(), 40)
            except asyncio.TimeoutError:
                self.process.kill()
                await self.process.wait()

    async def retire(self):
        await self.stop()
        await asyncio.to_thread(_discard_snapshot, self.root, self.build)


class GatewayManager:
    def __init__(self, settings, runtime=None):
        self.settings, self.root, self.runtime = settings, settings.project_root, runtime
        self.active = None
        self.revision = secrets.token_hex(12)
        self.lock = asyncio.Lock()
        self.runner = None
        self.client = None
        self.port = None
        self.public_authority = None
        self.sockets = set()
        self.closed = False

    def publish(self, **fields):
        if self.runtime:
            self.runtime.publish(**fields)

    async def start(self):
        self.active = child = await _snapshot_child(self.root)
        try:
            await child.start()
            self.client = ClientSession(timeout=ClientTimeout(total=None, sock_connect=3), auto_decompress=False)
            self.runner = web.AppRunner(self.app(), access_log=None, shutdown_timeout=3)
            await self.runner.setup()
            await web.TCPSite(self.runner, self.settings.host, self.settings.port).start()
            self.port = self.runner.addresses[0][1]
            if getattr(child, 'prewarm_protocol', 0):
                await child.command('activate')
            self.publish(live_updates=True, revision=self.revision, gateway_pid=child.process.pid)
        except BaseException:
            await self.close()
            raise

    def app(self):
        app = web.Application(client_max_size=1024 * 1024)
        app.router.add_route('*', '/{path:.*}', self.proxy)
        return app

    async def proxy(self, request):
        child = self.active
        if not child or child.process.returncode is not None:
            if 'text/html' in request.headers.get('Accept', ''):
                return web.Response(status=503, content_type='text/html', headers={'Retry-After': '1', 'Cache-Control': 'no-store'},
                    text='<title>Remote Desktop updating</title><meta http-equiv="refresh" content="1"><p>Bridge updating. Reconnecting at this same address...</p>')
            raise web.HTTPServiceUnavailable(text='Bridge updating; retry shortly', headers={'Retry-After': '1'})
        revision = self.revision
        headers = CIMultiDict((key, value) for key, value in request.headers.items() if key.lower() not in HOP)
        # Some proxies omit the HTTPS port from Host. Give the child the exact
        # published authority for that hostname, never a forwarded client value.
        if self.public_authority and request.host == self.public_authority.split(":", 1)[0]:
            headers["Host"] = self.public_authority
        url = f'http://127.0.0.1:{child.port}{request.rel_url}'
        if request.headers.get('Upgrade', '').lower() == 'websocket':
            headers = {key: value for key, value in headers.items() if not key.lower().startswith('sec-websocket-')}
            try:
                async with self.client.ws_connect(url, headers=headers, max_msg_size=32 * 1024 * 1024, compress=0) as upstream:
                    # Media is already H264/Opus. This supervisor setting takes
                    # effect at the next normal launch, not a child-only push.
                    ws = web.WebSocketResponse(max_msg_size=32 * 1024 * 1024, compress=False)
                    await ws.prepare(request)
                    self.sockets.add(ws)

                    async def copy(source, target):
                        async for message in source:
                            if message.type == WSMsgType.TEXT:
                                await target.send_str(message.data)
                            elif message.type == WSMsgType.BINARY:
                                await target.send_bytes(message.data)
                            elif message.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.ERROR):
                                break

                    tasks = [asyncio.create_task(copy(ws, upstream)), asyncio.create_task(copy(upstream, ws))]
                    try:
                        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                    finally:
                        for task in tasks:
                            task.cancel()
                        await asyncio.gather(*tasks, return_exceptions=True)
                        self.sockets.discard(ws)
                        await ws.close(code=1012, message=b'Bridge gateway changed; reconnect')
                    return ws
            except (ClientError, OSError, asyncio.TimeoutError):
                raise web.HTTPServiceUnavailable(text='Gateway reconnecting') from None
        try:
            async with self.client.request(request.method, url, headers=headers,
                    data=await request.read(), allow_redirects=False) as upstream:
                result_headers = [(key, value) for key, value in upstream.headers.items()
                                  if key.lower() not in HOP and key.lower() != 'x-bridge-revision']
                result_headers.append(('X-Bridge-Revision', revision))
                response = web.StreamResponse(status=upstream.status, headers=result_headers)
                await response.prepare(request)
                async for chunk in upstream.content.iter_chunked(64 * 1024):
                    await response.write(chunk)
                await response.write_eof()
                return response
        except (ClientError, OSError, asyncio.TimeoutError):
            raise web.HTTPServiceUnavailable(text='Gateway reconnecting') from None

    async def update(self):
        async with self.lock:
            if self.closed:
                raise RuntimeError('Bridge is stopping')
            old = self.active
            candidate = None
            promoted = False
            self.publish(update_state='preflighting', update_error=None)
            try:
                candidate = await _snapshot_child(self.root)
                await candidate.start()
                state = (await old.command('sessions'))['state']
                await candidate.command('import', state=state)
                self.publish(update_state='reconnecting')
                # No service/tunnel restart. Login capture stays available.
                await old.stop()
                await candidate.command('refresh_worker')
                self.active = candidate
                self.revision = secrets.token_hex(12)
                self.publish(update_state='applied', revision=self.revision,
                             gateway_pid=candidate.process.pid)
                promoted = True
            except Exception as exc:
                # If failure occurs after the old child stopped, revive its
                # immutable known-good source, retaining the same origin/tunnel.
                if old.process.returncode is not None and not self.closed:
                    replacement = GatewayChild(self.root, old.build)
                    await replacement.start()
                    if 'state' in locals():
                        await replacement.command('import', state=state)
                    if getattr(replacement, 'prewarm_protocol', 0):
                        await replacement.command('activate')
                    self.active = replacement
                self.publish(update_state='failed', update_error=str(exc))
                raise
            finally:
                if promoted:
                    await asyncio.to_thread(_discard_snapshot, self.root, old.build)
                elif candidate:
                    await candidate.retire()

    async def close(self):
        self.closed = True
        for ws in list(self.sockets):
            await ws.close(code=1001)
        if self.active:
            await self.active.retire()
        if self.runner:
            await self.runner.cleanup()
        if self.client:
            await self.client.close()
