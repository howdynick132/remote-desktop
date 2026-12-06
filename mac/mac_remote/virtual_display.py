"""One leased, real macOS display; no CSS scaling or persistent login item.

The CLI helper owns the display. Pipe EOF, signals, or a 15s heartbeat timeout
restore it even if this Python worker dies. WindowServer also owns app-only
configuration rollback if the helper is killed. A journal recovers on next use.
"""
import asyncio
import contextlib
import json
import math


def display_size(width, height):
    try:
        width, height = int(width), int(height)
    except (TypeError, ValueError):
        raise ValueError('Display width and height must be integers') from None
    if not 320 <= width <= 8192 or not 240 <= height <= 8192:
        raise ValueError('Invalid viewer dimensions')
    scale = min(1, 1920 / width, 1200 / height)
    # H.264 4:2:0 requires even dimensions. Error is at most one source pixel.
    size = math.floor(width * scale / 2) * 2, math.floor(height * scale / 2) * 2
    if size[0] < 320 or size[1] < 240:
        raise ValueError('Viewer aspect ratio is outside supported limits')
    return size


class VirtualDisplay:
    def __init__(self, root, *, grace=5):
        self.root, self.grace = root, grace
        self.process = self.pump = self.release_task = None
        self.size = None
        self.details = None
        self.lock = asyncio.Lock()

    @property
    def healthy(self):
        return self.process is not None and self.process.returncode is None and self.pump is not None and not self.pump.done()

    async def acquire(self, width, height):
        size = display_size(width, height)
        async with self.lock:
            if self.release_task:
                self.release_task.cancel()
                self.release_task = None
            if self.healthy and self.size == size:
                return self.details
            await self._stop()
            binary = self.root / 'dist/RemoteDisplay'
            if not binary.is_file():
                raise OSError('Build the display helper: bash script/build_display_helper.sh')
            runtime = self.root / 'logs/runtime'
            runtime.mkdir(parents=True, exist_ok=True)
            # After a worker crash, the prior helper can still be finishing its
            # EOF recovery/lock release. Retry a bounded number of times rather
            # than treating that brief cleanup window as a permanent failure.
            for attempt in range(3):
                self.process = await asyncio.create_subprocess_exec(str(binary), *map(str, size),
                    str(runtime / 'virtual-display.json'), stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
                try:
                    line = await asyncio.wait_for(self.process.stdout.readline(), 12)
                    details = json.loads(line)
                    if not details.get('ready') or (details.get('width'), details.get('height')) != size:
                        raise OSError('Mac could not create the requested temporary display')
                    self.size, self.details = size, details
                    self.pump = asyncio.create_task(self._heartbeat())
                    return details
                except (OSError, ValueError, asyncio.TimeoutError):
                    await self._stop()
                    if attempt == 2:
                        raise OSError('Temporary display setup failed after recovery retries') from None
                    await asyncio.sleep(.6)
                except BaseException:
                    await self._stop()
                    raise

    async def _heartbeat(self):
        try:
            while self.process and self.process.returncode is None:
                self.process.stdin.write(b'ping\n')
                await self.process.stdin.drain()
                await asyncio.sleep(2)
        except (OSError, ConnectionError):
            pass

    async def release(self):
        async with self.lock:
            if self.release_task:
                self.release_task.cancel()
            self.release_task = asyncio.create_task(self._release_later())

    async def _release_later(self):
        await asyncio.sleep(self.grace)
        async with self.lock:
            await self._stop()
            self.release_task = None

    async def _stop(self):
        if self.pump:
            self.pump.cancel()
            await asyncio.gather(self.pump, return_exceptions=True)
            self.pump = None
        process, self.process = self.process, None
        self.size = self.details = None
        if process is None:
            return
        if process.returncode is None:
            with contextlib.suppress(OSError, ConnectionError):
                process.stdin.write(b'stop\n')
                await process.stdin.drain()
            try:
                await asyncio.wait_for(process.wait(), 8)
            except asyncio.TimeoutError:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 4)
                except asyncio.TimeoutError:
                    process.kill()
                    await process.wait()
        if process.stdin:
            process.stdin.close()

    async def close(self):
        async with self.lock:
            if self.release_task:
                self.release_task.cancel()
                self.release_task = None
            await self._stop()
