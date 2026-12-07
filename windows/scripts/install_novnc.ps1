[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path $PSScriptRoot -Parent
. (Join-Path $PSScriptRoot 'remote_paths.ps1')
$spec = (Get-Content -LiteralPath (Join-Path $projectRoot 'vendor-lock.json') -Raw | ConvertFrom-Json).noVNC
$destination = Join-Path $projectRoot 'vendor\noVNC'
$rfb = Join-Path $destination 'core\rfb.js'
if ((Test-NoVncFiles $destination) -and (Get-FileHash -LiteralPath $rfb).Hash -eq $spec.rfb_js_sha256) { return }
$cache = Join-Path $projectRoot 'vendor\downloads'
New-Item -ItemType Directory -Path $cache -Force | Out-Null
$archive = Join-Path $cache ('novnc-' + $spec.archive_sha256 + '.zip')
if (!(Test-Path -LiteralPath $archive)) {
    Invoke-WebRequest -UseBasicParsing -Uri $spec.source -OutFile "$archive.partial" -TimeoutSec 90
    if ((Get-FileHash -LiteralPath "$archive.partial").Hash -ne $spec.archive_sha256) { throw 'noVNC archive checksum failed. Nothing was installed.' }
    Move-Item -LiteralPath "$archive.partial" -Destination $archive -Force
}
if ((Get-FileHash -LiteralPath $archive).Hash -ne $spec.archive_sha256) { throw 'noVNC archive checksum failed.' }
$staging = Join-Path $cache ('novnc-' + [guid]::NewGuid().ToString('N'))
Expand-Archive -LiteralPath $archive -DestinationPath $staging
$roots = @(Get-ChildItem -LiteralPath $staging -Directory)
if ($roots.Count -ne 1) { throw 'Unexpected noVNC archive layout.' }
$source = $roots[0].FullName
if ((Get-FileHash -LiteralPath (Join-Path $source 'core\rfb.js')).Hash -ne $spec.rfb_js_sha256) { throw 'noVNC runtime checksum failed.' }
if (!(Test-NoVncFiles $source)) { throw 'The verified noVNC archive is incomplete.' }
New-Item -ItemType Directory -Path $destination -Force | Out-Null
Get-ChildItem -LiteralPath $source | Copy-Item -Destination $destination -Recurse -Force
Remove-Item -LiteralPath $staging -Recurse -Force
Write-Output 'Pinned noVNC runtime installed.'
