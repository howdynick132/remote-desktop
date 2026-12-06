import asyncio
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock
from types import SimpleNamespace
from aiohttp.test_utils import TestClient, TestServer
from mac_remote.gateway import create_app
from mac_remote.virtual_display import display_size, VirtualDisplay
from mac_remote.background import BridgeRuntime


class SizeTests(unittest.TestCase):
    def test_chromebook_and_fullscreen(self):
        self.assertEqual(display_size('1366','768'), (1366,768))
        self.assertEqual(display_size(1366,704), (1366,704))

    def test_quality_cap_keeps_aspect(self):
        self.assertEqual(display_size(3840,2160), (1920,1080))
        self.assertEqual(display_size(390,669), (390,668))

    def test_reject_invalid_before_spawn(self):
        for pair in [('x',768),(0,768),(1366,-1),(100000,768),(320,8192)]:
            with self.assertRaises(ValueError): display_size(*pair)


class LeaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_release_restores_after_grace(self):
        manager=VirtualDisplay(Path('/unused'),grace=.01)
        manager._stop=AsyncMock()
        await manager.release()
        await asyncio.sleep(.04)
        manager._stop.assert_awaited_once()

    async def test_shutdown_restores_immediately(self):
        manager=VirtualDisplay(Path('/unused'),grace=999)
        manager._stop=AsyncMock()
        await manager.release()
        await manager.close()
        manager._stop.assert_awaited_once()

    async def test_reconnect_cancels_pending_restore(self):
        manager=VirtualDisplay(Path('/unused'),grace=.01)
        manager._stop=AsyncMock()
        # Healthy reusable lease without starting a real display in unit tests.
        class Process: returncode=None
        manager.process=Process()
        manager.pump=asyncio.create_task(asyncio.sleep(999))
        manager.size=(1366,768);manager.details={'ready':True,'width':1366,'height':768}
        await manager.release()
        result=await manager.acquire(1366,768)
        await asyncio.sleep(.04)
        self.assertEqual(result['width'],1366)
        manager._stop.assert_not_awaited()
        manager.pump.cancel();await asyncio.gather(manager.pump,return_exceptions=True)

    async def test_cutoff_runs_display_cleanup(self):
        with TemporaryDirectory() as directory:
            current=[datetime(2026,10,19,14,44)]
            runtime=BridgeRuntime(Path(directory),now=lambda:current[0])
            self.assertTrue(await runtime.open())
            manager=VirtualDisplay(Path(directory));manager._stop=AsyncMock()
            async def worker():
                try: await asyncio.Future()
                finally: await manager.close()
            current[0]=datetime(2026,10,19,14,45)
            await runtime.supervise(worker())
            manager._stop.assert_awaited_once()
            self.assertIn('2:45',runtime.state['reason'])
            await runtime.close()


class GatewayLeaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.display=SimpleNamespace(acquire=AsyncMock(return_value={'width':1366,'height':768,'displayID':9}),
            release=AsyncMock(),close=AsyncMock(),healthy=True)
        self.backend=SimpleNamespace(connect=AsyncMock(side_effect=OSError('simulated backend EOF')))
        root=Path(__file__).resolve().parents[1]
        self.client=TestClient(TestServer(create_app(root,'abcdefgh',backend=self.backend,display=self.display)))
        await self.client.start_server()
        self.origin=str(self.client.make_url('')).rstrip('/')
        await self.client.post('/login',data={'password':'abcdefgh'},headers={'Origin':self.origin},allow_redirects=False)

    async def asyncTearDown(self):
        await self.client.close()
        self.display.close.assert_awaited_once()

    async def test_bad_origin_cannot_change_displays(self):
        response=await self.client.get('/stream?width=1366&height=768',headers={'Origin':'https://invalid.example'})
        self.assertEqual(response.status,403)
        self.display.acquire.assert_not_awaited()

    async def test_invalid_size_cannot_change_displays(self):
        response=await self.client.get('/stream?width=100000&height=768',headers={'Origin':self.origin})
        self.assertEqual(response.status,400)
        self.display.acquire.assert_not_awaited()

    async def test_native_failure_releases_display(self):
        response=await self.client.get('/stream?width=1366&height=768',headers={'Origin':self.origin})
        self.assertEqual(response.status,503)
        self.display.acquire.assert_awaited_once_with(1366,768)
        self.display.release.assert_awaited_once()
