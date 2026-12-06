"""Temporary engine smoke test. Always restores displays and closes capture."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from pre_vnc.streaming import StreamingController  # noqa: E402


async def main():
    controller = StreamingController(ROOT)
    await controller.start()

    async def ping():
        while True:
            if controller.owner_session:
                controller.ping("engine-smoke-test")
            await asyncio.sleep(1)

    timer = asyncio.create_task(ping())
    try:
        ready = await controller.prepare("engine-smoke-test")
        print(json.dumps(ready), flush=True)
    finally:
        timer.cancel()
        await controller.close()
        print("Display restoration and engine shutdown requested.", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
