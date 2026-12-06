"""Live post-login browser fixture. Never touches VNC or creates a tunnel."""

import asyncio
import contextlib
import sys
import os
import logging
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from aiohttp import web  # noqa: E402
from pre_vnc.config import Settings, load_settings  # noqa: E402
from pre_vnc.gateway import create_app  # noqa: E402
from pre_vnc.streaming import StreamingController  # noqa: E402


async def main():
    settings = Settings(ROOT, "fixture8", load_settings(ROOT).vnc_password, port=0)
    controller = StreamingController(ROOT)
    if os.environ.get("PREVNC_TEST_OWNER_PID"):
        controller.owner_pid = int(os.environ["PREVNC_TEST_OWNER_PID"])
    runner = web.AppRunner(create_app(settings, controller), access_log=None)
    try:
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        print(f"http://127.0.0.1:{runner.addresses[0][1]}", flush=True)
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main())
