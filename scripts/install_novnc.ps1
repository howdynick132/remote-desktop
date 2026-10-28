[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path $PSScriptRoot -Parent
$spec = (Get-Content -LiteralPath (Join-Path $projectRoot 'vendor-lock.json') -Raw | ConvertFrom-Json).noVNC
$destination = Join-Path $projectRoot 'vendor\noVNC'
$rfb = Join-Path $destination 'core\rfb.js'
if ((Test-Path -LiteralPath $rfb) -and (Get-FileHash -LiteralPath $rfb).Hash -eq $spec.rfb_js_sha256) { return }
$cache = Join-Path $projectRoot 'vendor\downloads'
New-Item -ItemType Directory -Path $cache -Force | Out-Null
$archive = Join-Path $cache 'novnc-v1.6.0.zip'
if (!(Test-Path -LiteralPath $archive)) {
    Invoke-WebRequest -UseBasicParsing -Uri $spec.source -OutFile "$archive.partial"
    if ((Get-FileHash -LiteralPath "$archive.partial").Hash -ne $spec.archive_sha256) { throw 'noVNC archive checksum failed. Nothing was installed.' }
    Move-Item -LiteralPath "$archive.partial" -Destination $archive -Force
}
if ((Get-FileHash -LiteralPath $archive).Hash -ne $spec.archive_sha256) { throw 'noVNC archive checksum failed.' }
$staging = Join-Path $cache ('novnc-' + [guid]::NewGuid().ToString('N'))
Expand-Archive -LiteralPath $archive -DestinationPath $staging
$source = Join-Path $staging 'noVNC-1.6.0'
if ((Get-FileHash -LiteralPath (Join-Path $source 'core\rfb.js')).Hash -ne $spec.rfb_js_sha256) { throw 'noVNC runtime checksum failed.' }
New-Item -ItemType Directory -Path $destination -Force | Out-Null
Get-ChildItem -LiteralPath $source | Copy-Item -Destination $destination -Recurse -Force
Write-Output 'Pinned noVNC runtime installed.'
