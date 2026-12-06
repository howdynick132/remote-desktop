import json
import os
from pathlib import Path
import subprocess
from unittest.mock import MagicMock

import pytest

from pre_vnc.display import DisplayLease, DisplayError


def fixture_lease(tmp_path, monkeypatch):
    lease = DisplayLease(tmp_path)
    lease.guard_helper.parent.mkdir(parents=True)
    lease.guard_helper.touch()
    lease.session = lambda: {'unlocked': True, 'worker_session': 1, 'session_id': 1}
    original = {'displays': [{'width': 2560, 'height': 1440}]}
    remote = {'displays': [{'width': 1920, 'height': 1080}]}
    lease.snapshot = lambda: original
    commands, guard_commands = [], []

    def command(*args):
        commands.append(args)
        if args[0] == 'apply':
            assert not Path(lease.transaction['expected_file']).exists(), 'Guard armed before apply verification'
            return remote
        return {'restored': True}

    def popen(args, **kwargs):
        guard_commands.append(args)
        Path(args[4]).write_text('armed')
        process = MagicMock()
        process.poll.return_value = None
        return process

    lease.command = command
    monkeypatch.setattr('pre_vnc.display.subprocess.Popen', popen)
    return lease, original, remote, commands, guard_commands


def test_mode_guard_arms_only_verified_remote_mode_and_disarms_before_restore(tmp_path, monkeypatch):
    lease, original, remote, commands, guards = fixture_lease(tmp_path, monkeypatch)
    result = lease.acquire(123)
    state = dict(lease.transaction)
    assert result['actual'] == remote
    assert json.loads(Path(state['snapshot_file']).read_text()) == original
    assert json.loads(Path(state['expected_file']).read_text()) == remote
    assert guards[0][0] == str(lease.guard_helper)
    assert guards[0][-1] == state['expected_file']

    def guard_finishes(**kwargs):
        assert not Path(state['heartbeat']).exists()
        assert not Path(state['expected_file']).exists()

    lease.guard.wait.side_effect = guard_finishes
    lease.release()
    assert commands[-1] == ('restore', state['snapshot_file'])
    assert lease.transaction is None
    assert json.loads(lease.journal.read_text())['phase'] == 'restored'


def test_failed_apply_never_enables_mode_maintenance(tmp_path, monkeypatch):
    lease, _, _, _, _ = fixture_lease(tmp_path, monkeypatch)
    expected_files = []

    def command(*args):
        if args[0] == 'apply':
            expected_files.append(Path(lease.transaction['expected_file']))
            raise DisplayError('Mode unavailable')
        return {'restored': True}

    lease.command = command
    with pytest.raises(DisplayError, match='Mode unavailable'):
        lease.acquire(123)
    assert lease.transaction is None
    assert expected_files and not expected_files[0].exists()


def test_game_profile_keeps_desktop_at_1080_and_only_passes_1440_to_guard(tmp_path, monkeypatch):
    lease, _, remote, commands, _ = fixture_lease(tmp_path, monkeypatch)
    actual = lease.acquire(123, game_width=2560, game_height=1440)
    assert commands[0][-2:] == ('1920', '1080')
    assert actual['actual'] == remote
    expected = json.loads(Path(lease.transaction['expected_file']).read_text())
    assert expected['displays'][0] == {'width': 1920, 'height': 1080}
    assert (expected['gameWidth'], expected['gameHeight']) == (2560, 1440)
    lease.release()


def test_invalid_game_mode_rejected_before_display_access(tmp_path):
    lease = DisplayLease(tmp_path)
    lease.session = lambda: pytest.fail('Display touched for invalid game mode')
    with pytest.raises(DisplayError, match='Invalid fullscreen game resolution'):
        lease.acquire(123, game_width=2560, game_height=0)


def test_missing_mode_guard_fails_before_display_change(tmp_path):
    lease = DisplayLease(tmp_path)
    lease.session = lambda: pytest.fail('Display accessed without guard executable')
    with pytest.raises(DisplayError, match='mode guard is missing'):
        lease.acquire(123)


@pytest.mark.skipif(os.name != 'nt', reason='Windows C# compiler')
def test_native_mode_policy_without_physical_display_writes(tmp_path):
    root = Path(__file__).resolve().parents[1]
    compiler = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
    if not compiler.is_file():
        pytest.skip('.NET Framework compiler unavailable')
    executable = tmp_path / 'DisplayModePolicyTests.exe'
    subprocess.run([str(compiler), '/nologo', '/target:exe', '/main:DisplayModePolicyTests',
                    '/r:System.Web.Extensions.dll', '/out:' + str(executable),
                    str(root / 'native/DisplayBridge.cs'), str(root / 'tests/DisplayModePolicyTests.cs')],
                   capture_output=True, text=True, timeout=30, check=True)
    result = subprocess.run([str(executable)], capture_output=True, text=True, timeout=5, check=True)
    assert 'PASS native display-mode policy' in result.stdout
