"""Read-only live verification of the configured UltraVNC backend."""

from __future__ import annotations

import asyncio
import sys
import traceback
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from launch import check_ultravnc  # noqa: E402
from pre_vnc.config import load_settings  # noqa: E402
from pre_vnc.rfb import RfbBackend  # noqa: E402


async def main() -> None:
    settings = load_settings(PROJECT_ROOT)
    check_ultravnc(settings)
    backend = RfbBackend(settings.vnc_host, settings.vnc_port, settings.vnc_password)
    try:
        await backend.connect_and_authenticate()
    finally:
        await backend.close()
    (PROJECT_ROOT / "logs").mkdir(exist_ok=True)
    (PROJECT_ROOT / "logs" / "live-verification.txt").write_text(
        "LIVE_RFB_VERIFICATION=PASS\n", encoding="utf-8"
    )
    print("LIVE_RFB_VERIFICATION=PASS")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        (PROJECT_ROOT / "logs").mkdir(exist_ok=True)
        (PROJECT_ROOT / "logs" / "live-verification.txt").write_text(
            traceback.format_exc(), encoding="utf-8"
        )
        raise
