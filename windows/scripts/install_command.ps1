[CmdletBinding()]
param([string]$CommandDirectory = '', [switch]$NoPathChange, [string]$PreviousRoot='', [string]$LoginDirectory='')
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path $PSScriptRoot -Parent
. (Join-Path $PSScriptRoot 'remote_paths.ps1')
if (!$CommandDirectory) { $CommandDirectory = Join-Path $env:LOCALAPPDATA 'RemoteDesktop\bin' }
$CommandDirectory = [IO.Path]::GetFullPath($CommandDirectory)
if (!$LoginDirectory -and !$NoPathChange) { $LoginDirectory=[Environment]::GetFolderPath('UserProfile') }
function Assert-UnlinkedCommandPath([string]$Value) {
    for ($p=$Value; $p; $p=[IO.Path]::GetDirectoryName($p)) {
        $entry = Get-Item -LiteralPath $p -Force -ErrorAction SilentlyContinue
        if ($entry -and ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Refusing to register remote through a linked command path.'
        }
    }
}
Assert-UnlinkedCommandPath $CommandDirectory
New-Item -ItemType Directory -Path $CommandDirectory -Force | Out-Null
$commandPath = Join-Path $CommandDirectory 'remote.cmd'
Assert-UnlinkedCommandPath $commandPath
# Direct Python invocation has no extra console/PowerShell startup and forwards
# quoted arguments. Absolute paths work from any current directory, including SSH.
$batchRoot = $projectRoot.Replace('%','%%')
if ($projectRoot -eq (Join-Path ([Environment]::GetFolderPath('UserProfile')) 'remotedesktop')) {
    # Keep the batch file ASCII even when the account name is not.
    $batchRoot = '%USERPROFILE%\remotedesktop'
}
$content = @"
@echo off
setlocal DisableDelayedExpansion
if not exist "$batchRoot\.venv\Scripts\python.exe" (
  "%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$batchRoot\setup.ps1" -UpdateOnly
  if errorlevel 1 exit /b 1
)
"$batchRoot\.venv\Scripts\python.exe" "$batchRoot\launch.py" %*
exit /b %ERRORLEVEL%
"@ -replace "`r?`n", "`r`n"
$content += "`r`n"
$backupSuffix = '.before-setup-' + [Guid]::NewGuid().ToString('N') + '.bak'
$exists = Test-Path -LiteralPath $commandPath
if ($exists -and !(Get-RemoteWrapperRoot $commandPath)) {
    throw "Unrecognized command at $commandPath. Nothing overwritten."
}
# CMD prefers .bat to .cmd under the default PATHEXT. Only retire a known
# launcher in the dedicated bin; never remove unrelated programs from PATH.
$legacyBat = Join-Path $CommandDirectory 'remote.bat'
Assert-UnlinkedCommandPath $legacyBat
$retireBat = Test-Path -LiteralPath $legacyBat
if ($retireBat -and !(Get-RemoteWrapperRoot $legacyBat)) {
    throw "Unrecognized command at $legacyBat. Nothing overwritten."
}
$userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
$newUserPath = Get-RemotePathFirst $userPath $CommandDirectory
# Replace as a unit so a failed write never leaves a half-written command.
$temp = Join-Path $CommandDirectory ([Guid]::NewGuid().ToString('N') + '.tmp')
try {
    [IO.File]::WriteAllText($temp, $content, [Text.Encoding]::Default)
    if ($exists) {
        if ([IO.File]::ReadAllText($commandPath,[Text.Encoding]::Default) -cne $content) {
            [IO.File]::Replace($temp, $commandPath, ($commandPath + $backupSuffix))
        }
    } else { [IO.File]::Move($temp, $commandPath) }
    if ($retireBat) { [IO.File]::Move($legacyBat, ($legacyBat + $backupSuffix)) }
    # cmd.exe searches its current directory before PATH. In the old install
    # itself a local wrapper can therefore still force --start or --status.
    foreach ($root in @($projectRoot,$PreviousRoot,$LoginDirectory) | Where-Object {$_ -and $_ -ne $CommandDirectory} | Select-Object -Unique) {
        foreach ($name in 'remote.cmd','remote.bat') {
            $localWrapper = Join-Path $root $name
            $oldTarget = Get-RemoteWrapperRoot $localWrapper
            if ($oldTarget -and $oldTarget -in @($projectRoot,$PreviousRoot)) {
                Assert-UnlinkedCommandPath $localWrapper
                [IO.File]::Move($localWrapper, ($localWrapper + $backupSuffix))
            }
        }
    }
} finally { if ([IO.File]::Exists($temp)) { [IO.File]::Delete($temp) } }
if (!$NoPathChange) {
    # Verify the actual winner with a fresh sign-in's machine + user ordering,
    # not just the current process PATH. Never overwrite a conflicting tool.
    $savedPath = $env:Path
    try {
        $env:Path = [Environment]::ExpandEnvironmentVariables([Environment]::GetEnvironmentVariable('Path','Machine') + ';' + $newUserPath)
        $first = Get-Command remote -ErrorAction SilentlyContinue
        Push-Location -LiteralPath $LoginDirectory
        try { $cmdFirst = @(& "$env:SystemRoot\System32\where.exe" remote 2>$null)[0] }
        finally { Pop-Location }
        if (!$first -or $first.CommandType -ne 'Application' -or $first.Path -ne $commandPath -or $cmdFirst -ne $commandPath) {
            throw "remote did not resolve to '$commandPath'. Check Get-Command remote -All for a shadowing command, then retry setup."
        }
    } finally { $env:Path = $savedPath }
    if ($newUserPath -cne $userPath) { [Environment]::SetEnvironmentVariable('Path', $newUserPath, 'User') }
    $env:Path = Get-RemotePathFirst $env:Path $CommandDirectory
}
Write-Output 'The remote command is installed. Open a new terminal/SSH connection to use it from anywhere.'
