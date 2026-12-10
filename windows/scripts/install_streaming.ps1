[CmdletBinding()]
param([switch]$Offline, [switch]$ProvisionOnly, [switch]$PreserveLocalState, [switch]$DeferAgent)
$ErrorActionPreference='Stop'
$projectRoot=Split-Path $PSScriptRoot -Parent
$python=Join-Path $projectRoot '.venv\Scripts\python.exe'
$activeEngines=Get-CimInstance Win32_Process -OperationTimeoutSec 12 | Where-Object {
    $_.Name -in @('sunshine.exe','sunshine-cursor-excluded.exe','web-server.exe','streamer.exe') -and
    $_.ExecutablePath -and $_.ExecutablePath.StartsWith(($projectRoot.TrimEnd('\') + '\'),[StringComparison]::OrdinalIgnoreCase)
}
if($activeEngines) {throw 'Stop remote gaming before rebuilding its running engine files.'}
if(!$ProvisionOnly) {
    & "$PSScriptRoot\install_gamepad.ps1" -Offline:$Offline
    if(!$? -or $LASTEXITCODE -ne 0){throw 'Controller driver setup did not complete.'}
}
$existingAgent=$null
if(!$ProvisionOnly -and !$DeferAgent) {$existingAgent=Get-ScheduledTask -TaskName 'PreVNC-ConsoleAgent' -ErrorAction SilentlyContinue}
if($existingAgent) {
    Stop-ScheduledTask -TaskName 'PreVNC-ConsoleAgent'
    $agentDeadline=(Get-Date).AddSeconds(15)
    do {Start-Sleep -Milliseconds 200} while ((Get-ScheduledTask -TaskName 'PreVNC-ConsoleAgent').State -ne 'Ready' -and (Get-Date) -lt $agentDeadline)
}
$manifest=Get-Content -LiteralPath (Join-Path $projectRoot 'vendor\streaming.lock.json') -Raw | ConvertFrom-Json
$downloads=Join-Path $projectRoot 'vendor\downloads'
New-Item -ItemType Directory -Path $downloads -Force | Out-Null
foreach($entry in @(
    @{Spec=$manifest.sunshine; Archive=('sunshine-' + $manifest.sunshine.sha256 + '.zip'); Destination='vendor\sunshine'},
    @{Spec=$manifest.moonlight_web; Archive=('moonlight-web-' + $manifest.moonlight_web.sha256 + '.zip'); Destination='vendor\moonlight-web'}
)) {
    $archive=Join-Path $downloads $entry.Archive
    if (!(Test-Path -LiteralPath $archive -PathType Leaf) -or
        (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $entry.Spec.sha256) {
        if ($Offline) { throw 'The pinned offline archive is missing or damaged.' }
        $partial = "$archive.$([guid]::NewGuid().ToString('N')).partial"
        try {
            Invoke-WebRequest -UseBasicParsing -Uri $entry.Spec.url -OutFile $partial -TimeoutSec 90
            if ((Get-FileHash -LiteralPath $partial -Algorithm SHA256).Hash -ne $entry.Spec.sha256) {
                throw 'Streaming archive checksum failed. Nothing from this download was executed.'
            }
            if ([IO.File]::Exists($archive)) { [IO.File]::Replace($partial,$archive,[NullString]::Value) }
            else { [IO.File]::Move($partial,$archive) }
        }
        finally { if ([IO.File]::Exists($partial)) { [IO.File]::Delete($partial) } }
    }
    if((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $entry.Spec.sha256) {
        throw "Release digest mismatch: $archive. Nothing from this archive will be run."
    }
    Expand-Archive -LiteralPath $archive -DestinationPath (Join-Path $projectRoot $entry.Destination) -Force
}
if ($manifest.sunshine.cursor_excluded_url -or $manifest.sunshine.cursor_excluded_sha256 -or
    $manifest.sunshine.cursor_excluded_archive_sha256) {
    $expected = $manifest.sunshine.cursor_excluded_sha256
    $archiveHash = $manifest.sunshine.cursor_excluded_archive_sha256
    if (!$manifest.sunshine.cursor_excluded_url -or $expected -notmatch '^[0-9A-Fa-f]{64}$' -or
        $archiveHash -notmatch '^[0-9A-Fa-f]{64}$') {
        throw 'The cursor-excluded capture pin is incomplete.'
    }
    $target = Join-Path $projectRoot 'vendor\sunshine\Sunshine\sunshine-cursor-excluded.exe'
    if (!(Test-Path -LiteralPath $target -PathType Leaf) -or
        (Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash -ne $expected) {
        $cached = Join-Path $downloads "sunshine-cursor-excluded-$archiveHash.zip"
        if (!(Test-Path -LiteralPath $cached -PathType Leaf) -or
            (Get-FileHash -LiteralPath $cached -Algorithm SHA256).Hash -ne $archiveHash) {
            if ($Offline) { throw 'The pinned offline cursor-excluded archive is missing or damaged.' }
            $partial = "$cached.$([guid]::NewGuid().ToString('N')).partial"
            try {
                Invoke-WebRequest -UseBasicParsing -Uri $manifest.sunshine.cursor_excluded_url -OutFile $partial -TimeoutSec 180
                if ((Get-FileHash -LiteralPath $partial -Algorithm SHA256).Hash -ne $archiveHash) {
                    throw 'Cursor-excluded capture archive checksum failed.'
                }
                if ([IO.File]::Exists($cached)) { [IO.File]::Replace($partial, $cached, [NullString]::Value) }
                else { [IO.File]::Move($partial, $cached) }
            }
            finally { if ([IO.File]::Exists($partial)) { [IO.File]::Delete($partial) } }
        }
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $archive = [IO.Compression.ZipFile]::OpenRead($cached)
        $partial = "$target.$([guid]::NewGuid().ToString('N')).partial"
        try {
            $entry = $archive.GetEntry('sunshine-cursor-excluded.exe')
            if ($archive.Entries.Count -ne 1 -or !$entry -or $entry.Length -gt 512MB) {
                throw 'The cursor-excluded archive did not contain its expected executable.'
            }
            [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $partial)
            if ((Get-FileHash -LiteralPath $partial -Algorithm SHA256).Hash -ne $expected) {
                throw 'Cursor-excluded capture binary checksum failed after extraction.'
            }
            if ([IO.File]::Exists($target)) { [IO.File]::Replace($partial, $target, [NullString]::Value) }
            else { [IO.File]::Move($partial, $target) }
        }
        finally {
            $archive.Dispose()
            if ([IO.File]::Exists($partial)) { [IO.File]::Delete($partial) }
        }
    }
}
& "$PSScriptRoot\build_display_helper.ps1"
& $python "$PSScriptRoot\patch_moonlight.py"
if($LASTEXITCODE -ne 0) {throw 'Pinned browser patch failed.'}
$runtime=Join-Path $projectRoot 'logs\runtime'
$hadRuntime=Test-Path -LiteralPath $runtime
New-Item -ItemType Directory -Path $runtime -Force | Out-Null
if(!$PreserveLocalState -or !$hadRuntime) {
    $account=[System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    & icacls.exe $runtime /inheritance:r /grant:r "${account}:(OI)(CI)F" '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-18:(OI)(CI)F' | Out-Null
    if($LASTEXITCODE -ne 0) {throw 'Could not protect private runtime credentials.'}
}
$prepareArguments = @()
if ($PreserveLocalState) { $prepareArguments += '--preserve-local-state' }
& $python "$PSScriptRoot\prepare_streaming.py" @prepareArguments
if($LASTEXITCODE -ne 0) {throw 'Runtime provisioning failed.'}
if(!$ProvisionOnly -and !$DeferAgent) {
    if($PreserveLocalState -and $existingAgent) {Start-ScheduledTask -TaskName 'PreVNC-ConsoleAgent'}
    else {& "$PSScriptRoot\install_console_agent.ps1"}
}
else {Write-Output 'No console task was registered, stopped or started during streaming provisioning.'}
Write-Output 'Gaming engine installed. The bridge launcher prepares the unlocked desktop and keeps it ready until stopped or the daily cutoff.'
Write-Output 'Direct WebRTC may require the optional narrow UDP firewall rule. WSS video fallback is available without it.'
