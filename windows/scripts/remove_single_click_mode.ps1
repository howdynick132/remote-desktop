[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$iniPath = Join-Path $env:ProgramData 'UltraVNC\ultravnc.ini'
if (-not (Test-Path -LiteralPath $iniPath -PathType Leaf)) {
    throw "UltraVNC configuration was not found at $iniPath"
}

$lines = Get-Content -LiteralPath $iniPath
$found = $false
$updated = foreach ($line in $lines) {
    if ($line -match '^\s*service_commandline\s*=') {
        $found = $true
        'service_commandline='
    }
    else {
        $line
    }
}
if (-not $found) {
    throw 'UltraVNC configuration is missing service_commandline.'
}

$temporaryPath = "$iniPath.pre-vnc.tmp"
[IO.File]::WriteAllLines($temporaryPath, $updated, [Text.UTF8Encoding]::new($false))
[IO.File]::Copy($temporaryPath, $iniPath, $true)
Remove-Item -LiteralPath $temporaryPath -Force

$confirmed = Get-Content -LiteralPath $iniPath |
    Where-Object { $_ -match '^\s*service_commandline\s*=\s*$' }
if (-not $confirmed) {
    throw 'Could not remove UltraVNC Single-Click mode.'
}
