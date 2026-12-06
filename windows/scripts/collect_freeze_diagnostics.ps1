[CmdletBinding()]
param()

$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PSScriptRoot
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$destination = Join-Path $root "logs\freeze-$stamp"
New-Item -ItemType Directory -Force -Path $destination | Out-Null

Get-Service -Name 'uvnc_service' | Format-List * | Out-File (Join-Path $destination 'uvnc-service.txt')
Get-NetTCPConnection -LocalPort 5901 -ErrorAction SilentlyContinue | Format-List * |
    Out-File (Join-Path $destination 'listener.txt')
Get-WinEvent -FilterHashtable @{ LogName = 'Application'; StartTime = (Get-Date).AddMinutes(-15) } -ErrorAction SilentlyContinue |
    Select-Object TimeCreated, ProviderName, Id, LevelDisplayName, Message |
    Format-List | Out-File (Join-Path $destination 'application-events.txt')
Get-WinEvent -FilterHashtable @{ LogName = 'System'; StartTime = (Get-Date).AddMinutes(-15) } -ErrorAction SilentlyContinue |
    Select-Object TimeCreated, ProviderName, Id, LevelDisplayName, Message |
    Format-List | Out-File (Join-Path $destination 'system-events.txt')
Get-ChildItem -Path (Join-Path $env:ProgramData 'UltraVNC') -Filter '*.log' -ErrorAction SilentlyContinue |
    Copy-Item -Destination $destination -Force -ErrorAction SilentlyContinue
Get-ChildItem -Path (Join-Path $root 'logs') -Filter '*.log' -ErrorAction SilentlyContinue |
    Copy-Item -Destination $destination -Force -ErrorAction SilentlyContinue
Write-Host "Saved freeze diagnostics to $destination"
