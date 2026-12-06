# Validate real dependency provisioning in a disposable extracted copy.
# Windows service installation and scheduled-task registration are NOT performed.
param([Parameter(Mandatory)][string]$PackageRoot)
$ErrorActionPreference = 'Stop'
$project = Split-Path $PSScriptRoot -Parent
$resolved = [IO.Path]::GetFullPath($PackageRoot)
$allowedRoot = [IO.Path]::GetFullPath((Join-Path $project '.package-cache')) + '\'
if (!$resolved.StartsWith($allowedRoot, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'This verification is restricted to a disposable extracted package under .package-cache.'
}
. (Join-Path $resolved 'setup.ps1')
$sourceCache = Join-Path $project '.package-cache'
$installerCache = Join-Path $resolved 'vendor\installers'
foreach ($name in @('python-3.12.10-amd64.exe', 'vc_redist.x64.exe', 'cloudflared-windows-amd64.exe')) {
    Copy-Item -LiteralPath (Join-Path $sourceCache $name) -Destination (Join-Path $installerCache $name)
}
$lock = Get-Content -LiteralPath (Join-Path $resolved 'config\setup.lock.json') -Raw | ConvertFrom-Json
foreach ($spec in @($lock.python, $lock.vc_runtime, $lock.cloudflared, $lock.ultravnc)) {
    Get-VerifiedDownload $spec | Out-Null
}
Write-Host 'PASS: actual installer checksums and publisher signatures.'
$python = Find-SetupPython
Invoke-SetupCommand $python @('-m', 'venv', (Join-Path $resolved '.venv'))
$venv = Join-Path $resolved '.venv\Scripts\python.exe'
Invoke-SetupCommand $venv @('-m', 'pip', 'install', '--disable-pip-version-check', '-r', (Join-Path $resolved 'requirements.txt'))
Invoke-SetupCommand $venv @('-m', 'pip', 'check')
Invoke-SetupCommand $venv @('-c', 'import aiohttp; from Crypto.Cipher import DES; print(''PASS: fresh Python dependency imports.'')')
$downloads = Join-Path $resolved 'vendor\downloads'
New-Item -ItemType Directory -Path $downloads -Force | Out-Null
$streamingLock=Get-Content -LiteralPath (Join-Path $resolved 'vendor\streaming.lock.json') -Raw|ConvertFrom-Json
foreach ($entry in @(
    @{Source='sunshine-v2026.914.233613.zip';Prefix='sunshine';Spec=$streamingLock.sunshine},
    @{Source='moonlight-web-v2.10.0.zip';Prefix='moonlight-web';Spec=$streamingLock.moonlight_web}
)) {
    $cacheName=$entry.Prefix+'-'+$entry.Spec.sha256+'.zip'
    Copy-Item -LiteralPath (Join-Path $project ('vendor\downloads\'+$entry.Source)) -Destination (Join-Path $downloads $cacheName)
}
# Skip all scheduled-task operations explicitly; no command-shadowing mocks.
$taskBefore = Export-ScheduledTask -TaskName 'PreVNC-ConsoleAgent'
& (Join-Path $resolved 'scripts\install_streaming.ps1') -Offline -ProvisionOnly
if ((Export-ScheduledTask -TaskName 'PreVNC-ConsoleAgent') -cne $taskBefore) {
    throw 'Host console task changed during dependency provisioning.'
}
$conf = Get-Content -LiteralPath (Join-Path $resolved 'logs\runtime\sunshine.conf') -Raw
if ($conf -match '(?m)^(adapter_name|encoder)\s*=') { throw 'Machine-specific encoder configuration.' }
foreach ($file in @('vendor\sunshine\Sunshine\sunshine.exe', 'vendor\moonlight-web\package\web-server.exe', 'vendor\moonlight-web\package\streamer.exe', 'vendor\display-helper\DisplayBridge.exe', 'vendor\display-helper\DisplayGuardV4.exe', 'logs\runtime\engine-secrets.json')) {
    if (!(Test-Path -LiteralPath (Join-Path $resolved $file))) { throw "Missing provisioned dependency: $file" }
}
New-Item -ItemType Directory -Path (Join-Path $resolved 'vendor\tools') -Force | Out-Null
Copy-Item -LiteralPath (Join-Path $installerCache $lock.cloudflared.file) -Destination (Join-Path $resolved 'vendor\tools\cloudflared.exe')
Invoke-SetupCommand (Join-Path $resolved 'vendor\tools\cloudflared.exe') @('--version')
# A disposable secret permits a read-only preflight against this host's already
# installed UltraVNC service. This does not connect to or reconfigure that service.
$secret = Join-Path $resolved 'config\private.txt'
if(!(Test-Path -LiteralPath $secret)){New-Item -ItemType File -Path $secret | Out-Null}
elseif([IO.File]::ReadAllText($secret) -ne 'gateway_password=disposable-package-verification-only'){throw 'Unexpected test secret file; not replacing it.'}
Set-PrivateFileAcl $secret
[IO.File]::WriteAllText($secret, 'gateway_password=disposable-package-verification-only')
Invoke-SetupCommand $venv @((Join-Path $resolved 'launch.py'), '--check')
Assert-PackageIntegrity
Write-Host 'PASS: extracted package installs fresh Python dependencies, extracts/patches both streaming releases, compiles native helper, generates fresh runtime keys, and passes launcher preflight.'
Write-Host 'No VNC installer, native display helper, capture engine, bridge, or scheduled task was executed.'
