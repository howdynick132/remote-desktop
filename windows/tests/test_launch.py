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
        def wait(self, timeout=None):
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
        def wait(self, timeout=None):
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

    for name in ("start_ultravnc", "stop_ultravnc",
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
    monkeypatch.setattr(launch, 'require_dependencies_ready', lambda root: None)
    monkeypatch.setattr(launch, 'require_key', lambda root: None)
    monkeypatch.setattr(launch, 'spawn_detached', lambda command, root: object())

    def ready(root, child, previous):
        return {'phase': 'running', 'url': 'https://fixture.example.test'}

    monkeypatch.setattr(launch, 'wait_ready', ready)
    launch.start_background(tmp_path, output=notices.append)
    assert notices == ['Waiting for the tunnel']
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
    cleaned = []

    class Runner:
        def __init__(self, *args, **kwargs):
            self.app = {STREAMING_KEY: SimpleNamespace(enabled=False)}

        async def setup(self):
            raise OSError("synthetic bind failure")

        async def cleanup(self):
            cleaned.append(True)

    monkeypatch.setattr("launch.create_app", lambda settings: None)
    monkeypatch.setattr("launch.web.AppRunner", Runner)
    with pytest.raises(OSError, match="bind failure"):
        await run(_settings(tmp_path))
    assert cleaned == [True]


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


def test_start_requests_dependency_handoff_when_installed_viewer_is_missing(tmp_path, monkeypatch):
    import launch

    saved = []
    monkeypatch.setattr(launch, "os", SimpleNamespace(name="nt", environ={}))
    monkeypatch.setattr(launch, "install_state", lambda _: {"digest": "installed"})
    monkeypatch.setattr(launch, "installation_issue", lambda _: None)
    monkeypatch.setattr(launch, "asset_present", lambda *_: False)
    monkeypatch.setattr(launch, "find_tunnelrunner", lambda _: "configured")
    monkeypatch.setattr(launch, "save_install_state", lambda root, state: saved.append((root, state)))

    with pytest.raises(launch.DependencyUpdateStarted):
        launch.repair_missing_components(tmp_path)
    assert saved == [(tmp_path, {"digest": "installed", "pending": True})]
