"""Remote Pi browser -> Quick Tunnel -> real post-login hardware video.

Uses disposable fixture credentials. Does not start VNC or test login handoff.
All owned processes are stopped and original monitor read-back is required.
"""

from __future__ import annotations
import json
import os
import shutil
import subprocess
import sys
import time
import queue
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from launch import URL_RE  # noqa: E402
from pre_vnc.display import DisplayLease  # noqa: E402
from scripts.test_display_live import signature  # noqa: E402


def main():
    lease = DisplayLease(ROOT)
    baseline = lease.snapshot()
    pattern = subprocess.Popen(
        [str(ROOT / "vendor" / "display-helper" / "TestPattern.exe")],
        stdout=subprocess.PIPE,
        text=True,
    )
    keys = queue.Queue()

    def record_keys():
        for line in pattern.stdout:
            if "KEY F8" in line:
                keys.put(line)

    threading.Thread(target=record_keys, daemon=True).start()
    fixture = subprocess.Popen(
        [sys.executable, str(ROOT / "tests" / "gaming_fixture.py")],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    tunnel = None
    try:
        base = fixture.stdout.readline().strip()
        if not base.startswith("http://127.0.0.1:"):
            raise RuntimeError("Fixture failed: " + fixture.stderr.read()[:500])
        executable = (
            shutil.which("cloudflared") or r"C:\Program Files (x86)\cloudflared\cloudflared.exe"
        )
        tunnel = subprocess.Popen(
            [executable, "tunnel", "--url", base, "--no-autoupdate", "--protocol", "http2"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        url = None
        for line in tunnel.stderr:
            match = URL_RE.search(line)
            if match:
                url = match[0]
                break
        if not url:
            raise RuntimeError("No Quick Tunnel URL")
        print("Testing remote video from Pi through " + url, flush=True)
        transport = os.environ.get("PREVNC_TEST_TRANSPORT", "websocket")
        output = Path(os.environ["PREVNC_TEST_OUTPUT"]) / f"gaming-pi-tunnel-{transport}.png"
        subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts" / "capture_browser_from_pi.py"),
                url,
                "--gaming",
                "--transport",
                transport,
                "--fixture",
                "--click-x",
                "700",
                "--click-y",
                "600",
                "--key",
                "F8",
                "--timeout",
                "180",
                "--linger",
                "60",
                "--output",
                str(output),
            ],
            check=True,
            timeout=195,
        )
        keys.get(timeout=3)
        print("Remote Pi mouse/keyboard reached the Windows test window.", flush=True)
    finally:
        if tunnel:
            tunnel.terminate()
            tunnel.wait(timeout=10)
        fixture.terminate()
        fixture.wait(timeout=10)
        pattern.terminate()
        pattern.wait(timeout=10)
        restored = False
        for _ in range(60):
            if signature(lease.snapshot()) == signature(baseline):
                restored = True
                break
            time.sleep(0.5)
        if not restored:
            raise RuntimeError("Remote tunnel test did not restore original displays automatically")
        print("Quick Tunnel closed; original display modes/refresh restored.", flush=True)
        print(json.dumps({"restored": True, "baseline": baseline["displays"]}), flush=True)


if __name__ == "__main__":
    main()
