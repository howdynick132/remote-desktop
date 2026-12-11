param([ValidateSet('policy','strengthen-uac','set-password','start-uac','launch-uac','uac-state','cleanup-uac')][string]$Action,
      [string]$RunTask, [string]$Helper, [string]$StatePath)
$ErrorActionPreference = 'Stop'
if ($Action -ne 'launch-uac' -and ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted')) {
    throw 'This fixture only runs on a disposable GitHub-hosted machine.'
}
if ($Action -eq 'policy') {
    $policy = Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System'
    @{ enableLua = $policy.EnableLUA; secureDesktop = $policy.PromptOnSecureDesktop;
       consent = $policy.ConsentPromptBehaviorAdmin; consentUser = $policy.ConsentPromptBehaviorUser;
       softwareSas = $policy.SoftwareSASGeneration;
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
    if ($RunTask -notmatch '^rdUac[a-f0-9]{8}$' -or $env:RD_PROBE_UAC_PASSWORD.Length -lt 18) {
        throw 'Missing distinctive disposable standard-user credentials.'
    }
    $folder = Split-Path -Parent $StatePath
    New-Item -ItemType Directory -Path $folder -Force | Out-Null
    $progress = "$StatePath.launcher.json"
    @{ phase = 'creating standard local user' } | ConvertTo-Json -Compress | Set-Content -LiteralPath $progress -Encoding ASCII
    $password = ConvertTo-SecureString $env:RD_PROBE_UAC_PASSWORD -AsPlainText -Force
    $account = New-LocalUser -Name $RunTask -Password $password -Description 'Disposable hosted Remote Desktop UAC fixture'
    @{ phase = 'assigning standard local group' } | ConvertTo-Json -Compress | Set-Content -LiteralPath $progress -Encoding ASCII
    $users = Get-LocalGroup -SID 'S-1-5-32-545'
    if (!(@(Get-LocalGroupMember -Group $users) | Where-Object { $_.SID -eq $account.SID })) {
        Add-LocalGroupMember -Group $users -Member $account
    }
    $script = Join-Path $folder 'hosted-consent.ps1'
    $fixture = Join-Path $folder 'HostedCursorSecondApp.exe'
    Copy-Item -LiteralPath $PSCommandPath -Destination $script
    Copy-Item -LiteralPath $Helper -Destination $fixture
    $access = '*' + $account.SID.Value + ':(OI)(CI)(M)'
    & icacls.exe $folder /grant $access | Out-Null
    if ($LASTEXITCODE) { throw 'Unable to give the disposable caller access to the fixture.' }
    $credential = [Management.Automation.PSCredential]::new("$env:COMPUTERNAME\$RunTask",$password)
    $env:RD_PROBE_UAC_PASSWORD = $null
    $arguments = '-NoProfile -NonInteractive -ExecutionPolicy RemoteSigned -File "{0}" -Action launch-uac -Helper "{1}" -StatePath "{2}"' -f $script, $fixture, $StatePath
    @{ phase = 'invoking secondary logon' } | ConvertTo-Json -Compress | Set-Content -LiteralPath $progress -Encoding ASCII
    $process = Start-Process -FilePath "$PSHOME\powershell.exe" -Credential $credential -WorkingDirectory $folder -ArgumentList $arguments -WindowStyle Hidden -PassThru
    @{ phase = 'secondary logon spawned'; activeSession = (Get-Process -Id $PID).SessionId;
       spawnedSession = $process.SessionId } | ConvertTo-Json -Compress | Set-Content -LiteralPath $progress -Encoding ASCII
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
    if ($RunTask -match '^rdUac[a-f0-9]{8}$') {
        Remove-LocalUser -Name $RunTask -ErrorAction SilentlyContinue
    }
}
