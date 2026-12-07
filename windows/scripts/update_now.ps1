# Git repair for Windows PowerShell 5.1. RD_ROOT can select a checkout;
# RD_NO_START=1 leaves the bridge stopped after installing.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$env:GIT_TERMINAL_PROMPT = '0'
$env:GCM_INTERACTIVE = 'never'
$env:SETUP_NO_PAUSE = '1'
$repository = 'https://github.com/howdynick132/remote-desktop.git'
$powershell = Join-Path $PSHOME 'powershell.exe'
$cmd = Join-Path $env:SystemRoot 'System32\cmd.exe'
$taskkill = Join-Path $env:SystemRoot 'System32\taskkill.exe'

function Quote-NativeArgument([string]$Value) {
    # Windows processes take one command line with backslash and quote escaping.
    '"' + ($Value -replace '(\\*)"', '$1$1\"' -replace '(\\+)$', '$1$1') + '"'
}

function Invoke-Native([string]$File, [string[]]$Arguments, [int]$Seconds, [switch]$Capture, [switch]$AllowFailure) {
    $info = New-Object Diagnostics.ProcessStartInfo
    $info.FileName = $File
    $info.WorkingDirectory = $root
    $info.UseShellExecute = $false
    $info.Arguments = if ($File -eq $cmd) { '/d /c setup.cmd' } else {
        ($Arguments | ForEach-Object { Quote-NativeArgument $_ }) -join ' '
    }
    if ($Capture) {
        $info.RedirectStandardOutput = $true
        $info.RedirectStandardError = $true
        $info.StandardOutputEncoding = [Text.Encoding]::UTF8
    }
    $process = [Diagnostics.Process]::Start($info)
    try {
        if ($Capture) {
            $stdout = $process.StandardOutput.ReadToEndAsync()
            $stderr = $process.StandardError.ReadToEndAsync()
        }
        if (!$process.WaitForExit($Seconds * 1000)) {
            & $taskkill /PID $process.Id /T /F | Out-Null
            throw "$([IO.Path]::GetFileName($File)) timed out."
        }
        if ($process.ExitCode -ne 0) {
            if (!$AllowFailure) {
                $operation = if ($File -eq $git) { ' ' + $Arguments[4] } else { '' }
                throw "$([IO.Path]::GetFileName($File))$operation failed (exit $($process.ExitCode))."
            }
        }
        elseif ($Capture -and $stdout.Wait(3000) -and $stderr.Wait(3000)) { $stdout.Result }
    }
    finally { $process.Dispose() }
}

function Invoke-Git([string[]]$Arguments, [switch]$AllowFailure) {
    $result = Invoke-Native $git (@('-c', 'safe.directory=*', '-C', $root) + $Arguments) 90 -Capture -AllowFailure:$AllowFailure
    if ($result) { $result.Trim() }
}

function Find-Git {
    $command = Get-Command git.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($command) { return $command.Source }
    foreach ($base in @($env:ProgramW6432, $env:ProgramFiles, ${env:ProgramFiles(x86)}, $env:LOCALAPPDATA)) {
        if (!$base) { continue }
        foreach ($relative in @('Git\cmd\git.exe', 'Programs\Git\cmd\git.exe')) {
            $candidate = Join-Path $base $relative
            if (Test-Path -LiteralPath $candidate -PathType Leaf) { return $candidate }
        }
    }
    throw 'Git for Windows is required for this repair. Install it and run the command again.'
}

function Get-AppRoot([string]$Folder) {
    $nested = Join-Path $Folder 'windows'
    if (Test-Path -LiteralPath (Join-Path $nested 'launch.py') -PathType Leaf) {
        # An already converted pre-split copy may have left its settings at the top level.
        if (!(Test-Path -LiteralPath (Join-Path $nested 'config\access-key.txt') -PathType Leaf) -and
            (Test-Path -LiteralPath (Join-Path $Folder 'config\access-key.txt') -PathType Leaf)) { return $Folder }
        return $nested
    }
    return $Folder
}

function Get-CheckoutRoot([string]$Folder) {
    $path = [IO.Path]::GetFullPath($Folder).TrimEnd('\')
    if ((Split-Path -Leaf $path) -ieq 'windows') { return (Split-Path -Parent $path) }
    return $path
}

function Test-RepairRoot([string]$Folder) {
    $app = Get-AppRoot $Folder
    $metadata = Join-Path $app 'project.json'
    if (!(Test-Path -LiteralPath (Join-Path $app 'launch.py') -PathType Leaf) -or
        !(Test-Path -LiteralPath $metadata -PathType Leaf)) { return $false }
    try {
        $project = Get-Content -LiteralPath $metadata -Raw | ConvertFrom-Json
        return ($project.name -eq 'Remote Desktop' -and (!$project.repository -or $project.repository -eq $repository))
    }
    catch { return $false }
}

function Find-RepairRoot {
    if ($env:RD_ROOT) { return (Get-CheckoutRoot $env:RD_ROOT) }
    $default = Join-Path $env:USERPROFILE 'remotedesktop'
    if ((Get-Location).Provider.Name -eq 'FileSystem') {
        $current = Get-CheckoutRoot (Get-Location).ProviderPath
        if (Test-RepairRoot $current) { return $current }
    }
    $candidates = @($default)
    $shimDirectory = Join-Path $env:LOCALAPPDATA 'RemoteDesktop\bin'
    foreach ($directory in @($shimDirectory, $env:USERPROFILE)) {
        foreach ($name in @('remote.cmd', 'remote.bat')) {
            $shim = Join-Path $directory $name
            if (!(Test-Path -LiteralPath $shim -PathType Leaf)) { continue }
            $match = [regex]::Match((Get-Content -LiteralPath $shim -Raw), '"([^"\r\n]+)\\launch\.(?:py|cmd)"', 'IgnoreCase')
            if ($match.Success) {
                $target = [Environment]::ExpandEnvironmentVariables($match.Groups[1].Value.Replace('%%', '%'))
                if ($target -match '^[a-z]:\\' -and (Test-Path -LiteralPath (Join-Path $target 'launch.py') -PathType Leaf)) {
                    $candidates += Get-CheckoutRoot $target
                }
            }
        }
    }
    $roots = @($candidates | Select-Object -Unique | Where-Object { Test-RepairRoot $_ })
    if ($roots.Count -gt 1) { throw 'Multiple Remote Desktop folders found. Run repair from the intended folder or set RD_ROOT to its path.' }
    if ($roots.Count -eq 1) { return $roots[0] }
    return $default
}

function Stop-Install([string]$App) {
    $python = Join-Path $App '.venv\Scripts\python.exe'
    $launch = Join-Path $App 'launch.py'
    if ((Test-Path -LiteralPath (Join-Path $App '.venv\pyvenv.cfg') -PathType Leaf) -and
        (Test-Path -LiteralPath $python -PathType Leaf) -and (Test-Path -LiteralPath $launch -PathType Leaf)) {
        Invoke-Native $python @($launch, '--stop') 205 -Capture -AllowFailure | Out-Null
    }
    $task = Get-ScheduledTask -TaskName 'PreVNC-ConsoleAgent' -TaskPath '\' -ErrorAction SilentlyContinue
    if ($task -and $task.State -in @('Running', 'Queued') -and ($task.Actions | Where-Object {
        $_.WorkingDirectory -and $_.WorkingDirectory.TrimEnd('\') -eq $App
    })) {
        Stop-ScheduledTask -InputObject $task
        $deadline = (Get-Date).AddSeconds(12)
        while ((Get-ScheduledTask -TaskName $task.TaskName -TaskPath $task.TaskPath).State -in @('Running', 'Queued')) {
            if ((Get-Date) -ge $deadline) { throw 'The console task did not stop.' }
            Start-Sleep -Milliseconds 200
        }
    }
    $escaped = [regex]::Escape($launch)
    $prefix = $App.TrimEnd('\') + '\'
    $workers = Get-CimInstance Win32_Process -OperationTimeoutSec 12 | Where-Object {
        ($_.Name -in @('python.exe', 'pythonw.exe') -and $_.CommandLine -match "$escaped(?=[\s""]|$).*(--worker|--foreground)") -or
        ($_.ExecutablePath -and $_.ExecutablePath.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase) -and
         $_.Name -in @('sunshine.exe', 'web-server.exe', 'streamer.exe', 'cloudflared.exe'))
    }
    foreach ($worker in $workers) { Stop-Process -Id $worker.ProcessId -Force -ErrorAction SilentlyContinue }
}

function Copy-MissingConfig([string]$Source, [string]$Destination, [string[]]$Tracked = @()) {
    if (!(Test-Path -LiteralPath $Source -PathType Container)) { return }
    foreach ($file in (Get-ChildItem -LiteralPath $Source -File -Force -Recurse)) {
        if ($file.Attributes -band [IO.FileAttributes]::ReparsePoint) { continue }
        $relative = $file.FullName.Substring($Source.Length + 1)
        if ($Tracked -contains ('windows/config/' + $relative.Replace('\', '/'))) { continue }
        $destinationPath = Join-Path $Destination $relative
        if (Test-Path -LiteralPath $destinationPath) { continue }
        [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($destinationPath)) | Out-Null
        try { [IO.File]::Copy($file.FullName, $destinationPath) }
        catch [IO.IOException] { if (!(Test-Path -LiteralPath $destinationPath -PathType Leaf)) { throw } }
    }
}

function Find-RepairBackup([string]$TemporaryDirectory) {
    foreach ($folder in (Get-ChildItem -LiteralPath $TemporaryDirectory -Directory -Filter 'remote-repair-*' |
        Sort-Object LastWriteTimeUtc -Descending)) {
        if ($folder.Attributes -band [IO.FileAttributes]::ReparsePoint) { continue }
        $config = Get-Item -LiteralPath (Join-Path $folder.FullName 'config') -ErrorAction SilentlyContinue
        if (!$config -or !$config.PSIsContainer -or ($config.Attributes -band [IO.FileAttributes]::ReparsePoint)) { continue }
        $key = Get-Item -LiteralPath (Join-Path $config.FullName 'access-key.txt') -ErrorAction SilentlyContinue
        if ($key -and !$key.PSIsContainer -and !($key.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            return $config.FullName
        }
    }
}

$git = Find-Git
$root = Find-RepairRoot
if ($root -notmatch '^[a-z]:\\.+') { throw 'Select a Remote Desktop folder below the drive root.' }
$app = Get-AppRoot $root
$work = Join-Path $env:TEMP ('remote-repair-' + [Guid]::NewGuid().ToString('N'))
$backup = Join-Path $work 'config'
[IO.Directory]::CreateDirectory($root) | Out-Null
[IO.Directory]::CreateDirectory($work) | Out-Null
$finished = $false
try {
    Write-Host '[remote] Stopping the bridge and backing up settings...'
    Stop-Install $app
    $source = Join-Path $app 'config'
    Copy-MissingConfig $source $backup
    if (!(Test-Path -LiteralPath (Join-Path $backup 'access-key.txt') -PathType Leaf)) {
        $previousBackup = Find-RepairBackup $env:TEMP
        if ($previousBackup) {
            Write-Host '[remote] Recovering missing settings from the latest repair backup...'
            Copy-MissingConfig $previousBackup $backup
        }
    }

    $top = Invoke-Git @('rev-parse', '--show-toplevel') -AllowFailure
    $origin = if ($top -and [IO.Path]::GetFullPath($top).TrimEnd('\') -eq $root) {
        Invoke-Git @('remote', 'get-url', 'origin') -AllowFailure
    }
    if (!$origin -or $origin -notmatch '^(https://github\.com/|git@github\.com:|ssh://git@github\.com/)howdynick132/remote-desktop(?:\.git)?/?$') {
        Write-Host '[remote] Re-cloning the Git repository...'
        $stage = Join-Path $root ('.rd-reclone-' + [Guid]::NewGuid().ToString('N'))
        Invoke-Git @('clone', '--no-checkout', '--branch', 'main', '--', $repository, $stage) | Out-Null
        $metadata = Join-Path $root '.git'
        if (Test-Path -LiteralPath $metadata) {
            Rename-Item -LiteralPath $metadata -NewName ('.git.before-repair-' + [Guid]::NewGuid().ToString('N'))
        }
        Move-Item -LiteralPath (Join-Path $stage '.git') -Destination $metadata
        Remove-Item -LiteralPath $stage
    }

    $top = Invoke-Git @('rev-parse', '--show-toplevel')
    if (!$top -or [IO.Path]::GetFullPath($top).TrimEnd('\') -ne $root) {
        throw 'Git reported a different checkout root. Repair stopped before changing tracked files.'
    }
    Write-Host '[remote] Updating to GitHub main...'
    Invoke-Git @('fetch', 'origin', '+refs/heads/main:refs/remotes/origin/main') | Out-Null
    Invoke-Git @('reset', '--hard', 'origin/main') | Out-Null
    $app = Join-Path $root 'windows'
    $tracked = @((Invoke-Git @('ls-files', '--', 'windows/config/')) -split "\r?\n")
    Copy-MissingConfig $backup (Join-Path $app 'config') $tracked
    $manifest = Join-Path $app 'package-manifest.json'
    if (Test-Path -LiteralPath $manifest -PathType Leaf) {
        Move-Item -LiteralPath $manifest -Destination (Join-Path $work 'package-manifest.json')
    }
    $python = Join-Path $app '.venv\Scripts\python.exe'
    if ($env:RD_NO_START -eq '1' -or (Test-Path -LiteralPath (Join-Path $app '.venv')) -or
        (Test-Path -LiteralPath (Join-Path $app 'config\access-key.txt') -PathType Leaf)) {
        Invoke-Native $powershell @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $app 'setup.ps1'), '-UpdateOnly', '-RepairStreaming') 360
    }
    else {
        # cmd /c uses its own quoting rules. The command is relative to $root,
        # so the argument has no embedded path to quote or expand.
        Invoke-Native $cmd @('/d', '/c', 'setup.cmd') 900
    }
    $version = (Get-Content -LiteralPath (Join-Path $app 'project.json') -Raw | ConvertFrom-Json).version
    if ($env:RD_NO_START -ne '1') {
        $installer = Join-Path $app 'scripts\install_command.ps1'
        Invoke-Native $powershell @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $installer) 30
        try { Invoke-Native $python @((Join-Path $app 'launch.py'), '--start') 205 }
        catch { throw "Remote Desktop $version was installed, but the bridge failed to start. $($_.Exception.Message)" }
    }
    Write-Host "[remote] Remote Desktop $version is installed from GitHub main."
    $finished = $true
}
finally {
    if ($finished) { Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue }
    else { Write-Host "[remote] Repair did not finish. Settings backup directory: $work" }
}
