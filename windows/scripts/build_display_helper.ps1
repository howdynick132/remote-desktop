param([string]$OutputDirectory = '')
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path $PSScriptRoot -Parent
$compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (!(Test-Path -LiteralPath $compiler)) { throw 'Windows .NET Framework C# compiler missing. Enable .NET Framework 4.x and rerun setup.' }
$targetDirectory = Join-Path $projectRoot 'vendor\display-helper'
if ($OutputDirectory) { $targetDirectory = $OutputDirectory }
New-Item -ItemType Directory -Path $targetDirectory -Force | Out-Null
& $compiler /nologo /target:exe /optimize+ /r:System.Web.Extensions.dll "/out:$targetDirectory\DisplayBridge.exe" "$projectRoot\native\DisplayBridge.cs"
if ($LASTEXITCODE -ne 0) { throw 'Display helper compilation failed.' }
& $compiler /nologo /target:exe /optimize+ /r:System.Web.Extensions.dll "/out:$targetDirectory\DisplayGuardV4.exe" "$projectRoot\native\DisplayBridge.cs"
if ($LASTEXITCODE -ne 0) { throw 'Display mode guard compilation failed.' }
& $compiler /nologo /target:exe /optimize+ /r:System.Windows.Forms.dll /r:System.Drawing.dll "/out:$targetDirectory\TestPattern.exe" "$projectRoot\native\TestPattern.cs"
if ($LASTEXITCODE -ne 0) { throw 'Live test pattern compilation failed.' }
Write-Output 'Display helper built.'
