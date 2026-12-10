import asyncio
import base64
import contextlib
import hashlib
import hmac
import html
from ipaddress import ip_address
import json
import logging
from logging.handlers import RotatingFileHandler
import mimetypes
import secrets
import stat
import time
from collections import deque
from aiohttp import web, WSMsgType
from . import native
from .virtual_display import VirtualDisplay, display_size


class BrowserFiles:
    """Keep one validated revision of all browser files available to the gateway."""

    def __init__(self, root):
        self.root = (root / 'web').resolve()
        self.reload()

    def reload(self):
        names = [self.root / 'login.html', self.root / 'desktop.html']
        for directory in ('assets', 'public'):
            tree = self.root / directory
            if tree.is_symlink():
                raise ValueError('Browser asset directories must be regular directories')
            names.extend(path for path in tree.rglob('*') if not path.is_dir() or path.is_symlink())
        files = {}
        remaining = 16 * 1024 * 1024
        for path in names:
            if not path.is_relative_to(self.root) or not stat.S_ISREG(path.lstat().st_mode):
                raise ValueError('Browser files must be regular files')
            with path.open('rb') as stream:
                data = stream.read(remaining + 1)
            remaining -= len(data)
            if remaining < 0:
                raise ValueError('Browser files exceed the size limit')
            files[path.relative_to(self.root).as_posix()] = data
        login = files['login.html'].decode('utf-8')
        if not login or not files['desktop.html']:
            raise ValueError('Browser pages are incomplete')
        self.files, self.login = files, login

    def response(self, name):
        if name not in self.files:
            raise web.HTTPNotFound()
        content_type = mimetypes.guess_type(name)[0] or 'application/octet-stream'
        return web.Response(body=self.files[name], content_type=content_type)

def safe_origin(request):
    origin, host = request.headers.get('Origin'), request.host
    return origin == 'https://' + host or (host.split(':')[0] in {'localhost', '127.0.0.1'} and origin == 'http://' + host)

def cookie_name(request):
    return 'mac-remote-local' if request.host.split(':')[0] in {'localhost', '127.0.0.1'} else '__Host-mac-remote'

class Gate:
    MAX_FAILURES = 3
    WINDOW_SECONDS = 30
    def __init__(self, password):
        self.password = password
        self.key = secrets.token_bytes(32)
        self.sessions = {}
        self.failures = {}
        self.active = None
    def issue(self):
        identifier = secrets.token_urlsafe(32)
        self.sessions = {identifier: [time.monotonic(), time.monotonic()]}
        signature = hmac.new(self.key, identifier.encode(), hashlib.sha256).hexdigest()
        return identifier + '.' + signature
    def session(self, token):
        if not token or '.' not in token:
            return None
        identifier, signature = token.rsplit('.', 1)
        if not hmac.compare_digest(signature, hmac.new(self.key, identifier.encode(), hashlib.sha256).hexdigest()):
            return None
        saved = self.sessions.get(identifier)
        now = time.monotonic()
        if not saved or now - saved[0] > 7200 or now - saved[1] > 1800:
            self.sessions.pop(identifier, None)
            return None
        return identifier
    def attempts(self, source):
        now = time.monotonic()
        # Bound attacker-controlled map size without clearing active rate limits.
        for key, attempts in list(self.failures.items()):
            while attempts and now - attempts[0] >= self.WINDOW_SECONDS:
                attempts.popleft()
            if not attempts:
                self.failures.pop(key, None)
        if source not in self.failures and len(self.failures) >= 10000:
            return deque([now] * self.MAX_FAILURES)
        return self.failures.setdefault(source, deque())

def create_app(root, password, *, backend=native, display=None, tunnel='cloudflare', browser_files=None,
               gateway_id=None):
    browser_files = BrowserFiles(root) if browser_files is None else browser_files
    display = display if display is not None else (VirtualDisplay(root) if backend is native else None)
    gate = Gate(password)
    diagnostic_logger = logging.getLogger('mac_remote.connections.' + hashlib.sha256(str(root).encode()).hexdigest()[:12])
    diagnostic_logger.propagate = False
    diagnostic_logger.setLevel(logging.INFO)
    if not diagnostic_logger.handlers:
        log_directory = root / 'logs'
        log_directory.mkdir(exist_ok=True)
        log_path = log_directory / 'connection-diagnostics.log'
        handler = RotatingFileHandler(log_path, maxBytes=1_000_000, backupCount=2, encoding='utf-8')
        handler.setFormatter(logging.Formatter('%(asctime)s %(message)s'))
        diagnostic_logger.addHandler(handler)
        log_path.chmod(0o600)
    def record(event, identifier, request, **fields):
        diagnostic_logger.info('%s', json.dumps({'event': event,
            'session': hashlib.sha256(identifier.encode()).hexdigest()[:12],
            'browser': request.headers.get('User-Agent', '')[:220], **fields}, ensure_ascii=True))
    diagnostic_times = {}
    @web.middleware
    async def security(request, handler):
        response = await handler(request)
        response.headers.update({'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'same-origin',
            'Cache-Control': 'no-store', 'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; worker-src 'self'; img-src 'self' data:; frame-ancestors 'none'"})
        return response
    app = web.Application(middlewares=[security], client_max_size=16384)
    def session(request):
        result = gate.session(request.cookies.get(cookie_name(request)))
        if not result:
            raise web.HTTPFound('/login')
        return result
    def login_page(error='', status=200):
        text = browser_files.login.replace('{{ERROR}}', html.escape(error))
        return web.Response(text=text, content_type='text/html', status=status)
    def login_source(request):
        header = None
        if tunnel == 'serveo' and request.host.endswith(('.serveousercontent.com', '.serveo.net')):
            # Serveo replaces X-Real-IP with the visitor's address.
            header = request.headers.get('X-Real-IP')
        elif tunnel == 'cloudflare':
            header = request.headers.get('CF-Connecting-IP')
        elif tunnel == 'direct' and request.remote == '127.0.0.1':
            # TunnelRunner's loopback proxy supplies the actual peer address
            # as the last X-Forwarded-For entry.
            forwarded = request.headers.getall('X-Forwarded-For', [])
            if forwarded:
                header = forwarded[-1].rsplit(',', 1)[-1].strip()
        if header:
            with contextlib.suppress(ValueError):
                return str(ip_address(header))
        return request.remote or 'unknown'
    async def login(request):
        if request.method != 'POST':
            response = login_page()
            if gateway_id:
                response.headers['X-Remote-Desktop-Gateway'] = gateway_id
            return response
        if not safe_origin(request):
            raise web.HTTPForbidden(text='Origin mismatch')
        form = await request.post()
        source = login_source(request)
        attempts = gate.attempts(source)
        if len(attempts) >= gate.MAX_FAILURES:
            return login_page('Too many failed attempts. Try again in 30 seconds.', 429)
        if not hmac.compare_digest(str(form.get('password', '')).encode(), gate.password.encode()):
            attempts.append(time.monotonic())
            remaining = gate.MAX_FAILURES - len(attempts)
            return login_page(f'Incorrect password. {remaining} attempts remaining.' if remaining else
                'Too many failed attempts. Try again in 30 seconds.', 401 if remaining else 429)
        gate.failures.pop(source, None)
        response = web.Response(status=302, headers={'Location': '/desktop'})
        response.set_cookie(cookie_name(request), gate.issue(), secure=cookie_name(request).startswith('__Host-'),
            httponly=True, samesite='Strict', path='/', max_age=7200)
        return response
    async def desktop(request):
        session(request)
        return browser_files.response('desktop.html')
    async def asset(request):
        if request.match_info['directory'] == 'assets':
            session(request)
        return browser_files.response(request.match_info['directory'] + '/' + request.match_info['name'])
    host_recovery = asyncio.Lock()

    async def host_status(request):
        session(request)
        async with host_recovery:
            try:
                status = (await backend.status(root, require_cursor_protocol=True)
                          if backend is native else await backend.status(root))
                return web.json_response(status)
            except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError):
                if hasattr(backend, 'ensure_host'):
                    try:
                        return web.json_response(await backend.ensure_host(root))
                    except (OSError, RuntimeError, asyncio.TimeoutError, asyncio.IncompleteReadError):
                        pass
        return web.json_response({'ready': False, 'message': 'Mac host is unavailable. Reconnect or rerun launch.py.'}, status=503)
    async def diagnostics(request):
        identifier = session(request)
        if not safe_origin(request):
            raise web.HTTPForbidden(text='Origin mismatch')
        now = time.monotonic()
        # One current session owns this bounded diagnostic window.
        for old in tuple(diagnostic_times):
            if old != identifier:
                diagnostic_times.pop(old, None)
        times = diagnostic_times.setdefault(identifier, deque())
        while times and now - times[0] >= 60:
            times.popleft()
        if len(times) >= 120:
            raise web.HTTPTooManyRequests()
        times.append(now)
        try:
            value = await request.json()
        except (ValueError, UnicodeDecodeError):
            raise web.HTTPBadRequest(text='Invalid diagnostic JSON')
        events = {'connect-start', 'status-ready', 'status-not-ready', 'ws-open', 'ws-error',
            'ws-close', 'config', 'decoder-supported', 'decoder-error', 'first-frame', 'progress', 'stalled', 'client-error'}
        if not isinstance(value, dict) or value.get('event') not in events:
            raise web.HTTPBadRequest(text='Invalid diagnostic event')
        # Never persist arbitrary request fields, screen data, input, cookies or credentials.
        allowed = {'attempt', 'secure', 'webcodecs', 'codec', 'width', 'height', 'frames',
            'packets', 'videoPackets', 'queue', 'decoderState', 'code', 'errorName', 'message', 'elapsedMs', 'supported'}
        details = {key: item[:300] if isinstance(item, str) else item
            for key, item in value.items() if key in allowed and isinstance(item, (str, int, float, bool))}
        record('client.' + value['event'], identifier, request, **details)
        return web.Response(status=204)
    sockets = set()
    async def stream(request):
        identifier = session(request)
        if not safe_origin(request):
            raise web.HTTPForbidden(text='Origin mismatch')
        try:
            width, height = display_size(request.query.get('width', '1366'), request.query.get('height', '768'))
        except ValueError as exc:
            raise web.HTTPBadRequest(text=str(exc))
        legacy_cursor = 'cursor' not in request.query
        cursor = request.query.get('cursor', 'hidden')
        if cursor not in {'hidden', 'visible'}:
            raise web.HTTPBadRequest(text='Invalid cursor mode')
        cursor_hidden = cursor == 'hidden'
        if gate.active is not None:
            record('stream.rejected_busy', identifier, request)
            raise web.HTTPConflict(text='Another browser is connected')
        gate.active = identifier
        ws, writer, tasks = web.WebSocketResponse(heartbeat=10, max_msg_size=16384), None, []
        counts = {'packets': 0, 'videoPackets': 0, 'bytes': 0}
        started = time.monotonic()
        record('stream.request', identifier, request)
        try:
            if display and backend is native and not (await backend.status(root, require_cursor_protocol=True)).get('ready'):
                raise web.HTTPServiceUnavailable(text='The Mac must be logged in and unlocked before changing its display')
            if display:
                # Apply the real desktop before the existing native app selects
                # CGMainDisplayID. No TCC app rebuild or pixel stretching.
                details = await display.acquire(width, height)
                record('stream.display', identifier, request, width=details['width'], height=details['height'], displayID=details['displayID'])
            reader, writer = await backend.connect(root, 'stream', cursor_hidden=cursor_hidden)
            await ws.prepare(request)
            record('stream.open', identifier, request)
            sockets.add(ws)
            async def video():
                cursor_confirmed = False
                while True:
                    payload = await asyncio.wait_for(backend.packet(reader), 10)
                    if not cursor_confirmed:
                        if not payload or payload[0] != 1:
                            raise ValueError('Native capture sent media before confirming its cursor mode')
                        status = json.loads(payload[1:])
                        if not isinstance(status, dict):
                            raise ValueError('Invalid native cursor handshake')
                        if status.get('type') == 'cursor':
                            if (status.get('initial') is not True or status.get('id') != 0
                                    or status.get('ok') is not True or status.get('hidden') is not cursor_hidden):
                                raise ValueError('Native capture did not confirm the requested cursor mode')
                            cursor_confirmed = True
                        elif status.get('type') not in {'status', 'error', 'heartbeat'}:
                            raise ValueError('Native capture started before confirming its cursor mode')
                    await asyncio.wait_for(ws.send_bytes(payload), 3)
                    counts['packets'] += 1
                    counts['bytes'] += len(payload)
                    if payload and payload[0] == 2:
                        counts['videoPackets'] += 1
                        if counts['videoPackets'] == 1:
                            record('stream.first_video', identifier, request)
            async def inputs():
                async for message in ws:
                    if message.type != WSMsgType.TEXT:
                        continue
                    if not gate.session(request.cookies.get(cookie_name(request))):
                        break
                    value = json.loads(message.data)
                    if not isinstance(value, dict):
                        break
                    if value.get('type') not in {'key', 'pointer', 'scroll', 'space', 'release', 'ping', 'cursor'}:
                        continue
                    if value.get('type') == 'cursor':
                        if not legacy_cursor or type(value.get('hidden')) is not bool or type(value.get('id')) is not int:
                            continue
                        value = {'type': 'cursor', 'hidden': value['hidden'], 'id': max(0, min(value['id'], 2**31-1))}
                    if value.get('type') != 'ping':
                        gate.sessions[identifier][1] = time.monotonic()
                    writer.write(json.dumps(value).encode() + b'\n')
                    await writer.drain()
            async def expiry():
                while gate.session(request.cookies.get(cookie_name(request))):
                    await asyncio.sleep(5)
            async def display_health():
                while not display or display.healthy:
                    await asyncio.sleep(.5)
                raise OSError('Temporary display helper exited')
            tasks = [asyncio.create_task(coro()) for coro in (video, inputs, expiry, display_health)]
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except (OSError, ValueError, asyncio.TimeoutError, asyncio.IncompleteReadError) as exc:
            record('stream.error', identifier, request, errorName=type(exc).__name__)
            if not ws.prepared:
                raise web.HTTPServiceUnavailable(text='Native Mac host is unavailable')
        finally:
            record('stream.closed', identifier, request, **counts,
                   elapsedMs=round((time.monotonic() - started) * 1000), code=ws.close_code)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if writer:
                writer.close()
                with contextlib.suppress(OSError):
                    await writer.wait_closed()
            if ws.prepared:
                await ws.close()
            if display:
                await display.release()
            sockets.discard(ws)
            gate.active = None
        return ws
    async def shutdown(app):
        await asyncio.gather(*(ws.close(code=1001) for ws in tuple(sockets)))
    app.on_shutdown.append(shutdown)
    async def cleanup(app):
        if display:
            await display.close()
    app.on_cleanup.append(cleanup)
    app.router.add_get('/', login)
    app.router.add_route('*', '/login', login)
    app.router.add_get('/desktop', desktop)
    app.router.add_get('/{directory:assets|public}/{name:.*}', asset)
    app.router.add_get('/api/status', host_status)
    app.router.add_post('/api/diagnostics', diagnostics)
    app.router.add_get('/stream', stream)
    return app
