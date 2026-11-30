[CmdletBinding()]
param([string]$CommandDirectory = '', [switch]$NoPathChange)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path $PSScriptRoot -Parent
if (!$CommandDirectory) { $CommandDirectory = Join-Path $env:LOCALAPPDATA 'RemoteDesktop\bin' }
New-Item -ItemType Directory -Path $CommandDirectory -Force | Out-Null
$commandPath = Join-Path $CommandDirectory 'remote.cmd'
# Direct Python invocation has no extra console/PowerShell startup and forwards
# quoted arguments. Absolute paths work from any current directory, including SSH.
$batchRoot = $projectRoot.Replace('%','%%')
$content = "@echo off`r`nsetlocal DisableDelayedExpansion`r`nif not exist `"$batchRoot\.venv\Scripts\python.exe`" (`r`n  echo Remote Desktop setup is incomplete. Run setup.cmd in the installed folder.`r`n  exit /b 1`r`n)`r`n`"$batchRoot\.venv\Scripts\python.exe`" `"$batchRoot\launch.py`" %*`r`nexit /b %ERRORLEVEL%`r`n"
if (Test-Path -LiteralPath $commandPath) {
    $old = [IO.File]::ReadAllText($commandPath)
    if ($old -notmatch '"[^"\r\n]+\\launch\.(?:py|cmd)"') { throw 'A different remote command already exists at the installation target.' }
}
[IO.File]::WriteAllText($commandPath, $content, [Text.Encoding]::Default)
if (!$NoPathChange) {
    $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
    $entries = @($userPath -split ';' | Where-Object { $_ })
    if ($entries.TrimEnd('\') -notcontains $CommandDirectory.TrimEnd('\')) {
        [Environment]::SetEnvironmentVariable('Path', (($entries + $CommandDirectory) -join ';'), 'User')
    }
    if (($env:Path -split ';').TrimEnd('\') -notcontains $CommandDirectory.TrimEnd('\')) { $env:Path += ";$CommandDirectory" }
}
Write-Output 'The remote command is installed. Open a new terminal/SSH connection to use it from anywhere.'
