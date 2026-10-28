[CmdletBinding()]
param([string]$CommandDirectory = '', [switch]$NoPathChange)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path $PSScriptRoot -Parent
if (!$CommandDirectory) { $CommandDirectory = Join-Path $env:LOCALAPPDATA 'RemoteDesktop\bin' }
New-Item -ItemType Directory -Path $CommandDirectory -Force | Out-Null
$commandPath = Join-Path $CommandDirectory 'remote.cmd'
# Direct Python invocation has no extra console/PowerShell startup and forwards
# quoted arguments. Absolute paths work from any current directory, including SSH.
$content = "@echo off`r`nsetlocal`r`n`"$projectRoot\.venv\Scripts\python.exe`" `"$projectRoot\launch.py`" %*`r`nexit /b %ERRORLEVEL%`r`n"
if (Test-Path -LiteralPath $commandPath) {
    $old = [IO.File]::ReadAllText($commandPath)
    if ($old -notmatch 'launch\.py') { throw 'A different remote command already exists at the installation target.' }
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
