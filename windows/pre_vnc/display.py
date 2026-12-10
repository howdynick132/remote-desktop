"""Console-session display lease. The native guard survives Python termination."""

from __future__ import annotations

import json
import contextlib
import os
import secrets
import subprocess
import time
from pathlib import Path
from typing import Any


def _active_console_session() -> int | None:
    if os.name != 'nt':
        return None
    import ctypes
    from ctypes import wintypes

    active_console = ctypes.windll.kernel32.WTSGetActiveConsoleSessionId
    active_console.restype = wintypes.DWORD
    session = active_console()
    return None if session == 0xFFFFFFFF else session


def _session_information(session: int, information: int) -> bytes | None:
    import ctypes
    from ctypes import wintypes

    wts = ctypes.windll.wtsapi32
    query = wts.WTSQuerySessionInformationW
    query.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_int,
                      ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.DWORD)]
    query.restype = wintypes.BOOL
    free = wts.WTSFreeMemory
    free.argtypes = [ctypes.c_void_p]
    free.restype = None
    value, size = ctypes.c_void_p(), wintypes.DWORD()
    if not query(None, session, information, ctypes.byref(value), ctypes.byref(size)):
        return None
    try:
        return ctypes.string_at(value, size.value)
    finally:
        free(value)


def console_user_present() -> bool | None:
    """Return a confirmed console sign-in state without starting an agent."""
    session = _active_console_session()
    if session is None:
        return None
    user = _session_information(session, 5)  # WTSUserName, UTF-16
    return None if user is None else bool(user.rstrip(b'\0'))


def console_display_state() -> tuple[int, str] | None:
    """Identify console transitions without relying on a signed-in capture agent."""
    session = _active_console_session()
    if session is None:
        return None
    user = _session_information(session, 5)
    if user is None:
        return None
    if not user.rstrip(b'\0'):
        return session, 'signed-out'
    info = _session_information(session, 25)  # WTSSessionInfoEx
    # The Windows 10/11 level-one layout matches the native display helper.
    if info is None or len(info) < 20 or int.from_bytes(info[:4], 'little') != 1:
        return None
    flags = int.from_bytes(info[16:20], 'little', signed=True)
    if flags not in (0, 1):
        return None
    return session, 'unlocked' if flags else 'locked'


def atomic_json(path: Path, value: Any) -> None:
    temporary = path.with_suffix(f".{secrets.token_hex(4)}.tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        deadline = time.monotonic() + 1
        while True:
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                # Windows readers/antivirus may briefly hold the destination
                # without FILE_SHARE_DELETE. Never truncate a live journal or
                # fail its shutdown transaction just because a CLI read it.
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.02)
    finally:
        with contextlib.suppress(OSError):
            temporary.unlink(missing_ok=True)


class DisplayError(RuntimeError):
    pass


class DisplayLease:
    def __init__(self, root: Path, lease_seconds: int = 15) -> None:
        self.root = root
        self.helper = root / "vendor" / "display-helper" / "DisplayBridge.exe"
        # Separate executable permits an update while an older recovery guard
        # is still protecting a live session. Never replace/kill that process.
        self.guard_helper = root / "vendor" / "display-helper" / "DisplayGuardV4.exe"
        self.runtime = root / "logs" / "runtime"
        self.runtime.mkdir(parents=True, exist_ok=True)
        self.journal = self.runtime / "display-journal.json"
        self.lease_seconds = lease_seconds
        self.guard: subprocess.Popen | None = None
        self.transaction: dict | None = None

    def command(self, *args: str) -> dict:
        result = subprocess.run(
            [str(self.helper), *args],
            capture_output=True,
            text=True,
            timeout=35,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode:
            raise DisplayError(result.stderr.strip() or "Native display operation failed")
        return json.loads(result.stdout)

    def snapshot(self) -> dict:
        return self.command("snapshot")

    def session(self) -> dict:
        return self.command("session")

    def current_mode(self) -> dict | None:
        """Small guard telemetry, not another display API query per HTTP poll."""
        if self.transaction:
            path = Path(self.transaction['expected_file'] + '.current')
            try:
                value = json.loads(path.read_text(encoding='utf-8'))
                if isinstance(value.get('displays'), list):
                    return value
            except (OSError, ValueError):
                pass  # Guard may be replacing its small diagnostic record.
        return None

    def recover(self) -> bool:
        if not self.journal.exists():
            return False
        state = json.loads(self.journal.read_text(encoding="utf-8"))
        if state["phase"] == "restored":
            return False
        # Used on console-agent startup before it accepts a new transaction.
        # The independent guard may still be finishing; never clear the journal
        # before the native helper's topology read-back succeeds.
        self.command("restore", state["snapshot_file"])
        state["phase"] = "restored"
        atomic_json(self.journal, state)
        return True

    def acquire(self, owner_pid: int, width: int = 1920, height: int = 1080, *, game_width: int = 0, game_height: int = 0) -> dict:
        if self.transaction:
            raise DisplayError("A display transaction is already active")
        if (game_width, game_height) != (0, 0) and not (640 <= game_width <= 16384 and 480 <= game_height <= 16384):
            raise DisplayError("Invalid fullscreen game resolution")
        if not self.guard_helper.is_file():
            raise DisplayError("Display mode guard is missing. Run scripts/build_display_helper.ps1.")
        session = self.session()
        if not session["unlocked"] or session["worker_session"] != session["session_id"]:
            raise DisplayError(
                "The console session is not unlocked or worker is in the wrong session"
            )
        original = self.snapshot()
        identifier = secrets.token_hex(12)
        directory = self.runtime / identifier
        directory.mkdir()
        snapshot_file = directory / "snapshot.json"
        expected_file = directory / "stream-mode.json"
        heartbeat, ready, result = (directory / name for name in ("heartbeat", "ready", "result"))
        atomic_json(snapshot_file, original)
        heartbeat.touch()
        state = {
            "schema": 1,
            "id": identifier,
            "owner_pid": owner_pid,
            "phase": "armed",
            "snapshot_file": str(snapshot_file),
            "expected_file": str(expected_file),
            "heartbeat": str(heartbeat),
            "result": str(result),
        }
        atomic_json(self.journal, state)
        self.transaction = state
        self.guard = subprocess.Popen(
            [
                str(self.guard_helper),
                "guard",
                str(snapshot_file),
                str(heartbeat),
                str(ready),
                str(result),
                str(owner_pid),
                str(self.lease_seconds),
                str(expected_file),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        deadline = time.monotonic() + 5
        while not ready.exists():
            if self.guard.poll() is not None or time.monotonic() > deadline:
                self.transaction = None
                raise DisplayError(
                    "Independent display recovery guard could not arm; no changes applied"
                )
            time.sleep(0.05)
        try:
            actual = self.command("apply", str(snapshot_file), str(width), str(height))
            # Arm mode maintenance only after the native apply/read-back succeeds.
            # This is the remote-mode baseline, NOT the pre-bridge desktop mode.
            expected = dict(actual)
            if game_width and game_height:
                expected.update(gameWidth=game_width, gameHeight=game_height)
            atomic_json(expected_file, expected)
            state["phase"] = "applied"
            atomic_json(self.journal, state)
            return {"original": original, "actual": actual, "transaction": identifier}
        except BaseException:
            self.release()
            raise

    def heartbeat(self) -> None:
        if self.transaction:
            result = Path(self.transaction["result"])
            if result.exists() or self.guard is None or self.guard.poll() is not None:
                raise DisplayError("Independent guard has ended; display lease is not active")
            Path(self.transaction["heartbeat"]).touch()

    def release(self) -> dict:
        if not self.transaction:
            return {"restored": True, "active": False}
        state = self.transaction
        state["phase"] = "restoring"
        atomic_json(self.journal, state)
        Path(state["heartbeat"]).unlink(missing_ok=True)
        if state.get("expected_file"):
            Path(state["expected_file"]).unlink(missing_ok=True)
        if self.guard:
            try:
                self.guard.wait(timeout=30)
            except subprocess.TimeoutExpired:
                # Don't kill the safety process. Attempt verified restore, and
                # leave it to retry if the driver is temporarily unavailable.
                pass
        self.command("restore", state["snapshot_file"])
        state["phase"] = "restored"
        atomic_json(self.journal, state)
        self.transaction = None
        self.guard = None
        return {"restored": True, "active": False}
