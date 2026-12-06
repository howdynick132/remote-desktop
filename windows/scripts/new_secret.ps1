[CmdletBinding()]
param([switch]$Force)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$secretPath = Join-Path $root 'config\private.txt'

function Set-SecretAcl([string]$Path) {
    $acl = Get-Acl -LiteralPath $Path
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($rule in @($acl.Access)) { [void] $acl.RemoveAccessRuleAll($rule) }
    $allow = [System.Security.AccessControl.AccessControlType]::Allow
    $inheritance = [System.Security.AccessControl.InheritanceFlags]::None
    $propagation = [System.Security.AccessControl.PropagationFlags]::None
    $readWrite = [System.Security.AccessControl.FileSystemRights]::Read -bor [System.Security.AccessControl.FileSystemRights]::Write
    $identities = @(
        @([System.Security.Principal.NTAccount]::new($env:USERDOMAIN, $env:USERNAME), $readWrite),
        @([System.Security.Principal.SecurityIdentifier]::new('S-1-5-32-544'), [System.Security.AccessControl.FileSystemRights]::FullControl),
        @([System.Security.Principal.SecurityIdentifier]::new('S-1-5-18'), [System.Security.AccessControl.FileSystemRights]::FullControl)
    )
    foreach ($entry in $identities) {
        $rule = [System.Security.AccessControl.FileSystemAccessRule]::new($entry[0], $entry[1], $inheritance, $propagation, $allow)
        $acl.AddAccessRule($rule)
    }
    Set-Acl -LiteralPath $Path -AclObject $acl
}
if ((Test-Path -LiteralPath $secretPath) -and -not $Force) {
    throw "$secretPath already exists. Use -Force only if you intend to replace the gateway password."
}

$bytes = [byte[]]::new(32)
$rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
$password = [Convert]::ToBase64String($bytes).Replace('+', '-').Replace('/', '_').TrimEnd('=')
Set-Content -LiteralPath $secretPath -Value "gateway_password=$password" -Encoding utf8 -NoNewline
Set-SecretAcl $secretPath
Write-Host 'Created config/private.txt with a new gateway password. Keep this file private; its value is the browser password.'
