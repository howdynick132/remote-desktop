import base64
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


@pytest.mark.skipif(shutil.which("powershell") is None, reason="Windows PowerShell only")
def test_repair_recovers_latest_backup_and_preserves_live_key(tmp_path):
    script = str(SCRIPT).replace("'", "''")
    root = str(tmp_path).replace("'", "''")
    command = rf"""
$ErrorActionPreference = 'Stop'
$ast = [System.Management.Automation.Language.Parser]::ParseFile('{script}', [ref]$null, [ref]$null)
foreach ($node in $ast.FindAll({{ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] }}, $false)) {{
    Invoke-Expression $node.Extent.Text
}}
$temp = '{root}'
foreach ($name in @('remote-repair-old', 'remote-repair-latest', 'remote-repair-empty')) {{
    $folder = New-Item -ItemType Directory -Path (Join-Path $temp "$name\config") -Force
    if ($name -ne 'remote-repair-empty') {{
        [IO.File]::WriteAllText((Join-Path $folder.FullName 'access-key.txt'), $name)
        [IO.File]::WriteAllText((Join-Path $folder.FullName 'streaming.json'), 'fixture settings')
    }}
}}
(Get-Item (Join-Path $temp 'remote-repair-old')).LastWriteTimeUtc = [datetime]::UtcNow.AddMinutes(-2)
(Get-Item (Join-Path $temp 'remote-repair-latest')).LastWriteTimeUtc = [datetime]::UtcNow.AddMinutes(-1)
$latest = Join-Path $temp 'remote-repair-latest\config'
$backup = Find-RepairBackup $temp
if ($backup -ne $latest) {{ throw 'Wrong recovery backup selected' }}
$target = Join-Path $temp 'recovered\config'
Copy-MissingConfig $backup $target
$key = Join-Path $target 'access-key.txt'
if ((Get-FileHash $key).Hash -ne (Get-FileHash (Join-Path $latest 'access-key.txt')).Hash) {{
    throw 'Failed to recover the key from the newest valid backup'
}}
if (!(Test-Path (Join-Path $target 'streaming.json'))) {{ throw 'Missing settings were not recovered' }}
[IO.File]::WriteAllText($key, 'live fixture key')
$before = (Get-FileHash $key).Hash
Copy-MissingConfig $backup $target
if ((Get-FileHash $key).Hash -ne $before) {{ throw 'Repair overwrote the live key' }}
"""
    result = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand",
         base64.b64encode(command.encode("utf-16-le")).decode("ascii")],
        text=True, capture_output=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
