"""Isolated WGC browser fixture using the real native engine and media gateway."""
import asyncio
import contextlib
import os
from pathlib import Path
import sys

from aiohttp import web

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT))
from pre_vnc.config import Settings
from pre_vnc.console_agent import create_agent
from pre_vnc.display import DisplayLease
from pre_vnc.engines import Engines
from pre_vnc.gateway import create_app
from pre_vnc.streaming import StreamingController


class ProbeController(StreamingController):
    """Exercise the native engine and media transport without changing displays."""

    def __init__(self):
        super().__init__(ROOT)
        self.enabled = True
        self.engine = Engines(ROOT)
        self.status = {"session": {"unlocked": True}}
        self.issue = None

    async def start(self):
        self.stream_info = await asyncio.wait_for(self.engine.start(), 45)
        self.nonce = "synthetic-hosted-display-lease"
        self.phase = "ready"
        self.reason = "Hosted WGC test"

    async def close(self):
        await self.engine.stop()


async def open_listener(stack, app):
    runner = web.AppRunner(app, access_log=None)
    stack.push_async_callback(runner.cleanup)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    return runner.addresses[0][1]


async def main():
    # Only the test orchestrator knows the generated login password.
    settings = Settings(ROOT, os.environ["PREVNC_PROBE_PASSWORD"], "unused", port=0)
    async with contextlib.AsyncExitStack() as stack:
        if os.environ.get("PREVNC_PROBE_INTEGRATION") == "1":
            snapshot = await asyncio.to_thread(DisplayLease(ROOT).snapshot)
            display = next(device for device in snapshot["displays"] if device.get("primary"))
            agent_port = await open_listener(stack, create_agent(ROOT))
            controller = StreamingController(ROOT)
            controller.config.update(agent_port=agent_port, host_width=display["width"],
                                     host_height=display["height"], game_width=0, game_height=0)
        else:
            controller = ProbeController()
        port = await open_listener(stack, create_app(settings, controller))
        print(f"http://127.0.0.1:{port}", flush=True)
        await asyncio.to_thread(sys.stdin.buffer.readline)


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main())
