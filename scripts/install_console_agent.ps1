$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path $PSScriptRoot -Parent
$python = Join-Path $projectRoot '.venv\Scripts\pythonw.exe'
if (!(Test-Path -LiteralPath $python)) { throw 'Project pythonw runtime missing.' }
$account = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute $python -Argument '-m pre_vnc.console_agent' -WorkingDirectory $projectRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $account
$principal = New-ScheduledTaskPrincipal -UserId $account -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName 'PreVNC-ConsoleAgent' -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description 'Loopback-only console worker. No capture or monitor changes until the authenticated launcher owns a session.' -Force | Out-Null
Start-ScheduledTask -TaskName 'PreVNC-ConsoleAgent'
Write-Output 'Console agent registered at logon and started. It is idle until the bridge launcher starts.'
