from pathlib import Path
import shutil
import subprocess

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "update_now.ps1"


def test_cmd_repair_uses_the_git_bootstrap():
    readme = (SCRIPT.parents[2] / 'README.md').read_text(encoding='utf-8')
    command = next(line for line in readme.splitlines() if 'update_now.ps1).Content' in line)
    assert command.startswith('powershell -NoProfile')
    assert '[scriptblock]::Create' in command
    assert ' | iex' not in command


@pytest.mark.skipif(shutil.which("powershell") is None, reason="Windows PowerShell only")
def test_one_time_command_parses_in_windows_powershell():
    command = ("$e=$null; [void][System.Management.Automation.Language.Parser]::ParseFile("
               f"'{SCRIPT}',[ref]$null,[ref]$e); if($e){{$e|Out-String; exit 1}}")
    assert subprocess.run(["powershell", "-NoProfile", "-Command", command], timeout=20).returncode == 0
