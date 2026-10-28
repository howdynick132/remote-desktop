import os
from unittest.mock import MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer

from pre_vnc.console_agent import ConsoleAgent, OwnerHandle, create_agent, serve
from pre_vnc.display import atomic_json


@pytest.mark.skipif(os.name != "nt", reason="Windows handles")
def test_access_denied_owner_uses_bounded_heartbeat(monkeypatch):
    kernel = MagicMock()
    kernel.OpenProcess.return_value = None
    monkeypatch.setattr("pre_vnc.console_agent.ctypes.WinDLL", lambda *a, **kw: kernel)
    monkeypatch.setattr("pre_vnc.console_agent.ctypes.get_last_error", lambda: 5)
    owner = OwnerHandle(123)
    assert owner.alive() and not owner.handle
    owner.close()
    kernel.WaitForSingleObject.assert_not_called()


@pytest.mark.skipif(os.name != "nt", reason="Windows handles")
def test_invalid_owner_is_not_silently_accepted(monkeypatch):
    kernel = MagicMock()
    kernel.OpenProcess.return_value = None
    monkeypatch.setattr("pre_vnc.console_agent.ctypes.WinDLL", lambda *a, **kw: kernel)
    monkeypatch.setattr("pre_vnc.console_agent.ctypes.get_last_error", lambda: 87)
    with pytest.raises(OSError):
        OwnerHandle(999999999)


async def test_prepare_guard_watches_console_agent_not_ssh_pid(tmp_path, monkeypatch):
    runtime = tmp_path / "logs" / "runtime"
    runtime.mkdir(parents=True)
    atomic_json(runtime / "engine-secrets.json", {"agent_token": "test"})
    agent = ConsoleAgent(tmp_path)

    class Owner:
        handle = None

        def alive(self):
            return True

        def close(self):
            pass

    monkeypatch.setattr("pre_vnc.console_agent.OwnerHandle", lambda pid: Owner())
    observed = []
    agent.display.session = lambda: {"unlocked": True}

    def acquire(pid, width, height):
        observed.append(pid)
        return {"actual": {"displays": []}}

    agent.display.acquire = acquire
    agent.display.heartbeat = lambda: None

    async def start():
        return {"host_id": 1, "app_id": 2}

    agent.engines.start = start

    class Request:
        async def json(self):
            return {"owner_pid": 98765, "nonce": "nonce"}

    result = await agent.prepare(Request())
    assert result.status == 200 and observed == [os.getpid()]


async def test_agent_expires_inaccessible_owner(tmp_path, monkeypatch):
    import asyncio
    import time

    runtime = tmp_path / "logs" / "runtime"
    runtime.mkdir(parents=True)
    atomic_json(runtime / "engine-secrets.json", {"agent_token": "test"})
    agent = ConsoleAgent(tmp_path)
    agent.owner = MagicMock()
    agent.owner.alive.return_value = True
    agent.last_ping = time.monotonic() - 16
    agent.display.session = lambda: {"unlocked": True}
    agent.engines.alive = lambda: True
    expired = asyncio.Event()

    async def release():
        agent.owner = None
        expired.set()

    agent._release = release
    task = asyncio.create_task(agent.watch())
    try:
        await asyncio.wait_for(expired.wait(), 2)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_local_agent_requires_secret_even_on_loopback(tmp_path):
    runtime = tmp_path / "logs" / "runtime"
    runtime.mkdir(parents=True)
    atomic_json(runtime / "engine-secrets.json", {"agent_token": "test"})
    client = TestClient(TestServer(create_agent(tmp_path)))
    await client.start_server()
    try:
        assert (await client.get("/status")).status == 403
        assert (
            await client.get("/status", headers={"Authorization": "Bearer wrong"})
        ).status == 403
        assert (await client.get("/status", headers={"Authorization": "Bearer test"})).status == 200
    finally:
        await client.close()


async def test_startup_renews_native_guard_past_old_heartbeat_deadline(tmp_path):
    import asyncio
    import time

    runtime = tmp_path / "logs" / "runtime"
    runtime.mkdir(parents=True)
    atomic_json(runtime / "engine-secrets.json", {"agent_token": "test"})
    agent = ConsoleAgent(tmp_path)
    agent.owner = MagicMock()
    agent.owner.alive.return_value = True
    agent.preparing = True
    agent.prepare_started = time.monotonic() - 20
    agent.last_ping = time.monotonic() - 20
    agent.display.session = lambda: {"unlocked": True}
    agent.engines.alive = lambda: False  # Still starting, not a crashed engine.
    renewed = asyncio.Event()
    loop = asyncio.get_running_loop()
    agent.display.heartbeat = lambda: loop.call_soon_threadsafe(renewed.set)

    async def forbidden_release():
        pytest.fail("A valid startup released its native recovery guard")

    agent._release = forbidden_release
    task = asyncio.create_task(agent.watch())
    try:
        await asyncio.wait_for(renewed.wait(), 2)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def test_duplicate_worker_cannot_restore_active_display_journal(tmp_path, monkeypatch):
    listener = MagicMock()
    listener.bind.side_effect = OSError("port already owned")
    monkeypatch.setattr("pre_vnc.console_agent.socket.socket", lambda *a: listener)

    def forbidden_create(root):
        pytest.fail("Duplicate worker constructed/recovered another worker's display lease")

    monkeypatch.setattr("pre_vnc.console_agent.create_agent", forbidden_create)
    serve(tmp_path)
    listener.close.assert_called_once()


async def test_engine_cleanup_error_still_restores_display(tmp_path):
    runtime = tmp_path / "logs" / "runtime"
    runtime.mkdir(parents=True)
    atomic_json(runtime / "engine-secrets.json", {"agent_token": "test"})
    agent = ConsoleAgent(tmp_path)
    owner = agent.owner = MagicMock()
    agent.owner_nonce = "nonce"
    restored = []
    agent.display.release = lambda: restored.append(True)

    async def failed_stop():
        raise OSError("engine cleanup failed")

    agent.engines.stop = failed_stop
    with pytest.raises(OSError, match="engine cleanup"):
        await agent._release()
    assert restored == [True] and agent.owner is None and agent.owner_nonce is None
    owner.close.assert_called_once()
