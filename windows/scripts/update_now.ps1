# One-time repair/update for ANY Remote Desktop install: a git clone, a ZIP, a
# copied folder, a very old version, or no install at all. It needs no git and
# no administrator window. It downloads the latest signed release, verifies it,
# replaces the program files, keeps config\ (access key, settings) and the VNC
# password, finishes setup, and starts the bridge. Afterwards use Update in the
# menu; this script is only for installs whose own updater is too old to work.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -Command "iwr -UseBasicParsing https://raw.githubusercontent.com/howdynick132/remote-desktop/main/windows/scripts/update_now.ps1 | iex"
#
# Optional environment variables: RD_ROOT (install folder), RD_NO_START=1,
# RD_NO_SETUP=1, RD_FIND_ROOT_ONLY=1 (print the detected folder and stop),
# REMOTE_DESKTOP_UPDATE_FEED (test feed base URL).
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$feed = $env:REMOTE_DESKTOP_UPDATE_FEED
if ($feed) { $feed = $feed.TrimEnd('/') } else { $feed = 'https://github.com/howdynick132/remote-desktop-updates/releases/latest/download' }
$keyUrl = 'https://raw.githubusercontent.com/howdynick132/remote-desktop/main/windows/config/update-signing-public.pem'
$powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'

function Say([string]$text) { Write-Host ('[remote] ' + $text) }

function Invoke-Program([string]$File, [string[]]$Arguments, [string]$WorkDir = '') {
    # Start-Process does not quote array elements, so quote each one here.
    $quoted = ($Arguments | ForEach-Object { '"' + ([string]$_ -replace '"', '\"') + '"' }) -join ' '
    $info = @{ FilePath = $File; ArgumentList = $quoted; Wait = $true; PassThru = $true; NoNewWindow = $true }
    if ($WorkDir) { $info.WorkingDirectory = $WorkDir }
    $process = Start-Process @info
    return $process.ExitCode
}

function Find-InstallRoot {
    if ($env:RD_ROOT) { return [IO.Path]::GetFullPath($env:RD_ROOT) }
    # The "remote" command records exactly which folder it runs.
    $shim = Join-Path $env:LOCALAPPDATA 'RemoteDesktop\bin\remote.cmd'
    if (Test-Path -LiteralPath $shim) {
        $match = [regex]::Match((Get-Content -LiteralPath $shim -Raw), '"([^"\r\n]+)\\launch\.py"')
        if ($match.Success) {
            $folder = $match.Groups[1].Value.Replace('%USERPROFILE%', $env:USERPROFILE).Replace('%%', '%')
            if (Test-Path -LiteralPath (Join-Path $folder 'launch.py')) { return $folder }
        }
    }
    foreach ($folder in @((Join-Path $env:USERPROFILE 'remotedesktop\windows'), (Join-Path $env:USERPROFILE 'remotedesktop'))) {
        if (Test-Path -LiteralPath (Join-Path $folder 'launch.py')) { return $folder }
    }
    return (Join-Path $env:USERPROFILE 'remotedesktop')
}

function Find-Python([string]$Folder, [string]$Library) {
    $candidates = @((Join-Path $Folder '.venv\Scripts\python.exe'))
    foreach ($name in 'py', 'python') {
        $command = Get-Command $name -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($command -and $command.Source -notmatch 'WindowsApps') { $candidates += $command.Source }
    }
    foreach ($candidate in $candidates) {
        if (!(Test-Path -LiteralPath $candidate)) { continue }
        $extra = if ($candidate -match '\\py\.exe$') { @('-3') } else { @() }
        if ((Invoke-Program $candidate ($extra + @('-c', 'import sys; assert sys.version_info >= (3, 9)'))) -ne 0) { continue }
        if ((Invoke-Program $candidate ($extra + @('-c', 'import Crypto'))) -eq 0) { return [pscustomobject]@{ Path = $candidate; Extra = $extra } }
        Say 'Installing the signature checker (one small package)...'
        if ((Invoke-Program $candidate ($extra + @('-m', 'pip', 'install', '--quiet', '--disable-pip-version-check', '--target', $Library, 'pycryptodome'))) -eq 0) {
            $env:PYTHONPATH = $Library
            return [pscustomobject]@{ Path = $candidate; Extra = $extra }
        }
    }
    throw 'Python 3 was not found. Run setup.cmd from the original folder once, then run this command again.'
}

$root = Find-InstallRoot
if ($env:RD_FIND_ROOT_ONLY) { Write-Output $root; return }
$work = Join-Path $env:TEMP ('remote-update-' + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $work | Out-Null
try {
    Say ('Install folder: ' + $root)
    $zip = Join-Path $work 'RemoteDesktop-update.zip'
    $envelope = Join-Path $work 'update.json'
    Say 'Downloading the latest release...'
    Invoke-WebRequest -UseBasicParsing -Uri ($feed + '/update.json') -OutFile $envelope
    Invoke-WebRequest -UseBasicParsing -Uri ($feed + '/RemoteDesktop-update.zip') -OutFile $zip
    $packageDir = Join-Path $work 'package'
    Expand-Archive -LiteralPath $zip -DestinationPath $packageDir -Force
    $code = Join-Path $packageDir 'RemoteDesktop'
    if (!(Test-Path -LiteralPath (Join-Path $code 'pre_vnc\release_updates.py'))) { throw 'The downloaded package is not a Remote Desktop release.' }

    $found = Find-Python $root (Join-Path $work 'lib')
    $python = $found.Path
    $extra = @($found.Extra)
    $venvPython = Join-Path $root '.venv\Scripts\python.exe'
    if (Test-Path -LiteralPath (Join-Path $root 'launch.py')) {
        if (Test-Path -LiteralPath $venvPython) {
            Say 'Stopping the bridge if it is running...'
            try { Invoke-Program $venvPython @((Join-Path $root 'launch.py'), '--stop') $root | Out-Null } catch { }
        }
    }

    $apply = @('-c', 'import sys; sys.path.insert(0, sys.argv[1]); from pre_vnc.release_updates import cli; cli(sys.argv[2:])',
        $code, '--root', $root, '--package', $zip, '--envelope', $envelope)
    if (!(Test-Path -LiteralPath (Join-Path $root 'config\update-signing-public.pem'))) {
        $key = Join-Path $work 'update-signing-public.pem'
        Invoke-WebRequest -UseBasicParsing -Uri $keyUrl -OutFile $key
        $apply += @('--public-key', $key)
    }
    Say 'Verifying the signature and installing the new program files (your settings and access key are kept)...'
    if ((Invoke-Program $python ($extra + $apply)) -ne 0) { throw 'The release could not be verified or installed. Nothing was changed.' }

    if (!$env:RD_NO_SETUP) {
        $setupOk = $false
        if (Test-Path -LiteralPath $venvPython) {
            Say 'Finishing setup (a Windows Firewall prompt may appear: click Yes)...'
            Invoke-Program $venvPython @((Join-Path $root 'pre_vnc\updater.py'), '--begin-install') $root | Out-Null
            $setupOk = (Invoke-Program $powershell @('-NoLogo', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $root 'setup.ps1'), '-UpdateOnly') $root) -eq 0
        }
        if (!$setupOk) {
            Say 'Running full setup (approve the Windows prompt if one appears)...'
            $env:SETUP_NO_PAUSE = '1'
            $setupExit = Invoke-Program $env:ComSpec @('/c', (Join-Path $root 'setup.cmd')) $root
            if ($setupExit -ne 0) { throw 'Setup did not finish. Read the message above, then run this command again.' }
        }
    }

    $version = (Get-Content -LiteralPath (Join-Path $root 'project.json') -Raw | ConvertFrom-Json).version
    Say ('Remote Desktop ' + $version + ' is installed.')
    if (!$env:RD_NO_START -and (Test-Path -LiteralPath $venvPython)) {
        Say 'Starting...'
        Invoke-Program $venvPython @((Join-Path $root 'launch.py'), '--start') $root | Out-Null
    }
    Say 'Done. From now on just run remote and choose Update.'
}
finally {
    Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
}
