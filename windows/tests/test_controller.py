import os
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]


def test_controller_adapter_and_actual_packet_serializer():
    node = os.environ.get('NODE_BINARY') or shutil.which('node')
    if not node:
        pytest.skip('Node.js required for controller packet regression')
    subprocess.run([node, str(ROOT/'tests/controller_checks.cjs')], check=True, timeout=15)


def test_gamepad_driver_is_part_of_setup_and_dependency_updates():
    from pre_vnc.updater import DEPENDENCY_FILES
    assert 'scripts/install_gamepad.ps1' in DEPENDENCY_FILES
    source = (ROOT/'scripts/install_streaming.ps1').read_text()
    assert 'if(!$ProvisionOnly)' in source
    assert 'install_gamepad.ps1' in source
    assert source.index('install_gamepad.ps1') < source.index('Stop-ScheduledTask')
    source = (ROOT/'scripts/install_gamepad.ps1').read_text()
    assert '/exenoui /qn /norestart' in source
    assert "Get-FileHash" in source and 'Get-AuthenticodeSignature' in source
    assert 'Restart-Computer' not in source
    assert source.index('digest mismatch') < source.index('Start-Process')
    assert source.index('publisher signature verification failed') < source.index('Start-Process')


def test_sunshine_config_migration_preserves_unrelated_runtime(tmp_path):
    from pre_vnc.engines import configure_sunshine
    target = tmp_path/'sunshine.conf'
    unrelated = (b'bitrate = 20000\r\n# custom preference\r\nfps = 60\r\n'
                 b'nvenc_twopass = quarter_res\r\ncredentials_file = keep-this-file\r\n')
    target.write_bytes(unrelated+b'controller = disabled\r\ngamepad = auto\r\ngamepad = ds4\r\n'
                       b'hevc_mode = 3\r\nav1_mode = 2\r\n')
    configure_sunshine(target)
    result = target.read_bytes()
    assert result.startswith(unrelated)
    assert result.count(b'gamepad = ') == 1
    assert b'controller = enabled\r\n' in result
    assert b'gamepad_driver = vigembus\r\n' in result
    assert b'gamepad = x360\r\n' in result
    assert result.count(b'hevc_mode = ') == result.count(b'av1_mode = ') == 1
    assert b'hevc_mode = 1\r\n' in result and b'av1_mode = 1\r\n' in result
    configure_sunshine(target)
    assert target.read_bytes() == result
