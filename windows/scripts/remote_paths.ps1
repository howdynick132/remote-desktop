# Shared by installation discovery and command registration. Never execute an
# old shim to discover it: some old commands start the tunnel as a side effect.
function Get-RemoteWrapperRoot([string]$Path) {
    if (!$Path -or !(Test-Path -LiteralPath $Path -PathType Leaf)) { return }
    $item = Get-Item -LiteralPath $Path -Force
    if ($item.Length -gt 16384 -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { return }
    $target = $guardRoot = $repairRoot = $null
    $profile = [Environment]::GetFolderPath('UserProfile').Replace('%','%%')
    $flags = '(?:\s+(?:%\*|--start|--status|--foreground))*$'
    foreach ($raw in [IO.File]::ReadAllLines($item.FullName)) {
        $line = $raw.Trim().TrimStart('@')
        $line = $line -ireplace '"%USERPROFILE%\\', ('"' + $profile.Replace('$','$$') + '\')
        if (!$line -or $line -match '^(?:echo off|setlocal(?: DisableDelayedExpansion)?|cd /d "%~dp0"|exit /b %ERRORLEVEL%|exit /b 1|if errorlevel 1 exit /b 1|\))$' -or
            $line -eq 'echo Remote Desktop setup is incomplete. Run setup.cmd in the installed folder.') { continue }
        if ($line -match '^if not exist "(?<root>[A-Z]:\\[^"]+)\\\.venv\\Scripts\\python\.exe" \($') {
            if ($guardRoot) { return }
            $guardRoot = [IO.Path]::GetFullPath($Matches['root'].Replace('%%','%'))
            continue
        }
        if ($line -match '^"%SystemRoot%\\System32\\WindowsPowerShell\\v1\.0\\powershell\.exe" -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "(?<root>[A-Z]:\\[^"]+)\\setup\.ps1" -UpdateOnly$') {
            if ($repairRoot) { return }
            $repairRoot = [IO.Path]::GetFullPath($Matches['root'].Replace('%%','%'))
            continue
        }
        if ($target) { return }
        if ($line -match ('^"(?<root>[A-Z]:\\[^"]+)\\\.venv\\Scripts\\python\.exe"\s+"\k<root>\\launch\.py"' + $flags) -or
            $line -match ('^(?:call\s+)?"(?<root>[A-Z]:\\[^"]+)\\launch\.cmd"' + $flags)) {
            $target = [IO.Path]::GetFullPath($Matches['root'].Replace('%%','%'))
        } elseif ($line -match ('^(?:"%~dp0\.venv\\Scripts\\python\.exe"\s+"%~dp0launch\.py"|(?:call\s+)?"%~dp0launch\.cmd")' + $flags)) {
            $target = $item.DirectoryName
        } else { return }
    }
    if (($guardRoot -and $guardRoot -ne $target) -or ($repairRoot -and ($repairRoot -ne $target -or !$guardRoot))) { return }
    return $target
}

function Get-RemoteSearchDirectories([string[]]$Extra, [string[]]$PathValues, [string[]]$RelativeBases) {
    function Resolve-LocalPath([string]$Directory) {
        # Windows skips malformed PATH entries. Setup must still check the rest.
        try { [IO.Path]::GetFullPath($Directory) }
        catch [ArgumentException], [NotSupportedException], [IO.PathTooLongException] { return }
    }
    $bases = @($RelativeBases | Where-Object { $_ -match '^[a-z]:[\\/]' } | Select-Object -Unique)
    $values = @($Extra) + @($PathValues -split ';')
    $values | ForEach-Object {
        if (!$_) { return }
        $directory = [Environment]::ExpandEnvironmentVariables($_.Trim().Trim('"'))
        if (!$directory -or $directory -match '^[\\/]{2}' -or
            $directory -notmatch '^(?:[a-z]:)?[^:*?"<>|\x00-\x1f]*$') { return }
        if ($directory -match '^[a-z]:[\\/]') {
            Resolve-LocalPath $directory
            return
        }
        # Command Prompt also searches local PATH entries relative to its
        # working directory, which may differ from the installer's own directory.
        if ($directory -match '^(?<drive>[a-z]:)(?<tail>.*)$') {
            $drive = $Matches['drive']
            $tail = $Matches['tail']
            Resolve-LocalPath $directory
            foreach ($base in $bases) {
                if ($base.StartsWith($drive, [StringComparison]::OrdinalIgnoreCase)) {
                    Resolve-LocalPath ([IO.Path]::Combine($base, $tail))
                }
            }
            return
        }
        foreach ($base in $bases) {
            if ($directory -match '^[\\/]') {
                Resolve-LocalPath ([IO.Path]::Combine([IO.Path]::GetPathRoot($base), $directory.Substring(1)))
            } else {
                Resolve-LocalPath ([IO.Path]::Combine($base, $directory))
            }
        }
    } | Select-Object -Unique
}

function Get-RemotePathFirst([string]$Value, [string]$Directory) {
    $other = @($Value -split ';' | Where-Object {
        $_ -and ([Environment]::ExpandEnvironmentVariables($_.Trim().Trim('"')).TrimEnd('\') -ne $Directory.TrimEnd('\'))
    })
    return (@($Directory) + $other) -join ';'
}

function Test-RelocationTask($Task, [string]$Previous) {
    if (!$Task -or !$Previous -or @($Task.Actions).Count -ne 1) { return $false }
    $a = @($Task.Actions)[0]
    if (!$a.WorkingDirectory -or !$a.Execute -or
        $a.WorkingDirectory.TrimEnd('\') -ne $Previous.TrimEnd('\') -or
        $a.Execute.Trim('"') -ne (Join-Path $Previous '.venv\Scripts\pythonw.exe') -or
        $a.Arguments -ne '-m pre_vnc.console_agent' -or
        $Task.Principal.RunLevel -ne 'Limited' -or $Task.Principal.LogonType -ne 'Interactive') { return $false }
    $me = [Security.Principal.WindowsIdentity]::GetCurrent()
    return ($Task.Principal.UserId -in @($me.Name,$me.User.Value))
}

function Get-ConsoleTaskName {
    if (!$env:PREVNC_CONSOLE_TASK) { return 'PreVNC-ConsoleAgent' }
    if ($env:PREVNC_CONSOLE_TASK -notmatch '^PreVNC-ConsoleAgent-[a-zA-Z0-9-]{1,40}$') {
        throw 'Invalid console agent task name.'
    }
    return $env:PREVNC_CONSOLE_TASK
}

function Test-ConsoleTaskOwner($Task, [string]$Root) {
    $actions = @($Task.Actions)
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    return ($actions.Count -eq 1 -and $actions[0].WorkingDirectory -and
        $actions[0].WorkingDirectory.TrimEnd('\') -eq $Root.TrimEnd('\') -and
        $Task.Principal.UserId -in @($identity.Name, $identity.User.Value, $identity.Name.Split([char]'\')[-1]) -and
        $Task.Principal.LogonType -eq 'Interactive' -and $Task.Principal.RunLevel -eq 'Limited')
}

function Get-ConsoleTaskState([string]$Root) {
    try { $task = Get-ScheduledTask -TaskName (Get-ConsoleTaskName) -TaskPath '\' -ErrorAction Stop }
    catch {
        if ($_.CategoryInfo.Category -eq 'ObjectNotFound') { return 'Missing' }
        return 'Unavailable'
    }
    if (!(Test-ConsoleTaskOwner $task $Root)) { return 'Different installation or user' }
    if ($task.State -eq 'Disabled') { return 'Disabled' }
    $action = @($task.Actions)[0]
    if (!$action.Execute -or $action.Execute.Trim('"') -ne (Join-Path $Root '.venv\Scripts\pythonw.exe') -or
        $action.Arguments -ne '-m pre_vnc.console_agent') { return 'Needs repair' }
    return [string]$task.State
}

function Test-NoVncFiles([string]$Root) {
    foreach ($relative in @('core\rfb.js','core\websock.js','vendor\pako\lib\zlib\inflate.js')) {
        if (!(Test-Path -LiteralPath (Join-Path $Root $relative) -PathType Leaf)) { return $false }
    }
    return $true
}
