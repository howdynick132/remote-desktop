# Shared by installation discovery and command registration. Never execute an
# old shim to discover it: some old commands start the tunnel as a side effect.
function Get-RemoteWrapperRoot([string]$Path) {
    if (!(Test-Path -LiteralPath $Path -PathType Leaf)) { return }
    $item = Get-Item -LiteralPath $Path -Force
    if ($item.Length -gt 16384 -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { return }
    $target = $null
    foreach ($raw in [IO.File]::ReadAllLines($item.FullName)) {
        $line = $raw.Trim().TrimStart('@')
        $line = $line.Replace('"%USERPROFILE%\remotedesktop\', ('"' + [Environment]::GetFolderPath('UserProfile').Replace('%','%%') + '\remotedesktop\'))
        if (!$line -or $line -match '^(?:echo off|setlocal(?: DisableDelayedExpansion)?|cd /d "%~dp0"|exit /b %ERRORLEVEL%|exit /b 1|\))$' -or
            $line -match '^if not exist "[^"]+\\\.venv\\Scripts\\python\.exe" \($' -or
            $line -eq 'echo Remote Desktop setup is incomplete. Run setup.cmd in the installed folder.') { continue }
        if ($target) { return }
        if ($line -match '^"(?<root>[A-Z]:\\[^"]+)\\\.venv\\Scripts\\python\.exe"\s+"\k<root>\\launch\.py"(?:\s+(?:%\*|--start|--status))*$' -or
            $line -match '^(?:call\s+)?"(?<root>[A-Z]:\\[^"]+)\\launch\.cmd"(?:\s+(?:%\*|--start|--status))*$') {
            $target = [IO.Path]::GetFullPath($Matches['root'].Replace('%%','%'))
        } elseif ($line -match '^(?:"%~dp0\.venv\\Scripts\\python\.exe"\s+"%~dp0launch\.py"|(?:call\s+)?"%~dp0launch\.cmd")(?:\s+(?:%\*|--start|--status))*$') {
            $target = $item.DirectoryName
        } else { return }
    }
    return $target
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
