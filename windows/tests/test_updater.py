import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from pre_vnc.updater import (
    DependencyUpdateStarted, assert_bridge_stopped, check_updates,
    dependency_digest, git_binary, install_dependencies, install_state, menu_update_available,
    record_dependency_install, require_dependencies_ready, save_install_state, update,
)


def command(root, *args):
    return subprocess.check_output([git_binary(), '-C', str(root), *args], text=True).strip()


@pytest.fixture
def repository(tmp_path):
    origin, publisher, client = (tmp_path/name for name in ('origin.git','publisher','client'))
    origin.mkdir()
    command(origin, 'init', '--bare', '--initial-branch=main')
    publisher.mkdir()
    command(publisher, 'init', '-b', 'main')
    command(publisher, 'config', 'user.name', 'Test')
    command(publisher, 'config', 'user.email', 'test@example.invalid')
    (publisher/'project.json').write_text(json.dumps({'repository':str(origin),'branch':'main'}))
    (publisher/'.gitignore').write_text('config/private.txt\nconfig/update-state.json\nlogs/\n')
    (publisher/'app.py').write_text('version = 1\n')
    command(publisher, 'add', '.')
    command(publisher, 'commit', '-m', 'initial')
    command(publisher, 'remote', 'add', 'origin', str(origin))
    command(publisher, 'push', 'origin', 'main')
    command(tmp_path, 'clone', str(origin), str(client))
    record_dependency_install(client)
    return publisher, client


def publish(root, name='app.py'):
    (root/name).write_text('version = 2\n')
    command(root, 'add', name)
    command(root, 'commit', '-m', 'update')
    command(root, 'push', 'origin', 'main')


def test_update_preserves_private_state_and_checks_github(repository):
    publisher, client = repository
    (client/'config').mkdir(exist_ok=True)
    private = client/'config/private.txt'
    private.write_text('disposable-private-setting')
    publish(publisher)
    assert check_updates(client)['behind'] == 1
    assert (client/'app.py').read_text() == 'version = 1\n'
    assert 'Updated' in update(client, install_components=record_dependency_install)
    assert (client/'app.py').read_text() == 'version = 2\n'
    assert private.read_text() == 'disposable-private-setting'
    assert 'Already' in update(client)


def test_git_update_runs_health_after_dependencies_and_when_already_current(repository, monkeypatch):
    publisher, client = repository
    publish(publisher)
    repaired = []

    def health(root, *, active=False):
        assert (root/'app.py').read_text() == 'version = 2\n'
        assert not install_state(root)['pending']
        repaired.append(root)

    monkeypatch.setattr('pre_vnc.updater.repair_installation', health)
    update(client, install_components=record_dependency_install)
    update(client)
    assert repaired == [client, client]


def test_dirty_checkout_resets_tracked_files(repository):
    publisher, client = repository
    publish(publisher)
    (client/'app.py').write_text('my local edit\n')
    (client/'logs/keep.txt').write_text('retained')
    assert 'Updated' in update(client, install_components=record_dependency_install)
    assert (client/'app.py').read_text() == 'version = 2\n'
    assert (client/'logs/keep.txt').read_text() == 'retained'


def test_dependency_update_keeps_active_stream_untouched(repository):
    publisher, client = repository
    publish(publisher, 'requirements.txt')
    with pytest.raises(RuntimeError, match='Stop the bridge'):
        update(client, active=True)
    assert not (client/'requirements.txt').exists()


def test_code_update_also_stops_the_bridge_before_reset(repository):
    publisher, client = repository
    publish(publisher)
    with pytest.raises(RuntimeError, match='Stop the bridge'):
        update(client, active=True, apply_live=lambda: pytest.fail('Applied a Git reset live'))


def test_origin_mismatch_never_falls_back_to_release(repository, monkeypatch):
    from pre_vnc import release_updates
    _, client = repository
    command(client, 'remote', 'set-url', 'origin', 'https://example.invalid/not-this-project')
    monkeypatch.setattr(release_updates, 'latest', lambda _: pytest.fail('Used signed release'))
    with pytest.raises(RuntimeError, match='origin does not match'):
        check_updates(client)


def test_dependency_update_installs_and_verifies_without_manual_setup(repository):
    publisher, client = repository
    publish(publisher, 'requirements.txt')
    installed = []
    def installer(root):
        installed.append(root)
        assert install_state(root)['pending']
        assert (root/'requirements.txt').exists()
        record_dependency_install(root)
    progress = []
    assert 'installed and verified automatically' in update(
        client, install_components=installer, progress=lambda step, label: progress.append(step))
    assert progress == [0, 1, 2, 3]
    assert installed == [client]
    assert not install_state(client)['pending']
    assert 'Already' in update(client)
    assert command(client, 'status', '--porcelain') == ''


def test_failed_install_keeps_settings_and_retries_with_no_new_commit(repository):
    publisher, client = repository
    private = client/'config/private.txt'
    private.write_bytes(b'disposable-local-settings')
    publish(publisher, 'requirements.txt')
    def failed(root):
        raise OSError('simulated installer failure')
    with pytest.raises(RuntimeError, match='Choose Update again'):
        update(client, install_components=failed)
    assert check_updates(client)['behind'] == 0
    assert install_state(client)['pending']
    assert private.read_bytes() == b'disposable-local-settings'
    with pytest.raises(RuntimeError, match='incomplete'):
        require_dependencies_ready(client)
    with pytest.raises(RuntimeError, match='Stop the bridge'):
        update(client, active=True, install_components=lambda root:pytest.fail('Touched active deps'))
    assert 'automatically' in update(client, install_components=record_dependency_install)
    require_dependencies_ready(client)


def test_existing_install_without_receipt_is_repaired_once(repository):
    _, client = repository
    (client/'config/update-state.json').unlink()
    assert 'automatically' in update(client, install_components=record_dependency_install)
    assert 'Already' in update(client)


def test_installer_cannot_claim_success_without_verified_receipt(repository):
    publisher, client = repository
    publish(publisher, 'requirements.txt')
    with pytest.raises(RuntimeError, match='verification is incomplete'):
        update(client, install_components=lambda root:None)
    assert install_state(client)['pending']


def test_dependency_handoff_child_never_opens_an_installer(monkeypatch, tmp_path):
    def forbidden(*args, **kwargs):
        pytest.fail('The CLI child tried to open a process for the updater')
    monkeypatch.setattr('pre_vnc.updater.subprocess.Popen', forbidden)
    monkeypatch.setattr('pre_vnc.updater.subprocess.run', forbidden)
    with pytest.raises(DependencyUpdateStarted):
        install_dependencies(tmp_path)


def test_stdlib_parent_runs_noninteractive_setup_in_same_terminal(tmp_path, monkeypatch):
    from pre_vnc.updater import finish_pending_dependency_install
    save_install_state(tmp_path, {'pending':True})
    calls = []
    class Setup:
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def wait(self, timeout):
            assert 450 <= timeout <= 460
            record_dependency_install(tmp_path)
            return 0
    def spawn(command, **options):
        assert '-NonInteractive' in command
        assert command[-3:] == ['-File', str(tmp_path/'setup.ps1'), '-UpdateOnly']
        assert '-Verb' not in command and '-WaitForPid' not in command
        assert 'creationflags' not in options
        assert options['cwd'] == tmp_path and options['stdin'] == subprocess.DEVNULL
        calls.append(command)
        return Setup()
    monkeypatch.setattr('pre_vnc.updater.subprocess.Popen', spawn)
    finish_pending_dependency_install(tmp_path)
    assert len(calls) == 1 and not install_state(tmp_path)['pending']


def test_stdlib_parent_streams_setup_output_before_verification(tmp_path, monkeypatch):
    from pre_vnc.updater import finish_pending_dependency_install
    save_install_state(tmp_path, {'pending': True})
    events = []
    class Setup:
        def __enter__(self): return self
        def __exit__(self, *_): pass
        returncode = 0
        def poll(self):
            record_dependency_install(tmp_path)
            return self.returncode
    def spawn(command, **options):
        assert '-NonInteractive' in command
        assert options['stdin'] == subprocess.DEVNULL
        options['stdout'].write(b'Checking pins\nChecking packages\n')
        options['stdout'].flush()
        assert options['stderr'] == subprocess.STDOUT
        assert 'creationflags' not in options
        return Setup()
    monkeypatch.setattr('pre_vnc.updater.subprocess.Popen', spawn)
    finish_pending_dependency_install(tmp_path, progress=lambda step, label: events.append(label),
                                      output=events.append)
    assert events == ['Installing dependencies (no administrator prompt)', 'Checking pins\n',
                      'Checking packages\n', 'Verifying installed dependencies']


@pytest.mark.skipif(os.name != 'nt', reason='Windows PowerShell dependency handoff')
def test_interactive_dependency_progress_through_real_powershell(tmp_path):
    from pre_vnc.updater import finish_pending_dependency_install

    script = tmp_path / 'setup.ps1'
    script.write_text(
        "param([switch]$UpdateOnly)\nif (!$UpdateOnly) { exit 7 }\n"
        "Write-Host 'Validating test dependencies'\n"
        "[IO.File]::Copy((Join-Path $PSScriptRoot 'verified.json'), "
        "(Join-Path $PSScriptRoot 'config\\update-state.json'), $true)\n",
        encoding='ascii',
    )
    (tmp_path / 'verified.json').write_text(json.dumps({
        'pending': False, 'digest': dependency_digest(tmp_path),
    }), encoding='ascii')
    save_install_state(tmp_path, {'pending': True})
    events = []
    finish_pending_dependency_install(tmp_path, output=lambda line: events.append(line.strip()),
                                      progress=lambda _, label: events.append(label))
    assert events == ['Installing dependencies (no administrator prompt)',
                      'Validating test dependencies', 'Verifying installed dependencies']


def test_handoff_pending_marker_survives_menu_exit(repository):
    publisher, client = repository
    publish(publisher, 'requirements.txt')
    def handoff(root):
        raise DependencyUpdateStarted()
    with pytest.raises(DependencyUpdateStarted):
        update(client, install_components=handoff)
    assert install_state(client)['pending']


def test_digest_tracks_pins_native_sources_and_not_line_endings(tmp_path):
    requirements = tmp_path/'requirements.txt'
    requirements.write_bytes(b'package==1\r\n')
    initial = dependency_digest(tmp_path)
    requirements.write_bytes(b'package==1\n')
    assert dependency_digest(tmp_path) == initial
    requirements.write_bytes(b'package==2\n')
    changed = dependency_digest(tmp_path)
    assert changed != initial
    (tmp_path/'native').mkdir()
    (tmp_path/'native/helper.cs').write_text('// new native dependency')
    assert dependency_digest(tmp_path) != changed


def test_repair_bootstrap_needs_no_application_dependencies(tmp_path, monkeypatch):
    import launch
    save_install_state(tmp_path, {'pending':True})
    calls = []
    def handoff(root):
        calls.append(root)
        raise DependencyUpdateStarted()
    monkeypatch.setattr('pre_vnc.updater.install_dependencies', handoff)
    assert launch.resume_pending_dependency_install(tmp_path)
    assert calls == [tmp_path]
    record_dependency_install(tmp_path)
    assert not launch.resume_pending_dependency_install(tmp_path)


def test_bootstrap_runs_before_heavy_imports():
    # A failed pip update cannot strand the recovery command behind aiohttp.
    source = (Path(__file__).resolve().parents[1]/'launch.py').read_text()
    assert source.index('if resume_pending_dependency_install(PROJECT_ROOT)') < source.index('from aiohttp import web')


def test_real_launcher_repairs_pending_install_without_site_packages(tmp_path):
    root = Path(__file__).resolve().parents[1]
    (tmp_path/'pre_vnc').mkdir()
    for source, destination in [
        (root/'launch.py', tmp_path/'launch.py'),
        (root/'pre_vnc/__init__.py', tmp_path/'pre_vnc/__init__.py'),
        (root/'pre_vnc/updater.py', tmp_path/'pre_vnc/updater.py'),
        (root/'pre_vnc/package_recovery.py', tmp_path/'pre_vnc/package_recovery.py'),
    ]:
        destination.write_bytes(source.read_bytes())
    save_install_state(tmp_path, {'pending':True})
    # -S proves no aiohttp/Crypto installation is needed in the child to
    # signal a retry. Prohibit all subprocess creation in this owned fixture.
    harness = '''import asyncio, runpy, subprocess, sys
def capture(*args, **options):
    raise AssertionError('the child must not open another console')
subprocess.Popen = capture
sys.argv = ['launch.py', '--upgrade']
runpy.run_path('launch.py', run_name='__main__')
'''
    result = subprocess.run([sys.executable, '-S', '-c', harness], cwd=tmp_path,
        text=True, capture_output=True, timeout=20)
    assert result.returncode == 75, result.stderr


def test_menu_restores_terminal_before_dependency_handoff_exits():
    from pre_vnc.terminal import run_menu
    events = iter(['down', 'down', 'enter'])
    restored = []
    class Terminal:
        def __enter__(self): return self
        def __exit__(self, *args): restored.append(True)
        def draw(self, frame): pass
        def discard_input(self): pass
        def read_key(self, timeout): return next(events)
    def handoff(progress, *, output):
        raise DependencyUpdateStarted()
    with pytest.raises(DependencyUpdateStarted):
        run_menu('Remote', lambda:{'phase':'stopped'}, lambda:None, lambda:None,
            update=handoff, terminal_factory=Terminal, interactive=True)
    assert restored == [True]


def test_git_transfer_shows_only_real_counts_from_carriage_return_progress():
    import sys
    from pre_vnc.updater import _git_receiving

    received = []
    command = [sys.executable, '-c',
               "import sys; sys.stderr.write('remote: https://example.test/private\\n'"
               "'Receiving objects:  25% (2/8)\\rReceiving objects:  25% (2/8)\\r'"
               "'Unpacking objects: 100% (8/8), done.\\n')"]
    result = _git_receiving(command, {}, received.append)
    assert result.returncode == 0
    assert received == [(2, 8), (8, 8)]


def test_installer_preflight_blocks_live_worker_without_aiohttp(tmp_path, monkeypatch):
    saved = {'control_port':12345, 'control_token':'disposable-token', 'instance':'test'}
    path = tmp_path/'logs/runtime'
    path.mkdir(parents=True)
    (path/'bridge-state.json').write_text(json.dumps(saved))
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, size): return json.dumps({'instance':'test', 'phase':'running'}).encode()
    class Opener:
        def open(self, request, timeout):
            assert request.full_url == 'http://127.0.0.1:12345/status'
            assert timeout == 2
            return Response()
    monkeypatch.setattr('pre_vnc.updater.urllib.request.build_opener', lambda *args:Opener())
    with pytest.raises(RuntimeError, match='Stop the bridge'):
        assert_bridge_stopped(tmp_path)


@pytest.mark.parametrize('state', [{'phase':'stopping'}, {'phase':'legacy'}])
def test_launcher_does_not_update_during_cleanup_or_legacy_stream(tmp_path, monkeypatch, state):
    import launch
    monkeypatch.setattr(launch, 'control', lambda root:state)
    with pytest.raises(RuntimeError, match='cleanup|older bridge'):
        launch.repository_update(tmp_path)


@pytest.fixture
def shared_repository(tmp_path):
    """The split layout: one repository with mac/ and windows/ folders."""
    origin, publisher, client = (tmp_path/name for name in ('shared.git', 'shared-pub', 'shared-client'))
    origin.mkdir()
    command(origin, 'init', '--bare', '--initial-branch=main')
    publisher.mkdir()
    command(publisher, 'init', '-b', 'main')
    command(publisher, 'config', 'user.name', 'Test')
    command(publisher, 'config', 'user.email', 'test@example.invalid')
    for package in ('mac', 'windows'):
        (publisher/package).mkdir()
        (publisher/package/'app.py').write_text('version = 1\n')
    (publisher/'windows/project.json').write_text(json.dumps({'repository':str(origin),'branch':'main'}))
    (publisher/'.gitignore').write_text('windows/config/\nwindows/logs/\n')
    command(publisher, 'add', '.')
    command(publisher, 'commit', '-m', 'initial')
    command(publisher, 'remote', 'add', 'origin', str(origin))
    command(publisher, 'push', 'origin', 'main')
    command(tmp_path, 'clone', str(origin), str(client))
    record_dependency_install(client/'windows')
    return publisher, client/'windows'


def test_mac_only_commit_is_not_a_windows_update(shared_repository):
    publisher, root = shared_repository
    publish(publisher, 'mac/app.py')
    assert check_updates(root)['behind'] == 0
    assert 'Already' in update(root)
    assert (root.parent/'mac/app.py').read_text() == 'version = 1\n'


def test_menu_check_only_announces_windows_updates_without_changing_refs(shared_repository):
    publisher, root = shared_repository
    original = command(root.parent, 'show-ref')
    fetch_head = root.parent / '.git' / 'FETCH_HEAD'
    assert not fetch_head.exists()
    assert not menu_update_available(root)
    publish(publisher, 'mac/app.py')
    assert not menu_update_available(root)
    publish(publisher, 'windows/app.py')
    assert menu_update_available(root)
    assert command(root.parent, 'show-ref') == original
    assert not fetch_head.exists()
    assert (root / 'app.py').read_text() == 'version = 1\n'


def test_windows_commit_updates_windows_folder(shared_repository):
    publisher, root = shared_repository
    publish(publisher, 'windows/app.py')
    assert check_updates(root)['behind'] == 1
    assert 'Updated' in update(root, install_components=record_dependency_install)
    assert (root/'app.py').read_text() == 'version = 2\n'


def test_windows_dependency_change_in_subfolder_needs_stop(shared_repository):
    publisher, root = shared_repository
    (publisher/'windows/requirements.txt').parent.mkdir(exist_ok=True)
    publish(publisher, 'windows/requirements.txt')
    with pytest.raises(RuntimeError, match='Stop the bridge'):
        update(root, active=True)
