[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$vendor = Join-Path $root 'vendor'
$target = Join-Path $vendor 'noVNC'
$version = 'v1.6.0'
$url = "https://github.com/novnc/noVNC/archive/refs/tags/$version.zip"
$archive = Join-Path $env:TEMP "noVNC-$version.zip"
$expectedRfbHash = '563A8C8469DFB55D1DEEE05262A311637D0E6FE8F65AE34C8222EE22E34E8A93'

New-Item -ItemType Directory -Force -Path $vendor | Out-Null
if (Test-Path -LiteralPath $target) { Remove-Item -LiteralPath $target -Recurse -Force }
Invoke-WebRequest -Uri $url -OutFile $archive
Expand-Archive -LiteralPath $archive -DestinationPath $vendor -Force
Move-Item -LiteralPath (Join-Path $vendor "noVNC-$($version.TrimStart('v'))") -Destination $target
Remove-Item -LiteralPath $archive -Force
$actualRfbHash = (Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $target 'core\rfb.js')).Hash
if ($actualRfbHash -ne $expectedRfbHash) { throw "noVNC integrity check failed: $actualRfbHash" }
Write-Host "Vendored noVNC $version at $target"
