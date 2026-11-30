param([switch]$PreserveLocalState)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path $PSScriptRoot -Parent
$python = Join-Path $projectRoot '.venv\Scripts\pythonw.exe'
if (!(Test-Path -LiteralPath $python)) { throw 'Project pythonw runtime missing.' }
$account = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$existing = if ($PreserveLocalState) { Get-ScheduledTask -TaskName 'PreVNC-ConsoleAgent' -ErrorAction SilentlyContinue }
if ($existing) {
    $owned = @($existing.Actions | Where-Object { $_.WorkingDirectory -and
        [IO.Path]::GetFullPath($_.WorkingDirectory).TrimEnd('\') -eq $projectRoot.TrimEnd('\') })
    if ($owned.Count -ne 1 -or @($existing.Actions).Count -ne 1) {
        throw 'The existing console task belongs to a different installation or has multiple actions. It was not changed.'
    }
    if ($owned[0].Execute.Trim('"') -ne $python -or $owned[0].Arguments -ne '-m pre_vnc.console_agent') {
        $updatedAction = New-ScheduledTaskAction -Execute $python -Argument '-m pre_vnc.console_agent' -WorkingDirectory $projectRoot
        Set-ScheduledTask -InputObject $existing -Action $updatedAction | Out-Null
    }
    if ($existing.State -ne 'Disabled') { Start-ScheduledTask -TaskName 'PreVNC-ConsoleAgent' }
    Write-Output 'Existing console agent verified; its account and settings were preserved.'
    return
}
$action = New-ScheduledTaskAction -Execute $python -Argument '-m pre_vnc.console_agent' -WorkingDirectory $projectRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $account
$principal = New-ScheduledTaskPrincipal -UserId $account -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName 'PreVNC-ConsoleAgent' -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description 'Loopback-only console worker. No capture or monitor changes until the authenticated launcher owns a session.' -Force | Out-Null
Start-ScheduledTask -TaskName 'PreVNC-ConsoleAgent'
Write-Output 'Console agent registered at logon and started. It is idle until the bridge launcher starts.'
