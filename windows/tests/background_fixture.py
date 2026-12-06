"""Separate lifecycle fixture: real Quick Tunnel, no VNC or display changes."""
import argparse
import asyncio
from datetime import datetime, timedelta
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from launch import run  # noqa: E402
from pre_vnc.background import BridgeRuntime, control, read_state, spawn_detached, wait_ready  # noqa: E402
from pre_vnc.config import Settings  # noqa: E402
from pre_vnc.streaming import StreamingController  # noqa: E402


async def serve(directory, cutoff_after):
    runtime = BridgeRuntime(directory)
    if cutoff_after:
        runtime.cutoff = datetime.now() + timedelta(seconds=cutoff_after)
        runtime.state["stop_at"] = runtime.cutoff.isoformat()
    if not await runtime.open():
        return
    error = None
    try:
        controller = StreamingController(ROOT)
        controller.enabled = False  # NEVER claim the real console agent.
        settings = Settings(ROOT, "fixture8", "12345678", port=0)
        await runtime.supervise(run(settings, runtime, controller))
    except Exception as exc:
        error = str(exc)
        raise
    finally:
        runtime.finish(error)
        await runtime.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--hold", action="store_true")
    parser.add_argument("--cutoff-after", type=float, default=0)
    args = parser.parse_args()
    if args.serve:
        asyncio.run(serve(args.directory, args.cutoff_after))
        return
    status = control(args.directory)
    if not status or status["phase"] != "running":
        previous = read_state(args.directory).get("instance")
        command = [sys.executable, __file__, str(args.directory), "--serve",
                   "--cutoff-after", str(args.cutoff_after)]
        child = spawn_detached(command, ROOT)
        status = wait_ready(args.directory, child, previous)
    print("STARTED:" + json.dumps(status), flush=True)
    if args.hold:
        import time
        while True:
            time.sleep(1)


if __name__ == "__main__":
    main()
