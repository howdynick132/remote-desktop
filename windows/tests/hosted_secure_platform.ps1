param([ValidateSet('policy','strengthen-uac','set-password','start-uac','launch-uac','uac-state','cleanup-uac')][string]$Action,
      [string]$RunTask, [string]$Helper, [string]$StatePath)
$ErrorActionPreference = 'Stop'
if ($Action -ne 'launch-uac' -and ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted')) {
    throw 'This fixture only runs on a disposable GitHub-hosted machine.'
}
if ($Action -eq 'policy') {
    $policy = Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System'
    @{ enableLua = $policy.EnableLUA; secureDesktop = $policy.PromptOnSecureDesktop;
       consent = $policy.ConsentPromptBehaviorAdmin; softwareSas = $policy.SoftwareSASGeneration;
       interactive = (Get-Process -Id $PID).SessionId } | ConvertTo-Json -Compress
} elseif ($Action -eq 'strengthen-uac') {
    $path = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System'
    $policy = Get-ItemProperty -LiteralPath $path
    if ($policy.EnableLUA -ne 1 -or $policy.PromptOnSecureDesktop -ne 1 -or $policy.ConsentPromptBehaviorAdmin -ne 0) {
        throw 'This fixture changes only the hosted default from silent elevation to secure consent.'
    }
    Set-ItemProperty -LiteralPath $path -Name 'ConsentPromptBehaviorAdmin' -Value 2
} elseif ($Action -eq 'set-password') {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $user = Get-LocalUser -SID $identity.User
    if (!$user.Enabled -or $env:RD_PROBE_CONSOLE_PASSWORD.Length -lt 18) {
        throw 'Disposable console account was not available for normal sign-in.'
    }
    Set-LocalUser -SID $user.SID -Password (ConvertTo-SecureString $env:RD_PROBE_CONSOLE_PASSWORD -AsPlainText -Force)
} elseif ($Action -eq 'start-uac') {
    $account = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    $principal = New-ScheduledTaskPrincipal -UserId $account -LogonType Interactive -RunLevel Limited
    $taskArgs = '-NoProfile -NonInteractive -ExecutionPolicy RemoteSigned -File "{0}" -Action launch-uac -Helper "{1}" -StatePath "{2}"' -f $PSCommandPath, $Helper, $StatePath
    $run = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $taskArgs
    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::FromMinutes(2))
    Register-ScheduledTask -TaskName $RunTask -Action $run -Principal $principal -Settings $settings | Out-Null
    Start-ScheduledTask -TaskName $RunTask
} elseif ($Action -eq 'launch-uac') {
    $principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
    $elevated = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    @{ launched = !$elevated; elevated = $elevated } | ConvertTo-Json -Compress | Set-Content -LiteralPath $StatePath -Encoding ASCII
    if (!$elevated) { Start-Process -FilePath $Helper -Verb RunAs -ArgumentList ('"{0}.accepted"' -f $StatePath) }
} elseif ($Action -eq 'uac-state') {
    $session = (Get-Process -Id $PID).SessionId
    $consents = @(Get-Process -Name consent -ErrorAction SilentlyContinue | Where-Object { $_.SessionId -eq $session })
    @{ prompt = $consents.Count -gt 0 } | ConvertTo-Json -Compress
} else {
    Unregister-ScheduledTask -TaskName $RunTask -Confirm:$false -ErrorAction SilentlyContinue
}
