# Run in elevated PowerShell. This manages only the Remote Desktop HTTPS front door.
[CmdletBinding()]
param(
    [string]$PythonPath,
    [ValidateRange(1,65535)][int]$BackendPort = 8444,
    [string]$LegacyMac,
    [switch]$Remove
)
$ErrorActionPreference = 'Stop'
$task = 'Remote Desktop HTTPS Front Door'
$publicRule = 'Remote Desktop HTTPS Front Door TCP 9443'
$pairRule = 'Remote Desktop Host PC Pairing TCP 9444'
$root = Split-Path -Parent $PSScriptRoot
$relay = Join-Path $root 'pre_vnc\frontdoor.py'
$pairing = Join-Path $root 'config\host-pc-pairing.txt'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
if (-not ([Security.Principal.WindowsPrincipal]::new($identity)).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Open PowerShell as Administrator to manage the HTTPS front door.'
}
if ($Remove) {
    if (Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $task
        Unregister-ScheduledTask -TaskName $task -Confirm:$false
    }
    foreach ($name in @($publicRule, $pairRule)) {
        Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    }
    return
}

if (-not $PythonPath) { $PythonPath = Join-Path $root '.venv\Scripts\python.exe' }
$python = (Get-Item -LiteralPath $PythonPath).FullName
# Windows venv executables can be redirectors. Bind the firewall rule to the
# actual interpreter that will own the listener. The relay only needs stdlib.
$venvConfig = Join-Path (Split-Path -Parent (Split-Path -Parent $python)) 'pyvenv.cfg'
if (Test-Path -LiteralPath $venvConfig -PathType Leaf) {
    foreach ($line in Get-Content -LiteralPath $venvConfig) {
        if ($line -match '^home\s*=\s*(.+)$') {
            $basePython = Join-Path $Matches[1].Trim() 'python.exe'
            if (Test-Path -LiteralPath $basePython -PathType Leaf) { $python = $basePython }
            break
        }
    }
}
$windowless = Join-Path (Split-Path -Parent $python) 'pythonw.exe'
if (Test-Path -LiteralPath $windowless -PathType Leaf) { $python = $windowless }
if ($BackendPort -in @(9443, 9444)) { throw 'The Caddy port must differ from TCP 9443 and 9444.' }
if ($LegacyMac) {
    if ($LegacyMac -notmatch '^(?:\d{1,3}\.){3}\d{1,3}:\d{1,5}$') {
        throw 'Enter the legacy Mac address as IPv4:port.'
    }
    $macAddress, $macPort = $LegacyMac.Split(':')
    if ([int]$macPort -lt 1 -or [int]$macPort -gt 65535 -or [int]$macPort -in @(9443, 9444)) {
        throw 'Choose a valid Mac backend port other than TCP 9443 and 9444.'
    }
    $LegacyMac = "$([Net.IPAddress]::Parse($macAddress)):${macPort}"
}
if (-not (Test-Path -LiteralPath $pairing)) {
    $bytes = [byte[]]::new(16)
    $random = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $random.GetBytes($bytes) } finally { $random.Dispose() }
    $code = [BitConverter]::ToString($bytes).Replace('-', '').ToLowerInvariant()
    # Create an empty restricted file before writing the code.
    New-Item -Path $pairing -ItemType File | Out-Null
    $acl = Get-Acl -LiteralPath $pairing
    $acl.SetAccessRuleProtection($true, $false)
    $rule = [Security.AccessControl.FileSystemAccessRule]::new(
        $identity.User, 'FullControl', 'Allow')
    $acl.SetAccessRule($rule)
    Set-Acl -LiteralPath $pairing -AclObject $acl
    [IO.File]::WriteAllText($pairing, $code, [Text.Encoding]::ASCII)
}

$arguments = '-E "{0}" --pc 127.0.0.1:{1} --pairing-file "{2}"' -f $relay,$BackendPort,$pairing
if ($LegacyMac) { $arguments += " --legacy-mac $LegacyMac" }
$action = New-ScheduledTaskAction -Execute $python -Argument $arguments -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -AtStartup
$principal = New-ScheduledTaskPrincipal -UserId $identity.Name -LogonType S4U -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

if (Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue) { Stop-ScheduledTask -TaskName $task }
Register-ScheduledTask -TaskName $task -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
foreach ($rule in @(@{Name=$publicRule; Port=9443; Scope='Any'}, @{Name=$pairRule; Port=9444; Scope='LocalSubnet'})) {
    Get-NetFirewallRule -DisplayName $rule.Name -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    New-NetFirewallRule -DisplayName $rule.Name -Direction Inbound -Action Allow -Protocol TCP `
        -LocalPort $rule.Port -RemoteAddress $rule.Scope -Program $python -Profile Any | Out-Null
}
Start-ScheduledTask -TaskName $task
$deadline = [DateTime]::UtcNow.AddSeconds(8)
do {
    $listeners = @(Get-NetTCPConnection -State Listen -LocalPort 9443,9444 -ErrorAction SilentlyContinue)
    if ($listeners.Count -eq 2 -and $listeners[0].OwningProcess -eq $listeners[1].OwningProcess -and
        (Get-ScheduledTask -TaskName $task).State -eq 'Running') {
        Write-Output 'Remote Desktop HTTPS front door is listening.'
        return
    }
    Start-Sleep -Milliseconds 200
} while ([DateTime]::UtcNow -lt $deadline)
throw 'The HTTPS front door did not start. Check TCP ports 9443 and 9444 and the scheduled task result.'
