from pathlib import Path
import asyncio
import sys

import pytest

from launch import (
    _control_service,
    _pids_using_tcp_port,
    _terminate_ultravnc_processes,
    check_ultravnc,
    migrate_single_click_mode,
    reclaim_port,
    remove_legacy_scheduled_tasks,
    forward_to_project_python,
    main,
    run,
)
from pre_vnc.config import ConfigurationError, Settings
from pre_vnc.gateway import STREAMING_KEY
from types import SimpleNamespace


def _settings(tmp_path: Path) -> Settings:
    return Settings(tmp_path, "a sufficiently long gateway secret", "abcdefgh")


def _write_ini(
    settings: Settings,
    poll_on_event: str = "0",
    driver: str = "0",
    service_commandline: str = "",
) -> None:
    target = settings.ultravnc_ini
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        f"""[admin]
LoopbackOnly=1
AllowLoopback=1
SocketConnect=1
HTTPConnect=0
PortNumber=5901
MSLogonRequired=0
NewMSLogon=0
UseDSMPlugin=0
service_commandline={service_commandline}
[poll]
PollFullScreen=1
OnlyPollOnEvent={poll_on_event}
EnableDriver={driver}
""",
        encoding="utf-8",
    )


def test_preflight_rejects_event_only_capture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ProgramData", str(tmp_path / "programdata"))
    settings = _settings(tmp_path)
    _write_ini(settings, poll_on_event="1")
    monkeypatch.setattr("launch.subprocess.run", lambda *args, **kwargs: _running_service())
    with pytest.raises(ConfigurationError, match="OnlyPollOnEvent"):
        check_ultravnc(settings)


def test_preflight_rejects_mirror_driver(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ProgramData", str(tmp_path / "programdata"))
    settings = _settings(tmp_path)
    _write_ini(settings, driver="1")
    monkeypatch.setattr("launch.subprocess.run", lambda *args, **kwargs: _running_service())
    with pytest.raises(ConfigurationError, match="EnableDriver"):
        check_ultravnc(settings)


def test_preflight_accepts_legacy_single_click_exit_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ProgramData", str(tmp_path / "programdata"))
    settings = _settings(tmp_path)
    _write_ini(settings, service_commandline="-sc_exit")
    monkeypatch.setattr("launch.subprocess.run", lambda *args, **kwargs: _running_service())
    check_ultravnc(settings)


def test_non_admin_single_click_migration_never_blocks_startup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ProgramData", str(tmp_path / "programdata"))
    settings = _settings(tmp_path)
    _write_ini(settings, service_commandline="-sc_exit")
    monkeypatch.setattr("launch._is_administrator", lambda: False)

    assert migrate_single_click_mode(settings) is False


def test_admin_ssh_migrates_single_click_mode_silently(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ProgramData", str(tmp_path / "programdata"))
    settings = _settings(tmp_path)
    _write_ini(settings, service_commandline="-sc_exit")
    monkeypatch.setattr("launch._is_administrator", lambda: True)
    monkeypatch.setattr("launch.SINGLE_CLICK_MIGRATOR", tmp_path / "migrate.ps1")
    (tmp_path / "migrate.ps1").write_text("", encoding="utf-8")

    class Result:
        returncode = 0
        stdout = ""
        stderr = ""

    def migrate(*args, **kwargs):
        _write_ini(settings, service_commandline="")
        return Result()

    monkeypatch.setattr("launch.subprocess.run", migrate)

    assert migrate_single_click_mode(settings) is True


def _running_service():
    class Result:
        returncode = 0
        stdout = "STATE              : 4  RUNNING"

    return Result()


def test_finds_every_process_using_local_port(monkeypatch: pytest.MonkeyPatch) -> None:
    class Result:
        returncode = 0
        stdout = """\
  Proto  Local Address          Foreign Address        State           PID
  TCP    127.0.0.1:6080         0.0.0.0:0              LISTENING       123
  TCP    [::1]:6080             [::]:0                 LISTENING       456
  TCP    127.0.0.1:5901         0.0.0.0:0              LISTENING       789
  TCP    127.0.0.1:6080         127.0.0.1:50000        TIME_WAIT       0
  TCP    [::1]:6080             [::1]:50001            TIME_WAIT       999
  TCP    127.0.0.1:6080         127.0.0.1:50002        CLOSED          0
  TCP    127.0.0.1:60801        0.0.0.0:0              LISTENING       888
  TCP    127.0.0.1:50003        127.0.0.1:6080         ESTABLISHED     777
"""

    monkeypatch.setattr("launch.subprocess.run", lambda *args, **kwargs: Result())
    assert _pids_using_tcp_port(6080) == {123, 456}


def test_reclaim_port_force_kills_process_trees(monkeypatch: pytest.MonkeyPatch) -> None:
    port_owners = iter(({123, 456}, set()))
    killed: list[list[str]] = []

    monkeypatch.setattr("launch._pids_using_tcp_port", lambda port: next(port_owners))
    monkeypatch.setattr(
        "launch.subprocess.run",
        lambda command, **kwargs: killed.append(command),
    )

    reclaim_port(6080)

    assert killed == [
        ["taskkill.exe", "/PID", "123", "/T", "/F"],
        ["taskkill.exe", "/PID", "456", "/T", "/F"],
    ]


def test_reclaim_port_reports_stale_elevated_owner_without_uac(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    port_owners = iter(({123}, {123}))

    monkeypatch.setattr("launch._pids_using_tcp_port", lambda port: next(port_owners))
    monkeypatch.setattr("launch.subprocess.run", lambda *args, **kwargs: None)

    with pytest.raises(ConfigurationError, match="normal Windows SSH session"):
        reclaim_port(6080, timeout=0)


def test_reclaim_port_waits_for_delayed_exit_and_reclaims_replacement(monkeypatch):
    owners = iter(({123}, {123}, {456}, set()))
    killed, sleeps = [], []
    monkeypatch.setattr("launch._pids_using_tcp_port", lambda port: next(owners))
    monkeypatch.setattr("launch.subprocess.run", lambda cmd, **kw: killed.append(cmd))
    monkeypatch.setattr("launch.time.sleep", lambda seconds: sleeps.append(seconds))
    reclaim_port(6080)
    assert killed == [["taskkill.exe", "/PID", "123", "/T", "/F"],
                      ["taskkill.exe", "/PID", "456", "/T", "/F"]]
    assert sleeps == [.1, .1]


def test_reclaim_port_with_only_time_wait_never_kills(monkeypatch):
    result = SimpleNamespace(returncode=0, stdout=
        "TCP 127.0.0.1:6080 127.0.0.1:50000 TIME_WAIT 0\n")
    commands = []

    def execute(command, **kwargs):
        commands.append(command)
        return result

    monkeypatch.setattr("launch.subprocess.run", execute)
    reclaim_port(6080)
    assert commands == [["netstat.exe", "-ano", "-p", "tcp"]]


def test_reclaim_port_releases_real_isolated_windows_listener():
    import os
    import socket
    import subprocess
    import sys

    if os.name != 'nt':
        pytest.skip('Windows port reclamation')
    # Use an ephemeral loopback port, never the user's live 6080 listener.
    child = subprocess.Popen(
        [getattr(sys, '_base_executable', sys.executable), '-u', '-c',
         "import socket,time; s=socket.socket(); s.bind(('127.0.0.1',0)); "
         "s.listen(); print(s.getsockname()[1],flush=True); time.sleep(60)"],
        stdout=subprocess.PIPE, text=True, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    try:
        port = int(child.stdout.readline())
        assert 0 < port < 65536
        assert child.pid in _pids_using_tcp_port(port)
        reclaim_port(port)
        child.wait(timeout=5)
        assert not _pids_using_tcp_port(port)
        with socket.socket() as replacement:
            replacement.bind(('127.0.0.1', port))
            replacement.listen()
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)
        child.stdout.close()


def test_service_start_uses_direct_service_control(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Result:
        def __init__(self, returncode: int) -> None:
            self.returncode = returncode
            self.stdout = ""
            self.stderr = ""

    commands: list[list[str]] = []
    monkeypatch.setattr("launch._service_state", lambda: "STOPPED")
    monkeypatch.setattr(
        "launch.subprocess.run",
        lambda command, **kwargs: commands.append(command) or Result(0),
    )

    _control_service("start")

    assert commands == [["sc.exe", "start", "uvnc_service"]]


def test_stop_pending_waits_instead_of_raising_service_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands: list[list[str]] = []
    monkeypatch.setattr("launch._service_state", lambda: "STOP_PENDING")
    monkeypatch.setattr(
        "launch.subprocess.run",
        lambda command, **kwargs: commands.append(command),
    )

    _control_service("stop")

    assert commands == []


def test_admin_ssh_silently_removes_retired_scheduled_tasks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands: list[list[str]] = []
    monkeypatch.setattr("launch._is_administrator", lambda: True)
    monkeypatch.setattr(
        "launch.subprocess.run",
        lambda command, **kwargs: commands.append(command),
    )

    remove_legacy_scheduled_tasks()

    assert commands == [
        ["schtasks.exe", "/Delete", "/TN", "PreVNC-Start", "/F"],
        ["schtasks.exe", "/Delete", "/TN", "PreVNC-Cleanup", "/F"],
        ["schtasks.exe", "/Delete", "/TN", "PreVNC-Reclaim-6080", "/F"],
    ]


def test_stopped_service_force_removes_legacy_desktop_children(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands: list[list[str]] = []
    monkeypatch.setattr("launch._ultravnc_pids", lambda: {101, 202})
    monkeypatch.setattr(
        "launch.subprocess.run",
        lambda command, **kwargs: commands.append(command),
    )

    _terminate_ultravnc_processes()

    assert commands == [
        ["taskkill.exe", "/PID", "101", "/T", "/F"],
        ["taskkill.exe", "/PID", "202", "/T", "/F"],
    ]


def test_runtime_forwarding_waits_for_child_cleanup(monkeypatch, capsys, tmp_path) -> None:
    waits = iter([KeyboardInterrupt(), 0])
    commands = []

    class Child:
        def wait(self):
            result = next(waits)
            if isinstance(result, BaseException):
                raise result
            return result

    monkeypatch.setattr("launch.sys.argv", ["launch.py", "--check"])
    monkeypatch.setattr("launch.sys.executable", str(tmp_path / "other-python.exe"))
    monkeypatch.setattr("launch.subprocess.Popen", lambda command, **kwargs: commands.append(command) or Child())
    assert forward_to_project_python() == 0
    assert commands[0][-1] == "--check"
    assert "Starting with project Python" in capsys.readouterr().out


def test_interactive_dependency_handoff_returns_to_menu_in_same_terminal(monkeypatch):
    import launch
    from pre_vnc import terminal, updater

    events = []
    codes = iter([updater.DEPENDENCY_HANDOFF_EXIT, 0])

    class ScreenOwner:
        def __init__(self, *, owns_screen, input_enabled=True):
            self.owns_screen = owns_screen
            assert owns_screen != input_enabled

        def __enter__(self):
            events.append('alternate-screen-open')
            return self

        def __exit__(self, *_):
            events.append('alternate-screen-closed')

    class Child:
        def wait(self):
            code = next(codes)
            events.append(('child-exited', code))
            return code

    def spawn(command, **options):
        assert set(options) == {'env'}  # Foreground, same input/output; no new console.
        assert options['env'][terminal.SHARED_SCREEN] == '1'
        events.append(('child-started', options['env'].get(launch.UPDATE_COMPLETED)))
        return Child()

    def screen(title, install, *, terminal_factory, report_error):
        assert events[-1] == ('child-exited', updater.DEPENDENCY_HANDOFF_EXIT)
        assert not terminal_factory().owns_screen
        install(progress=lambda *args: None, output=lambda line: None)

    def finish(root, *, progress, output):
        assert callable(progress) and callable(output)
        events.append(('installed-and-verified', root))

    monkeypatch.setattr(launch.sys, 'argv', ['launch.py'])
    monkeypatch.setenv('TERM', 'xterm')
    monkeypatch.setattr(launch.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(launch.sys.stdout, 'isatty', lambda: True)
    monkeypatch.setattr(launch.subprocess, 'Popen', spawn)
    monkeypatch.setattr(terminal, 'Terminal', ScreenOwner)
    monkeypatch.setattr(terminal, 'dependency_update_screen', screen)
    monkeypatch.setattr(updater, 'finish_pending_dependency_install', finish)
    assert forward_to_project_python() == 0
    assert events == ['alternate-screen-open', ('child-started', None),
                      ('child-exited', updater.DEPENDENCY_HANDOFF_EXIT),
                      ('installed-and-verified', launch.PROJECT_ROOT), ('child-started', '1'),
                      ('child-exited', 0), 'alternate-screen-closed']


def test_check_mode_has_no_service_or_port_mutations(monkeypatch, tmp_path, capsys) -> None:
    monkeypatch.setattr("launch.sys.argv", ["launch.py", "--check"])
    monkeypatch.setattr("launch.load_settings", lambda root: _settings(tmp_path))
    monkeypatch.setattr("launch.check_ultravnc", lambda settings: None)

    def forbidden(*args):
        pytest.fail("Read-only check attempted to change machine state")

    for name in ("reclaim_port", "start_ultravnc", "stop_ultravnc",
                 "migrate_single_click_mode", "remove_legacy_scheduled_tasks"):
        monkeypatch.setattr(f"launch.{name}", forbidden)
    main()
    assert "No services or tunnel started" in capsys.readouterr().out


def test_default_launch_opens_menu_without_starting(monkeypatch):
    menus = []
    monkeypatch.setattr('launch.sys.argv', ['launch.py'])
    monkeypatch.setattr('launch.run_menu', lambda *args, **kwargs: menus.append(args))
    monkeypatch.setattr('launch.spawn_detached', lambda *args: pytest.fail('Opening menu spawned worker'))
    main()
    assert menus[0][0] == 'PC Remote Desktop'


def test_menu_start_reports_progress_without_printing_a_second_url(monkeypatch, tmp_path, capsys):
    import launch

    notices = []
    monkeypatch.setattr(launch, 'control', lambda root: None)
    monkeypatch.setattr(launch, 'legacy_status', lambda root: None)
    monkeypatch.setattr(launch, 'require_dependencies_ready', lambda root: None)
    monkeypatch.setattr(launch, 'repair_installation', lambda root, *, output: output('Checking installation'))
    monkeypatch.setattr(launch, 'spawn_detached', lambda command, root: object())

    def ready(root, child, previous, *, on_fallback):
        on_fallback('Trying the backup connection')
        return {'phase': 'running', 'url': 'https://fixture.example.test'}

    monkeypatch.setattr(launch, 'wait_ready', ready)
    launch.start_background(tmp_path, output=notices.append)
    assert notices == ['Checking installation', 'Waiting for the tunnel', 'Trying the backup connection']
    assert capsys.readouterr().out == ''


def test_explicit_restart_stops_before_starting(monkeypatch):
    calls = []
    monkeypatch.setattr('launch.sys.argv', ['launch.py', '--restart'])
    monkeypatch.setattr('launch.stop_background', lambda root: calls.append('stop'))
    monkeypatch.setattr('launch.start_background', lambda *args: calls.append('start'))
    main()
    assert calls == ['stop', 'start']


def test_project_python_foreground_with_real_child(monkeypatch, tmp_path) -> None:
    import sys
    script = tmp_path / "launch.py"
    script.write_text("import sys; print('child finished', flush=True); sys.exit(7)", encoding="utf-8")
    monkeypatch.setattr("launch.PROJECT_ROOT", tmp_path)
    monkeypatch.setattr("launch.VENV_PYTHON", Path(sys.executable))
    monkeypatch.setattr("launch.sys.argv", [str(script)])
    assert forward_to_project_python() == 7


async def test_runner_cleanup_on_gateway_start_failure(monkeypatch, tmp_path) -> None:
    executable = tmp_path / "cloudflared.exe"
    executable.touch()
    cleaned = []

    class Runner:
        def __init__(self, *args, **kwargs):
            self.app = {STREAMING_KEY: SimpleNamespace(enabled=False)}

        async def setup(self):
            raise OSError("synthetic bind failure")

        async def cleanup(self):
            cleaned.append(True)

    monkeypatch.setattr("launch.shutil.which", lambda name: str(executable))
    monkeypatch.setattr("launch.create_app", lambda settings: None)
    monkeypatch.setattr("launch.web.AppRunner", Runner)
    with pytest.raises(OSError, match="bind failure"):
        await run(_settings(tmp_path))
    assert cleaned == [True]


async def test_tunnel_forced_kill_and_gateway_cleanup_on_cancel(monkeypatch, tmp_path) -> None:
    executable = tmp_path / "cloudflared.exe"
    executable.touch()
    calls = []

    class Runner:
        def __init__(self, *args, **kwargs):
            self.app = {STREAMING_KEY: SimpleNamespace(enabled=False)}

        async def setup(self):
            pass

        async def cleanup(self):
            calls.append("cleanup")

    class Site:
        def __init__(self, *args):
            pass

        async def start(self):
            pass

    class Process:
        returncode = None

        def terminate(self):
            calls.append("terminate")

        def kill(self):
            calls.append("kill")
            self.returncode = -1

        async def wait(self):
            if self.returncode is None:
                raise TimeoutError()
            return self.returncode

    async def spawn(*args, **kwargs):
        assert args[-2:] == ("--protocol", "http2")
        return Process()

    async def stream(process):
        raise asyncio.CancelledError()

    monkeypatch.setattr("launch.shutil.which", lambda name: str(executable))
    monkeypatch.setattr("launch.create_app", lambda settings: None)
    monkeypatch.setattr("launch.web.AppRunner", Runner)
    monkeypatch.setattr("launch.web.TCPSite", Site)
    monkeypatch.setattr("launch.asyncio.create_subprocess_exec", spawn)
    monkeypatch.setattr("launch._stream_tunnel", stream)
    with pytest.raises(asyncio.CancelledError):
        await run(_settings(tmp_path), tunnel="cloudflare")
    assert calls == ["terminate", "kill", "cleanup"]


@pytest.mark.parametrize("advertised", [False, True])
async def test_real_zero_exit_before_tunnel_registration_is_not_success(advertised):
    import launch
    command = 'print("https://fixture.trycloudflare.com")' if advertised else 'print("Usage: cloudflared")'
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", command, stdout=asyncio.subprocess.PIPE,
    )
    with pytest.raises(launch.ConfigurationError, match=(
        "before registering a connection" if advertised else "before providing a URL"
    )):
        await launch._stream_tunnel(process)
    assert process.returncode == 0


async def test_tunnel_start_requires_registration_and_url():
    import launch
    stdout = asyncio.StreamReader()
    process = SimpleNamespace(stdout=stdout)
    activity = asyncio.create_task(launch._stream_tunnel(process))
    stdout.feed_data(b" | https://fixture.trycloudflare.com |\n")
    await asyncio.sleep(0)
    assert not activity.done()
    stdout.feed_data(b"INFO Registered tunnel connection connIndex=0\n")
    assert await asyncio.wait_for(activity, 1) == "https://fixture.trycloudflare.com"


async def test_start_recovers_from_one_early_zero_exit(monkeypatch, tmp_path, capsys):
    import launch
    from aiohttp import web

    app = web.Application()
    app[STREAMING_KEY] = SimpleNamespace(enabled=False)
    spawn = asyncio.create_subprocess_exec
    processes = []
    configs = []
    ready = asyncio.Event()

    class Runtime:
        update_task = None

        def ready(self, url):
            assert url == "https://fixture.trycloudflare.com"
            ready.set()

        def publish(self, **kwargs):
            assert kwargs["tunnel_pid"] == processes[-1].pid

    async def fake_tunnel(*args, **kwargs):
        assert args[1] == "tunnel"
        configs.append(Path(args[args.index("--config") + 1]))
        assert configs[-1].read_text().strip() == "{}"
        assert "TUNNEL_TOKEN" not in kwargs["env"]
        code = ("print('Usage: fake-tunnel')" if not processes else
                "import time; print('https://fixture.trycloudflare.com'); "
                "print('Registered tunnel connection'); time.sleep(60)")
        process = await spawn(sys.executable, "-u", "-c", code,
                             stdout=kwargs["stdout"], stderr=kwargs["stderr"])
        processes.append(process)
        return process

    monkeypatch.setenv("TUNNEL_TOKEN", "disposable-not-a-real-token")
    monkeypatch.setattr(launch, "find_cloudflared", lambda _: "owned-tunnel")
    monkeypatch.setattr(launch, "create_app", lambda *args: app)
    monkeypatch.setattr(launch.asyncio, "create_subprocess_exec", fake_tunnel)
    settings = Settings(tmp_path, "owned-fixture", "ownedvnc", port=0)
    # A custom controller selects the isolated gateway fixture, not the native
    # supervisor. Runtime still proves readiness was published only once.
    task = asyncio.create_task(run(settings, runtime=Runtime(), controller=object(), tunnel="cloudflare"))
    try:
        await asyncio.wait_for(ready.wait(), 8)
        assert len(processes) == 2 and processes[0].returncode == 0
        assert capsys.readouterr().out.count("https://fixture.trycloudflare.com") == 1
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert all(process.returncode is not None for process in processes)
    assert len(set(configs)) == 1 and not configs[0].exists()


@pytest.mark.parametrize("install_fails", [False, True])
def test_update_restarts_a_running_bridge_when_the_release_needs_it(tmp_path, monkeypatch, install_fails):
    import launch
    from pre_vnc import updater

    calls = []
    monkeypatch.setattr(launch, 'control', lambda root, *a: {'phase': 'running', 'live_updates': True})
    monkeypatch.setattr(launch, 'stop_background', lambda root: calls.append('stop'))
    monkeypatch.setattr(launch, 'start_background',
                        lambda root, skip=False, tunnel=launch.DEFAULT_TUNNEL: calls.append('start'))

    def fake_update(root, *, active, apply_live=None, progress=None, **_):
        if active:
            raise updater.RestartRequired('Stop the bridge first.')
        calls.append('install')
        if install_fails:
            raise RuntimeError('disk full')
        return 'Release updated to 9.9.9.'

    monkeypatch.setattr(updater, 'update', fake_update)
    if install_fails:
        with pytest.raises(RuntimeError, match='disk full'):
            launch.repository_update(tmp_path)
        # A failed update never leaves the user without their bridge.
        assert calls == ['stop', 'install', 'start']
    else:
        message = launch.repository_update(tmp_path)
        assert calls == ['stop', 'install', 'start']
        assert 'Release updated to 9.9.9' in message and 'restarted' in message
    assert not (tmp_path / launch.RESTART_MARKER).exists()
