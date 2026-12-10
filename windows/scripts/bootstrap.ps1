[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string]$InstallerPath,
    [switch]$PreserveLocalState,
    [securestring]$VncPassword,
    [string]$CursorExcludedVnc
)

$ErrorActionPreference = 'Stop'
function Set-SecretAcl([string]$Path) {
    $acl = Get-Acl -LiteralPath $Path
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($rule in @($acl.Access)) { [void] $acl.RemoveAccessRuleAll($rule) }
    $allow = [System.Security.AccessControl.AccessControlType]::Allow
    $inheritance = [System.Security.AccessControl.InheritanceFlags]::None
    $propagation = [System.Security.AccessControl.PropagationFlags]::None
    $readWrite = [System.Security.AccessControl.FileSystemRights]::Read -bor [System.Security.AccessControl.FileSystemRights]::Write
    $identities = @(
        @([System.Security.Principal.WindowsIdentity]::GetCurrent().User, $readWrite),
        @([System.Security.Principal.SecurityIdentifier]::new('S-1-5-32-544'), [System.Security.AccessControl.FileSystemRights]::FullControl),
        @([System.Security.Principal.SecurityIdentifier]::new('S-1-5-18'), [System.Security.AccessControl.FileSystemRights]::FullControl)
    )
    foreach ($entry in $identities) {
        $rule = [System.Security.AccessControl.FileSystemAccessRule]::new($entry[0], $entry[1], $inheritance, $propagation, $allow)
        $acl.AddAccessRule($rule)
    }
    [IO.File]::SetAccessControl($Path, $acl)
}
function Merge-UltraVncSettings([string]$Current,[string]$Template) {
    $sections=[ordered]@{}
    $section=$null
    foreach($line in ($Current -split '\r?\n')) {
        if($line -match '^\s*\[([^\]]+)\]\s*$'){$section=$Matches[1];if(!$sections.Contains($section)){$sections[$section]=[ordered]@{}}}
        elseif($section -and $line -match '^\s*([^;#=]+?)\s*=(.*)$'){$sections[$section][$Matches[1].Trim()]=$Matches[2]}
    }
    $required=@('LoopbackOnly','AllowLoopback','SocketConnect','HTTPConnect','PortNumber',
        'MSLogonRequired','NewMSLogon','UseDSMPlugin','PollFullScreen')
    $section=$null
    foreach($line in ($Template -split '\r?\n')) {
        if($line -match '^\s*\[([^\]]+)\]\s*$'){$section=$Matches[1];if(!$sections.Contains($section)){$sections[$section]=[ordered]@{}}}
        elseif($section -and $line -match '^\s*([^;#=]+?)\s*=(.*)$'){
            $key=$Matches[1].Trim();$value=$Matches[2]
            if(!$sections[$section].Contains($key) -or $key -in $required){$sections[$section][$key]=$value}
        }
    }
    $lines=[Collections.Generic.List[string]]::new()
    foreach($name in $sections.Keys){$lines.Add("[$name]");foreach($key in $sections[$name].Keys){$lines.Add("$key=$($sections[$name][$key])")};$lines.Add('')}
    return ($lines -join "`r`n")
}
function ConvertTo-UltraVncPasswordIni([string]$Password) {
    # UltraVNC's setpasswd source encrypts the first eight password bytes with
    # DES and this fixed key. WritePrivateProfileStruct then appends the byte-sum
    # checksum. Doing it here avoids UltraVNC's interactive restart prompts.
    $plain = [byte[]]::new(8)
    $passwordBytes = [Text.Encoding]::ASCII.GetBytes($Password)
    [Array]::Copy($passwordBytes, 0, $plain, 0, [Math]::Min(8, $passwordBytes.Length))
    $des = [Security.Cryptography.DES]::Create()
    try {
        $des.Mode = [Security.Cryptography.CipherMode]::ECB
        $des.Padding = [Security.Cryptography.PaddingMode]::None
        # UltraVNC's bundled DES implementation reads each fixed-key byte in
        # reverse bit order compared with .NET's standards-compliant DES API.
        $des.Key = [byte[]]@(232, 74, 214, 96, 196, 114, 26, 224)
        $encrypted = $des.CreateEncryptor().TransformFinalBlock($plain, 0, $plain.Length)
    }
    finally {
        $des.Dispose()
    }
    $checksum = 0
    foreach ($byte in $encrypted) { $checksum = ($checksum + $byte) -band 0xFF }
    $hex = -join ($encrypted | ForEach-Object { $_.ToString('X2') })
    return "$hex$($checksum.ToString('X2'))"
}
function Grant-ServiceLifecycleAccess([string]$ServiceName) {
    $currentSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $sddlOutput = & sc.exe sdshow $ServiceName 2>&1
    if ($LASTEXITCODE -ne 0) { throw "Could not read $ServiceName permissions." }
    $sddl = $sddlOutput | Where-Object { $_ -match '^\s*D:' } | Select-Object -First 1
    if (-not $sddl) { throw "$ServiceName permissions were empty." }
    $sddl = $sddl.Trim()
    if ($sddl -match ";;;$([regex]::Escape($currentSid))\)") { return }
    $ace = "(A;;LCRPWP;;;$currentSid)"
    $saclIndex = $sddl.IndexOf('S:')
    if ($saclIndex -ge 0) {
        $sddl = $sddl.Insert($saclIndex, $ace)
    }
    else {
        $sddl += $ace
    }
    & sc.exe sdset $ServiceName $sddl | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not grant $ServiceName lifecycle permissions." }
}
if (-not ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Run this script from an elevated PowerShell session.'
}

$root = Split-Path -Parent $PSScriptRoot
$existingIniPath=Join-Path $env:ProgramData 'UltraVNC\ultravnc.ini'
$savedIniBytes=$null
$iniEncoding=[Text.Encoding]::ASCII
$savedIniText=$null
# An existing UltraVNC ini holds the VNC password and the owner's preferences.
# It lives outside the project folder and is always merged, never replaced.
if(Test-Path -LiteralPath $existingIniPath){$PreserveLocalState=$true}
if($PreserveLocalState -and (Test-Path -LiteralPath $existingIniPath)){
    $savedIniBytes=[IO.File]::ReadAllBytes($existingIniPath)
    # Keep legacy ANSI bytes and BOM-marked Unicode preferences intact.
    $iniEncoding=[Text.Encoding]::Default
    if($savedIniBytes.Length -ge 2 -and $savedIniBytes[0] -eq 255 -and $savedIniBytes[1] -eq 254){$iniEncoding=[Text.Encoding]::Unicode}
    elseif($savedIniBytes.Length -ge 2 -and $savedIniBytes[0] -eq 254 -and $savedIniBytes[1] -eq 255){$iniEncoding=[Text.Encoding]::BigEndianUnicode}
    elseif($savedIniBytes.Length -ge 3 -and $savedIniBytes[0] -eq 239 -and $savedIniBytes[1] -eq 187 -and $savedIniBytes[2] -eq 191){$iniEncoding=[Text.Encoding]::UTF8}
    $savedIniText=$iniEncoding.GetString($savedIniBytes).TrimStart([char]0xFEFF)
}
$secret = Join-Path $root 'config\private.txt'
# The remote desktop login is the VNC password (kept by UltraVNC, outside this
# folder). config/private.txt is only a fallback for older installs.
$gatewayPassword = $null
if (Test-Path -LiteralPath $secret) {
    $line = Get-Content -LiteralPath $secret | Where-Object { $_ -match '^gateway_password=' } | Select-Object -First 1
    if ($line) { $gatewayPassword = $line.Substring('gateway_password='.Length).Trim() }
    if ($gatewayPassword -and $gatewayPassword.Length -lt 8) { throw 'gateway_password must be at least 8 characters.' }
}
if (-not (Test-Path -LiteralPath $InstallerPath)) { throw "Installer not found: $InstallerPath" }

$expectedHash = '9EF5C8275AA0431F058369305C444D7303ADC807A9E4B80BC9FFAD7C3BF210B2'
$actualHash = (Get-FileHash -LiteralPath $InstallerPath -Algorithm SHA256).Hash
if ($actualHash -ne $expectedHash) {
    throw "Unexpected UltraVNC installer SHA256: $actualHash"
}

$signature = Get-AuthenticodeSignature -LiteralPath $InstallerPath
$expectedSignerThumbprint = 'C09BFAB9E1A10CAC52FE664084C4DF77452A44AE'
if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Thumbprint -ne $expectedSignerThumbprint) {
    throw 'UltraVNC installer signature is not the expected pinned publisher signature.'
}

# Same deterministic backend password as pre_vnc.config, only for file-based installs.
$legacyVncPassword = $null
if ($gatewayPassword) {
    $hmac = [System.Security.Cryptography.HMACSHA256]::new([Text.Encoding]::UTF8.GetBytes($gatewayPassword))
    $digest = $hmac.ComputeHash([Text.Encoding]::UTF8.GetBytes('pre-vnc/internal-vnc-password/v1'))
    $legacyVncPassword = [Convert]::ToBase64String($digest).Replace('+','-').Replace('/','_').TrimEnd('=').Substring(0,8)
}

# Explicitly select the protected-desktop capable server and Windows service.
# Do not rerun the installer during ordinary password/config updates: UltraVNC
# can queue an interactive restart question for every repeated installer run.
function Find-WinVnc {
    foreach ($base in @($env:ProgramFiles, ${env:ProgramFiles(x86)})) {
        if (!$base) { continue }
        foreach ($relative in @('uvnc bvba\UltraVNC\winvnc.exe', 'UltraVNC\winvnc.exe')) {
            $candidate = Join-Path $base $relative
            if (Test-Path -LiteralPath $candidate -PathType Leaf) { return Get-Item -LiteralPath $candidate }
        }
    }
    return $null
}
$winVnc = Find-WinVnc
$service = Get-Service -Name 'uvnc_service' -ErrorAction SilentlyContinue
$expectedVersion = [version](Get-Content -LiteralPath (Join-Path $root 'config\setup.lock.json') -Raw | ConvertFrom-Json).ultravnc.version
$olderVersion = $winVnc -and ([version]$winVnc.VersionInfo.FileVersion -lt $expectedVersion)
if (-not $winVnc -or -not $service -or $olderVersion) {
    # Installer TYPE "server" is not COMPONENT "server". Request the actual
    # component identifier; otherwise a successful install can omit winvnc.exe.
    $installDirectory = Join-Path $env:ProgramFiles 'uvnc bvba\UltraVNC'
    New-Item -ItemType Directory -Path (Join-Path $root 'logs') -Force | Out-Null
    $install = Start-Process -FilePath $InstallerPath -ArgumentList @(
        '/verysilent', '/suppressmsgboxes', '/norestart', '/sp-',
        '/type=custom', '/components=UltraVNC_Server', '/tasks=installservice',
        ('/dir="{0}"' -f $installDirectory), ('/log="{0}"' -f (Join-Path $root 'logs\ultravnc-setup.log'))
    ) -Wait -PassThru -WindowStyle Hidden
    if ($install.ExitCode -notin @(0, 3010)) { throw "UltraVNC installation failed (exit $($install.ExitCode))." }
    $winVnc = Find-WinVnc
}
if ($winVnc -and [version]$winVnc.VersionInfo.FileVersion -lt $expectedVersion) { throw 'UltraVNC server version verification failed.' }
$iniDirectory = Join-Path $env:ProgramData 'UltraVNC'
New-Item -ItemType Directory -Force -Path $iniDirectory | Out-Null
$templatePath=Join-Path $root 'config\ultravnc.ini.template'
if($null -ne $savedIniBytes){
    $merged=Merge-UltraVncSettings $savedIniText ([IO.File]::ReadAllText($templatePath))
    [IO.File]::WriteAllText((Join-Path $iniDirectory 'ultravnc.ini'),$merged,$iniEncoding)
}else{Copy-Item -LiteralPath $templatePath -Destination (Join-Path $iniDirectory 'ultravnc.ini') -Force}

if (-not $winVnc) { throw 'UltraVNC winvnc.exe was not installed.' }

# A silent installer may preserve a viewer-only feature selection from a prior run.
# `-install` is the official server command and ensures this instance is a service.
if (-not (Get-Service -Name 'uvnc_service' -ErrorAction SilentlyContinue)) {
    & $winVnc.FullName -install
    Start-Sleep -Seconds 1
}
if (-not (Get-Service -Name 'uvnc_service' -ErrorAction SilentlyContinue)) {
    throw 'UltraVNC could not register uvnc_service.'
}
$iniPath = Join-Path $iniDirectory 'ultravnc.ini'
$iniText = [IO.File]::ReadAllText($iniPath,$iniEncoding)
$hasSavedPassword = ($null -ne $savedIniBytes) -and ($savedIniText -match '(?mi)^passwd=\S+')
if(-not $hasSavedPassword){
    if($VncPassword){
        $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($VncPassword)
        try { $chosen = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer) }
        finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer) }
        $encodedVncPassword = ConvertTo-UltraVncPasswordIni $chosen
        $chosen = $null
    } elseif ($legacyVncPassword) {
        $encodedVncPassword = ConvertTo-UltraVncPasswordIni $legacyVncPassword
    } else {
        throw 'No VNC password is set. Run setup again and choose a remote desktop password.'
    }
    $iniText = [regex]::Replace($iniText, '(?m)^passwd=.*$', "passwd=$encodedVncPassword")
}
[IO.File]::WriteAllText($iniPath, $iniText, $iniEncoding)
if (-not ((Get-Content -LiteralPath (Join-Path $iniDirectory 'ultravnc.ini')) -match '^passwd=.{1,}')) {
    throw 'UltraVNC did not write the internal VNC password to ultravnc.ini.'
}

Set-Service -Name 'uvnc_service' -StartupType Manual
Grant-ServiceLifecycleAccess 'uvnc_service'
Stop-Service -Name 'uvnc_service' -Force -ErrorAction SilentlyContinue
if ($CursorExcludedVnc) {
    $pin = (Get-Content -LiteralPath (Join-Path $root 'config\setup.lock.json') -Raw | ConvertFrom-Json).ultravnc_cursor_excluded
    if (!$pin -or (Get-FileHash -LiteralPath $CursorExcludedVnc -Algorithm SHA256).Hash -ne $pin.sha256) {
        throw 'VNC capture binary checksum failed. The installed binary was preserved.'
    }
    $installed = $winVnc.FullName
    if ((Get-FileHash -LiteralPath $installed -Algorithm SHA256).Hash -ne $pin.sha256) {
        $partial = "$installed.$([guid]::NewGuid().ToString('N')).partial"
        try {
            Copy-Item -LiteralPath $CursorExcludedVnc -Destination $partial
            if ((Get-FileHash -LiteralPath $partial -Algorithm SHA256).Hash -ne $pin.sha256) {
                throw 'VNC capture binary checksum failed after copying.'
            }
            [IO.File]::Replace($partial, $installed, [NullString]::Value)
        }
        finally { if ([IO.File]::Exists($partial)) { [IO.File]::Delete($partial) } }
    }
}
if (!$PreserveLocalState) {
    if (Test-Path -LiteralPath $secret) { Set-SecretAcl $secret }
    Set-SecretAcl $iniPath
}
Write-Host 'Pre-VNC configured for launch-only service use.'
