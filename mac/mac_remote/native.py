import asyncio
import contextlib
import json
import os
import secrets
import signal
import subprocess
import time
from pathlib import Path

PORT = 6191
MAX_PACKET = 32 * 1024 * 1024
CURSOR_PROTOCOL = 1

def host_token(root: Path):
    directory = root / 'config'
    directory.mkdir(mode=0o700, exist_ok=True)
    os.chmod(directory, 0o700)
    path = directory / 'host-token'
    if not path.exists():
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'w') as stream:
            stream.write(secrets.token_hex(32))
    os.chmod(path, 0o600)
    return path.read_text().strip()

async def packet(reader):
    length = int.from_bytes(await reader.readexactly(4), 'big')
    if not 1 <= length <= MAX_PACKET:
        raise ValueError('Invalid native packet length')
    return await reader.readexactly(length)

async def connect(root, operation='status', *, cursor_hidden=True):
    token = ((root / 'config/host-token').read_text().strip()
             if operation == 'status' else host_token(root))
    reader, writer = await asyncio.wait_for(asyncio.open_connection('127.0.0.1', PORT, limit=32768), 2)
    try:
        hello = {'token': token, 'operation': operation}
        if operation == 'stream':
            hello['cursorHidden'] = cursor_hidden
        writer.write(json.dumps(hello).encode() + b'\n')
        await writer.drain()
    except BaseException:
        writer.close()
        raise
    return reader, writer

async def status(root, *, require_cursor_protocol=False):
    reader, writer = await connect(root)
    try:
        data = await asyncio.wait_for(packet(reader), 3)
        status = json.loads(data[1:])
        protocol = status.pop('cursorProtocol', None)
        if require_cursor_protocol and protocol != CURSOR_PROTOCOL:
            raise OSError('The running Mac host needs the cursor protocol update.')
        return status
    finally:
        writer.close()
        with contextlib.suppress(OSError):
            await writer.wait_closed()

def stop_stale_host(app):
    binary = app / 'Contents/MacOS/MacRemoteHost'
    listen = ['/usr/sbin/lsof', '-nP', f'-iTCP:{PORT}', '-sTCP:LISTEN']
    result = subprocess.run([*listen, '-Fp'], timeout=3, capture_output=True, text=True)
    pids = [int(line[1:]) for line in result.stdout.splitlines()
            if line.startswith('p') and line[1:].isdigit()]
    for pid in pids:
        files = subprocess.run(['/usr/sbin/lsof', '-a', '-p', str(pid), '-d', 'txt', '-Fn'],
                               timeout=3, capture_output=True, text=True).stdout.splitlines()
        if 'n' + str(binary) not in files:
            raise RuntimeError(f'Another process is using local Mac host port {PORT}.')
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + 4
    for pid in pids:
        while subprocess.run([*listen, '-a', '-p', str(pid)], timeout=2,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            if time.monotonic() >= deadline:
                raise RuntimeError(f'The previous Mac host did not release port {PORT}.')
            time.sleep(.1)


async def ensure_host(root):
    host_token(root)
    try:
        return await status(root, require_cursor_protocol=True)
    except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError):
        pass
    app = root / 'dist' / 'Mac Remote Desktop Next.app'
    if not app.exists():
        raise RuntimeError('Build the native app first: ./script/build_and_run.sh --build-only')
    # LaunchServices gives TCC a stable app identity; this does not request permissions.
    await asyncio.to_thread(stop_stale_host, app)
    subprocess.run(['/usr/bin/open', '-gj', str(app)], check=True, timeout=5)
    for _ in range(50):
        await asyncio.sleep(.1)
        try:
            return await status(root, require_cursor_protocol=True)
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError):
            pass
    raise RuntimeError('Native host did not start. Check logs and the signed app bundle.')
