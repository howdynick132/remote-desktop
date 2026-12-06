"""Real Windows terminal-job death + Cloudflare lifecycle verification.

Uses disposable roots/ports/passwords. Never starts VNC, media, or touches the
production worker/state. Cutoff timing is accelerated only in the test fixture.
"""
from __future__ import annotations

import json
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import urllib.error

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from pre_vnc.background import control, read_state  # noqa: E402
from pre_vnc.display import atomic_json  # noqa: E402
from pre_vnc.processes import OwnedJob  # noqa: E402
from launch import stop_background  # noqa: E402


def launch(directory, *extra, job=None):
    process = subprocess.Popen(
        [sys.executable, str(ROOT / "tests/background_fixture.py"), str(directory), *extra],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=ROOT,
    )
    if job:
        job.add(process)
    lines = queue.Queue()

    def read():
        for line in process.stdout:
            lines.put(line)
        lines.put(None)

    threading.Thread(target=read, daemon=True).start()
    deadline = time.monotonic() + 150
    output = []
    while time.monotonic() < deadline:
        line = lines.get(timeout=max(1, deadline-time.monotonic()))
        if line is None:
            raise RuntimeError("Fixture exited before ready: " + "".join(output))
        output.append(line)
        if line.startswith("STARTED:"):
            return process, json.loads(line.removeprefix("STARTED:"))
    raise RuntimeError("No background ready state")


def wait_stopped(directory, timeout=35):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = read_state(directory)
        if state.get("phase") in {"stopped", "failed"}:
            assert state["phase"] == "stopped", state
            if not control(directory):
                return state
        time.sleep(0.2)
    raise RuntimeError("Background cleanup timed out")


def main():
    # Keep evidence/log roots in ignored local diagnostics, not production state.
    base = Path(tempfile.mkdtemp(prefix="background-test-", dir=ROOT / "logs"))
    terminal = None
    try:
        terminal = OwnedJob(allow_breakaway=True)
        parent, status = launch(base, "--hold", job=terminal)
        original = status["instance"], status["url"], status["pid"]
        terminal.close()  # Emulates closing the entire terminal/SSH job.
        terminal = None
        parent.wait(timeout=10)
        time.sleep(2)
        assert control(base)["phase"] == "running"
        assert tuple(control(base)[key] for key in ("instance", "url", "pid")) == original
        print("PASS: detached worker survived terminal Job Object destruction", flush=True)
        deadline = time.monotonic() + 45
        while True:
            try:
                with urllib.request.urlopen(status["url"] + "/login", timeout=8) as response:
                    assert "Pre-VNC Bridge" in response.read().decode()
                break
            except (OSError, urllib.error.URLError):
                if time.monotonic() >= deadline:
                    raise
                time.sleep(1)  # Quick-Tunnel hostname/edge registration propagation.
        print("PASS: real Quick Tunnel still serves the password page after terminal death", flush=True)
        for _ in range(2):
            duplicate, current = launch(base)
            duplicate.wait(timeout=5)
            assert (current["instance"], current["url"], current["pid"]) == original
        print("PASS: repeated launches report the same live URL/PID without replacing it", flush=True)
        stop_background(base)
        wait_stopped(base)
        print("PASS: authenticated stop closed the tunnel/gateway/control listener", flush=True)

        # The old PID/URL is never trusted as evidence of a live instance.
        stale = read_state(base)
        stale["phase"] = "running"
        atomic_json(base / "logs/runtime/bridge-state.json", stale)
        assert not control(base)
        restarted, current = launch(base, "--cutoff-after", "35")
        restarted.wait(timeout=5)
        assert current["instance"] != original[0]
        stopped = wait_stopped(base, timeout=45)
        assert "2:45 PM" in stopped["reason"]
        print("PASS: stale metadata recovered; accelerated daily cutoff closed the new bridge", flush=True)

        early = base / "startup-cutoff"
        early.mkdir()
        child = subprocess.Popen([
            sys.executable, str(ROOT / "tests/background_fixture.py"), str(early),
            "--serve", "--cutoff-after", "0.1",
        ], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        child.wait(timeout=20)
        assert child.returncode == 0
        assert "2:45 PM" in wait_stopped(early)["reason"]
        print("PASS: cutoff during URL acquisition also closes the owned tunnel", flush=True)
    finally:
        if terminal:
            terminal.close()
        control(base, "stop")
        control(base / "startup-cutoff", "stop")
    print("Lifecycle evidence root: " + str(base), flush=True)


if __name__ == "__main__":
    main()
