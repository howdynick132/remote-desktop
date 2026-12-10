param([switch]$PreserveLocalState, [string]$PreviousRoot='', [switch]$LeaveStopped)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path $PSScriptRoot -Parent
. (Join-Path $PSScriptRoot 'remote_paths.ps1')
$python = Join-Path $projectRoot '.venv\Scripts\pythonw.exe'
if (!(Test-Path -LiteralPath $python)) { throw 'Project pythonw runtime missing.' }
$identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
$account = $identity.Name
$taskName = Get-ConsoleTaskName
function Start-ConsoleTaskIfSignedIn($Task) {
    # Task Scheduler requires an interactive user token. Registration at logon
    # is enough until the console is actually signed in.
    $pythonCli = Join-Path $projectRoot '.venv\Scripts\python.exe'
    Push-Location -LiteralPath $projectRoot
    try {
        $state = & $pythonCli -c 'from pre_vnc.display import console_user_present; print(console_user_present())'
    } finally { Pop-Location }
    if ($state -eq 'False') {
        Write-Output 'The capture agent will start after Windows sign-in.'
    } else {
        Start-ScheduledTask -InputObject $Task
    }
}
$existing = if ($PreserveLocalState) { Get-ScheduledTask -TaskName $taskName -TaskPath '\' -ErrorAction SilentlyContinue }
if ($existing) {
    $owned = @($existing.Actions | Where-Object { $_.WorkingDirectory -and
        [IO.Path]::GetFullPath($_.WorkingDirectory).TrimEnd('\') -eq $projectRoot.TrimEnd('\') })
    $relocating = Test-RelocationTask $existing $PreviousRoot
    if (!$relocating -and ($owned.Count -ne 1 -or @($existing.Actions).Count -ne 1)) {
        throw 'The existing console task belongs to a different installation or has multiple actions. It was not changed.'
    }
    if ($existing.Principal.UserId -notin @($account, $identity.User.Value, ($account -split '\\')[-1])) {
        throw 'The existing console task belongs to a different Windows account. It was not changed.'
    }
    if ($relocating -or !$owned[0].Execute -or $owned[0].Execute.Trim('"') -ne $python -or $owned[0].Arguments -ne '-m pre_vnc.console_agent') {
        $updatedAction = New-ScheduledTaskAction -Execute $python -Argument '-m pre_vnc.console_agent' -WorkingDirectory $projectRoot
        if ($existing.State -in @('Running','Queued')) { Stop-ScheduledTask -InputObject $existing }
        Set-ScheduledTask -TaskName $existing.TaskName -TaskPath $existing.TaskPath -Action $updatedAction | Out-Null
        $existing = Get-ScheduledTask -TaskName $taskName -TaskPath '\'
    }
    if (!$LeaveStopped -and $existing.State -notin @('Disabled','Running','Queued')) { Start-ConsoleTaskIfSignedIn $existing }
    Write-Output 'Existing console agent verified; its account and settings were preserved.'
    return
}
if ($LeaveStopped) { return }
$action = New-ScheduledTaskAction -Execute $python -Argument '-m pre_vnc.console_agent' -WorkingDirectory $projectRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $account
$principal = New-ScheduledTaskPrincipal -UserId $account -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$registration = @{TaskName=$taskName; TaskPath='\'; Action=$action; Trigger=$trigger; Principal=$principal; Settings=$settings;
    Description='Loopback-only console worker. No capture or monitor changes until the authenticated launcher owns a session.'}
if (!$PreserveLocalState) { $registration.Force = $true }
$task = Register-ScheduledTask @registration
Start-ConsoleTaskIfSignedIn $task
Write-Output 'Console agent registered at Windows sign-in. It is idle until the bridge launcher starts.'
