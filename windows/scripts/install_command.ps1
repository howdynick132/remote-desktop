[CmdletBinding()]
param([string]$CommandDirectory = '', [switch]$NoPathChange, [string]$PreviousRoot='', [string]$LoginDirectory='', [string]$CallerDirectory='',
      [switch]$RepairRegistered, [string[]]$SearchPath)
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
$commandPath = Join-Path $CommandDirectory 'remote.cmd'
Assert-UnlinkedCommandPath $commandPath
$userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
$machinePath = [Environment]::GetEnvironmentVariable('Path', 'Machine')
if (!$PSBoundParameters.ContainsKey('SearchPath')) { $SearchPath = @($machinePath, $userPath, $env:Path) }
$legacyHome = if ($LoginDirectory) { Join-Path $LoginDirectory 'remotedesktop' }
$relativeBases = @($projectRoot, $PreviousRoot, $LoginDirectory, $legacyHome, $CallerDirectory,
    (Get-Location).ProviderPath, $env:REMOTE_DESKTOP_COMMAND_DIRECTORY)
$directories = @(Get-RemoteSearchDirectories (@($CommandDirectory) + $relativeBases) $SearchPath $relativeBases)
function Get-OwnedWrappers([string[]]$Directories) {
    foreach ($directory in $Directories) {
        foreach ($name in 'remote.cmd','remote.bat') {
            $path = Join-Path $directory $name
            $root = Get-RemoteWrapperRoot $path
            if ($root) {
                Assert-UnlinkedCommandPath $path
                [pscustomobject]@{ Path=$path; Root=$root }
            }
        }
    }
}
$wrappers = @(Get-OwnedWrappers $directories)
if ($RepairRegistered) {
    $primary = @($wrappers | Where-Object Path -eq $commandPath)
    if ($primary.Count -and $primary[0].Root -ne $projectRoot) { return }
    if (!($wrappers | Where-Object Root -eq $projectRoot)) { return }
}
# A recognized wrapper can point to an old checkout or a standalone install.
# Check those directories too because CMD resolves commands in its working directory.
$knownRoots = @($wrappers | ForEach-Object Root)
$extra = @($knownRoots | Where-Object { $_ -notin $directories } | Select-Object -Unique)
if ($extra.Count) {
    $extraDirectories = @(Get-RemoteSearchDirectories $extra $SearchPath $extra | Where-Object { $_ -notin $directories })
    $wrappers += @(Get-OwnedWrappers $extraDirectories)
}
foreach ($name in 'remote.cmd','remote.bat') {
    $localCommand = Join-Path $CommandDirectory $name
    if ((Test-Path -LiteralPath $localCommand) -and $localCommand -notin @($wrappers | ForEach-Object Path)) {
        throw "Unrecognized command at $localCommand. Nothing overwritten."
    }
}
New-Item -ItemType Directory -Path $CommandDirectory -Force | Out-Null
# Direct Python invocation has no extra console/PowerShell startup and forwards
# quoted arguments. Absolute paths work from any current directory, including SSH.
$batchRoot = $projectRoot.Replace('%','%%')
$profileRoot = [Environment]::GetFolderPath('UserProfile').TrimEnd('\')
if ($profileRoot -and $projectRoot.StartsWith(($profileRoot + '\'), [StringComparison]::OrdinalIgnoreCase)) {
    # Avoid encoding the account name into a batch file.
    $batchRoot = '%USERPROFILE%' + $projectRoot.Substring($profileRoot.Length).Replace('%','%%')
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
$newUserPath = Get-RemotePathFirst $userPath $CommandDirectory
function Write-RemoteWrapper([string]$Path) {
    # Replace in place so older terminals with a cached PATH work too.
    $exists = [IO.File]::Exists($Path)
    if ($exists -and [IO.File]::ReadAllText($Path, [Text.Encoding]::Default) -ceq $content) { return }
    $temp = Join-Path ([IO.Path]::GetDirectoryName($Path)) ([Guid]::NewGuid().ToString('N') + '.tmp')
    try {
        [IO.File]::WriteAllText($temp, $content, [Text.Encoding]::Default)
        if ($exists) { [IO.File]::Replace($temp, $Path, ($Path + $backupSuffix)) }
        else { [IO.File]::Move($temp, $Path) }
    } finally {
        if ([IO.File]::Exists($temp)) { [IO.File]::Delete($temp) }
    }
}
Write-RemoteWrapper $commandPath
foreach ($wrapper in $wrappers) {
    if ($wrapper.Path -eq $commandPath) { continue }
    try {
        Write-RemoteWrapper $wrapper.Path
    } catch [UnauthorizedAccessException] {
        if (!$RepairRegistered) { throw }
        # A regular per-user update cannot rewrite a legacy machine-wide alias.
        # The resolution check below still fails if that alias takes precedence.
        Write-Warning "Windows denied permission to repair '$($wrapper.Path)'. Run Setup as an administrator to update this system alias."
    }
}
if (!$NoPathChange) {
    # Machine PATH comes before user PATH at sign-in. Its recognized aliases
    # are now valid entry points as well as the canonical per-user command.
    $savedPath = $env:Path
    try {
        $env:Path = [Environment]::ExpandEnvironmentVariables($machinePath + ';' + $newUserPath)
        $first = Get-Command remote -ErrorAction SilentlyContinue
        Push-Location -LiteralPath $LoginDirectory
        try { $cmdFirst = @(& "$env:SystemRoot\System32\where.exe" remote 2>$null)[0] }
        finally { Pop-Location }
        if (!$first -or $first.CommandType -ne 'Application' -or
            (Get-RemoteWrapperRoot $first.Path) -ne $projectRoot -or
            (Get-RemoteWrapperRoot $cmdFirst) -ne $projectRoot) {
            throw 'Windows resolves remote to another command. Check Get-Command remote -All and where.exe remote, then retry Setup.'
        }
    } finally { $env:Path = $savedPath }
    if ($newUserPath -cne $userPath) { [Environment]::SetEnvironmentVariable('Path', $newUserPath, 'User') }
    $env:Path = Get-RemotePathFirst $env:Path $CommandDirectory
}
if (!$RepairRegistered) {
    Write-Output 'The remote command is installed. Open a new terminal/SSH connection to use it from anywhere.'
}
