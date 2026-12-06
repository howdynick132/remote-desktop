"""Authorized live display tests: preserve Hz, restore on exit/crash/lease expiry.

The parent never changes displays. Each child arms a native guard first.
No PC reboot, logoff or VNC handoff is performed.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from pre_vnc.display import DisplayLease  # noqa: E402


def signature(snapshot):
    return sorted(
        (
            d["id"],
            d["width"],
            d["height"],
            d["x"],
            d["y"],
            round(d["refreshNumerator"] / d["refreshDenominator"], 3),
        )
        for d in snapshot["displays"]
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--child", choices=["normal", "crash", "expired", "cold-cache"])
    args = parser.parse_args()
    lease = DisplayLease(ROOT, lease_seconds=5)
    if args.child:
        result = lease.acquire(os.getpid())
        primary = next(d for d in result["original"]["displays"] if d["primary"])
        actual = result["actual"]["displays"][0]
        assert len(result["actual"]["displays"]) == 1
        assert (actual["width"], actual["height"]) == (1920, 1080)
        assert (
            abs(
                actual["refreshNumerator"] / actual["refreshDenominator"]
                - primary["refreshNumerator"] / primary["refreshDenominator"]
            )
            < 0.02
        )
        print(
            json.dumps({"case": args.child, "primary": actual, "secondary_disabled": True}),
            flush=True,
        )
        time.sleep(1)
        if args.child == "crash":
            os._exit(23)
        if args.child == "expired":
            time.sleep(6)  # Deliberately no heartbeat; native guard restores itself.
        elif args.child == "cold-cache":
            cold = result["original"]
            cold["bootTime"] -= 100
            snapshot_file = ROOT / "logs" / "cold-recovery-test.json"
            snapshot_file.write_text(json.dumps(cold), encoding="utf-8")
            lease.command("restore", str(snapshot_file))
            lease.release()
        else:
            lease.release()
        return
    lease.recover()
    baseline = lease.snapshot()
    print("Original displays:", json.dumps(baseline["displays"]), flush=True)
    evidence = []
    try:
        for mode in ("normal", "crash", "expired", "cold-cache"):
            child = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "--child", mode],
                capture_output=True,
                text=True,
                timeout=45,
            )
            print(child.stdout, end="", flush=True)
            if child.returncode != (23 if mode == "crash" else 0):
                raise RuntimeError(child.stderr)
            deadline = time.monotonic() + 12
            restored = False
            while time.monotonic() < deadline:
                if signature(lease.snapshot()) == signature(baseline):
                    restored = True
                    break
                time.sleep(0.25)
            assert restored, f"{mode}: automatic restore failed"
            lease.recover()
            evidence.append({"case": mode, "restored": True, "refresh_preserved": True})
            print(f"PASS {mode}: original screens/modes/refresh restored", flush=True)
        report = ROOT / "logs" / "display-live-test.json"
        report.write_text(
            json.dumps({"baseline": baseline["displays"], "tests": evidence}, indent=2),
            encoding="utf-8",
        )
    finally:
        # Parent emergency fallback is NOT counted as a passed automatic restore.
        if signature(lease.snapshot()) != signature(baseline):
            snapshot_file = ROOT / "logs" / "emergency-display-snapshot.json"
            snapshot_file.write_text(json.dumps(baseline), encoding="utf-8")
            lease.command("restore", str(snapshot_file))


if __name__ == "__main__":
    main()
