import asyncio
from datetime import datetime
import json
import os
from unittest.mock import MagicMock

import aiohttp
import pytest

from pre_vnc.background import (
    BridgeRuntime, InstanceLock, control, next_cutoff, read_state, spawn_detached, wait_ready,
)


@pytest.mark.parametrize("hour,minute,expected_day", [(14, 44, 19), (14, 45, 20), (20, 0, 20)])
def test_daily_cutoff_is_next_local_245(hour, minute, expected_day):
    cutoff = next_cutoff(datetime(2026, 10, 19, hour, minute, 59))
    assert cutoff == datetime(2026, 10, expected_day, 14, 45)


def test_cross_process_lock_is_exclusive_and_recoverable(tmp_path):
    first, second = InstanceLock(tmp_path), InstanceLock(tmp_path)
    assert first.acquire()
    assert not second.acquire()
    first.close()
    assert second.acquire()
    second.close()


def test_atomic_metadata_retries_windows_reader_sharing(tmp_path, monkeypatch):
    from pre_vnc.display import atomic_json
    import pre_vnc.display as display
    original = display.os.replace
    attempts = []

    def sharing(source, destination):
        attempts.append(True)
        if len(attempts) < 3:
            raise PermissionError("reader briefly holds FILE_SHARE_DELETE")
        original(source, destination)

    monkeypatch.setattr("pre_vnc.display.os.replace", sharing)
    target = tmp_path / "state.json"
    atomic_json(target, {"phase": "stopped"})
    assert json.loads(target.read_text()) == {"phase": "stopped"}
    assert len(attempts) == 3 and not list(tmp_path.glob("*.tmp"))


async def test_authenticated_local_status_stop_and_instance_validation(tmp_path):
    runtime = BridgeRuntime(tmp_path)
    assert await runtime.open()
    try:
        url = f"http://127.0.0.1:{runtime.state['control_port']}"
        async with aiohttp.ClientSession() as client:
            assert (await client.get(url + "/status")).status == 403
            assert (await client.post(url + "/stop")).status == 403
            assert (await client.post(url + "/update")).status == 403
        runtime.ready("https://fixture.trycloudflare.com")
        result = await asyncio.to_thread(control, tmp_path)
        assert result["url"] == "https://fixture.trycloudflare.com"
        assert "control_token" not in result
        stopped = await asyncio.to_thread(control, tmp_path, "stop")
        assert stopped["phase"] == "stopping" and runtime.stop_event.is_set()
        saved = read_state(tmp_path)
        saved["instance"] = "stale-instance"
        from pre_vnc.display import atomic_json
        atomic_json(tmp_path / "logs/runtime/bridge-state.json", saved)
        assert await asyncio.to_thread(control, tmp_path) is None
    finally:
        await runtime.close()


async def test_cutoff_cancels_operation_and_waits_for_cleanup(tmp_path):
    clock = [datetime(2026, 10, 19, 14, 44)]
    runtime = BridgeRuntime(tmp_path, now=lambda: clock[0])
    assert await runtime.open()
    started, cleaned = asyncio.Event(), asyncio.Event()

    async def operation():
        try:
            started.set()
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0.01)
            cleaned.set()

    task = asyncio.create_task(runtime.supervise(operation()))
    try:
        await started.wait()
        # Simulates wall-clock jump/resume across 2:45 PM.
        clock[0] = datetime(2026, 10, 19, 14, 46)
        await asyncio.wait_for(task, 2)
        assert cleaned.is_set()
        assert runtime.state["phase"] == "stopping"
        assert "2:45 PM" in runtime.state["reason"]
        runtime.finish()
        assert read_state(tmp_path)["phase"] == "stopped"
    finally:
        task.cancel()
        await runtime.close()


async def test_duplicate_worker_does_not_replace_live_state(tmp_path):
    first, second = BridgeRuntime(tmp_path), BridgeRuntime(tmp_path)
    assert await first.open()
    try:
        first.ready("https://first.trycloudflare.com")
        assert not await second.open()
        assert read_state(tmp_path)["instance"] == first.state["instance"]
    finally:
        await first.close()


def test_stale_metadata_is_not_running(tmp_path):
    directory = tmp_path / "logs/runtime"
    directory.mkdir(parents=True)
    (directory / "bridge-state.json").write_text(json.dumps({
        "instance": "dead", "control_port": 1, "control_token": "secret", "phase": "running"
    }))
    assert control(tmp_path) is None


def test_legacy_login_page_cannot_authorize_a_historical_url(tmp_path, monkeypatch):
    from io import BytesIO
    import launch
    (tmp_path / "web").mkdir()
    (tmp_path / "web/login.html").write_text("fixture{{ERROR}}")
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs/launch.log").write_text("https://expired-fixture.trycloudflare.com")
    opener = MagicMock()
    opener.open.return_value = BytesIO(b"fixture")
    monkeypatch.setattr(launch.urllib.request, "build_opener", lambda *args: opener)
    assert launch.legacy_status(tmp_path) == {"phase": "legacy", "url": None}


def test_wait_ready_reports_new_startup_failure(tmp_path, monkeypatch):
    monkeypatch.setattr("pre_vnc.background.control", lambda root: None)
    monkeypatch.setattr("pre_vnc.background.read_state", lambda root: {
        "instance": "new", "phase": "failed", "error": "service unavailable"
    })
    with pytest.raises(RuntimeError, match="service unavailable"):
        wait_ready(tmp_path, MagicMock(), "old", timeout=1)


@pytest.mark.skipif(os.name != "nt", reason="Windows background process flags")
def test_spawn_hides_the_worker_console_and_preserves_job_breakaway(tmp_path, monkeypatch):
    import subprocess
    calls = []
    monkeypatch.setattr("pre_vnc.background.subprocess.Popen", lambda *a, **kw: calls.append((a, kw)))
    spawn_detached(["python", "worker.py"], tmp_path)
    flags = calls[0][1]["creationflags"]
    for flag in (subprocess.CREATE_NO_WINDOW, subprocess.CREATE_NEW_PROCESS_GROUP,
                 subprocess.CREATE_BREAKAWAY_FROM_JOB):
        assert flags & flag
    assert not flags & subprocess.DETACHED_PROCESS
    assert not flags & subprocess.CREATE_NEW_CONSOLE
    assert calls[0][1]["stdin"] == subprocess.DEVNULL
    assert calls[0][1]["close_fds"]


def test_running_cli_only_displays_existing_url(monkeypatch, capsys):
    import launch
    monkeypatch.setattr("launch.sys.argv", ["launch.py"])
    monkeypatch.setattr("launch.control", lambda root: {
        "phase": "running", "url": "https://existing.trycloudflare.com", "stop_at": "2026-10-19T14:45:00"
    })
    monkeypatch.setattr("launch.spawn_detached", lambda *a: pytest.fail("Duplicate worker started"))
    monkeypatch.setattr("launch.reclaim_port", lambda *a: pytest.fail("Existing port reclaimed"))
    launch.main()
    output = capsys.readouterr().out
    assert "Status: ACTIVE" in output
    assert "https://existing.trycloudflare.com" in output


def test_status_cli_does_not_start_bridge(monkeypatch, capsys):
    import launch
    monkeypatch.setattr("launch.sys.argv", ["launch.py", "--status"])
    monkeypatch.setattr("launch.control", lambda root: None)
    monkeypatch.setattr("launch.legacy_status", lambda root: None)
    monkeypatch.setattr("launch.spawn_detached", lambda *a: pytest.fail("Status started a bridge"))
    launch.main()
    assert "not running" in capsys.readouterr().out


async def test_cutoff_during_service_start_waits_then_cleans_up(tmp_path, monkeypatch):
    import threading
    import launch
    from pre_vnc.config import Settings

    runtime = BridgeRuntime(tmp_path)
    monkeypatch.setattr("launch.BridgeRuntime", lambda root: runtime)
    monkeypatch.setattr("launch.configure_logging", lambda root: None)
    monkeypatch.setattr("launch.load_settings", lambda root: Settings(root, "fixture8", "12345678"))
    monkeypatch.setattr("launch.legacy_status", lambda *a: None)
    for name in ("remove_legacy_scheduled_tasks", "migrate_single_click_mode", "check_ultravnc", "reclaim_port"):
        monkeypatch.setattr("launch." + name, lambda *a: None)
    began, release = threading.Event(), threading.Event()
    calls = []

    def start(settings):
        calls.append("starting")
        began.set()
        assert release.wait(3)
        calls.append("started")

    def stop():
        assert calls[-1] == "started"
        calls.append("stopped")

    async def forbidden_run(*a, **kw):
        pytest.fail("Tunnel started after shutdown was requested")

    monkeypatch.setattr("launch.start_ultravnc", start)
    monkeypatch.setattr("launch.stop_ultravnc", stop)
    monkeypatch.setattr("launch.run", forbidden_run)
    worker = asyncio.create_task(launch.worker_main(tmp_path))
    try:
        assert await asyncio.to_thread(began.wait, 2)
        runtime.request_stop("test cutoff")
        await asyncio.sleep(0.05)
        assert calls == ["starting"]
        release.set()
        await asyncio.wait_for(worker, 2)
        assert calls == ["starting", "started", "stopped"]
        assert read_state(tmp_path)["phase"] == "stopped"
    finally:
        release.set()
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
