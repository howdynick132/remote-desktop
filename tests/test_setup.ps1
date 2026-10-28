param([string]$PackageRoot)
$ErrorActionPreference = 'Stop'
$project = Split-Path $PSScriptRoot -Parent
function Assert([bool]$Condition, [string]$Message) {
    if (!$Condition) { throw "FAIL: $Message" }
}
foreach ($file in @('setup.ps1', 'scripts\bootstrap.ps1', 'scripts\install_streaming.ps1', 'scripts\build_display_helper.ps1')) {
    $tokens = $null
    $errors = $null
    [void][System.Management.Automation.Language.Parser]::ParseFile((Join-Path $project $file), [ref]$tokens, [ref]$errors)
    Assert (!$errors) "PowerShell 5.1 syntax: $file"
}
Write-Host 'PASS: Windows PowerShell syntax.'
$bootstrapSource = Get-Content -LiteralPath (Join-Path $project 'scripts\bootstrap.ps1') -Raw
Assert ($bootstrapSource.Contains('/components=UltraVNC_Server')) 'UltraVNC uses the actual server component identifier'
Assert (!$bootstrapSource.Contains("'/components=server'")) 'obsolete component selector is not used'
Write-Host 'PASS: explicit UltraVNC server component selection.'
. (Join-Path $project 'setup.ps1')
$sandbox = Join-Path $project ('.package-cache\setup-test-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path (Join-Path $sandbox 'config') -Force | Out-Null
$SetupRoot = $sandbox

# Real secret input/ACL logic, with queued disposable SecureStrings replacing UI.
$script:answers = [Collections.Generic.Queue[string]]::new()
foreach ($value in @('short', 'short', 'long-password-for-test', 'different-password-for-test', '  test-password-space', '  test-password-space', 'disposable-bridge-password-for-test', 'disposable-bridge-password-for-test')) {
    $script:answers.Enqueue($value)
}
function Read-Host {
    param([string]$Prompt, [switch]$AsSecureString)
    return ConvertTo-SecureString $script:answers.Dequeue() -AsPlainText -Force
}
New-BridgePassword
$secretPath = Join-Path $sandbox 'config\private.txt'
$before = [IO.File]::ReadAllBytes($secretPath)
Assert (([IO.File]::ReadAllText($secretPath)) -ceq 'gateway_password=disposable-bridge-password-for-test') 'confirmed password is stored exactly'
Assert ($script:answers.Count -eq 0) 'invalid lengths, mismatches and whitespace all retried'
$acl = Get-Acl -LiteralPath $secretPath
Assert $acl.AreAccessRulesProtected 'password file has protected ACL'
$allowed = @([Security.Principal.WindowsIdentity]::GetCurrent().User.Value, 'S-1-5-32-544', 'S-1-5-18')
foreach ($rule in $acl.Access) {
    $sid = $rule.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value
    Assert ($sid -in $allowed) 'password file has no other account permissions'
}
New-BridgePassword
Assert ([Convert]::ToBase64String($before) -ceq [Convert]::ToBase64String([IO.File]::ReadAllBytes($secretPath))) 'rerun preserves password'
Write-Host 'PASS: password confirmation, validation, restricted ACL and rerun preservation.'

$cache = Join-Path $sandbox 'vendor\installers'
New-Item -ItemType Directory -Path $cache -Force | Out-Null
$testFile = Join-Path $cache 'fixture.bin'
[IO.File]::WriteAllText($testFile, 'known-test-data')
$spec = [pscustomobject]@{file='fixture.bin'; sha256=(Get-FileHash -LiteralPath $testFile).Hash}
Assert ((Get-VerifiedDownload $spec) -eq $testFile) 'verified cached downloads are reused'
[IO.File]::WriteAllText($testFile, 'tampered-test-data')
$rejected = $false
try { Get-VerifiedDownload $spec | Out-Null } catch { $rejected = $true }
Assert $rejected 'tampered downloads are rejected'
$python = Find-SetupPython
Assert ([bool]$python) 'Python detection works under Windows PowerShell'
Invoke-SetupCommand $python @('-c', 'import struct; assert struct.calcsize(''P'') == 8')
$rejected = $false
try { Invoke-SetupCommand $python @('-c', 'raise SystemExit(7)') } catch { $rejected = $true }
Assert $rejected 'failed native commands stop setup'
Write-Host 'PASS: download hash validation, native quoting and failure propagation.'

$commandDirectory = Join-Path $sandbox 'command test bin'
& (Join-Path $project 'scripts\install_command.ps1') -CommandDirectory $commandDirectory -NoPathChange
$shim = [IO.File]::ReadAllText((Join-Path $commandDirectory 'remote.cmd'))
Assert ($shim.Contains('.venv\Scripts\python.exe')) 'remote command uses project Python'
Assert ($shim.Contains('launch.py" %*')) 'remote command forwards all arguments'
Assert (!$shim.Contains('cd /d')) 'remote does not depend on caller working directory'
Write-Host 'PASS: remote command quoting and argument forwarding without PATH modification.'

if ($PackageRoot) {
    $SetupRoot = $PackageRoot
    Assert-SetupPlatform
    Assert-PackageIntegrity
    Write-Host 'PASS: actual extracted package and platform validation.'
}

# Record the entire setup sequence using mock external installers/commands.
# No host service, task, Python installation, or display setting is modified.
$SetupRoot = $sandbox
Copy-Item -LiteralPath (Join-Path $project 'config\setup.lock.json') -Destination (Join-Path $sandbox 'config\setup.lock.json')
Copy-Item -LiteralPath (Join-Path $project 'config\streaming.example.json') -Destination (Join-Path $sandbox 'config\streaming.example.json')
$script:events = [Collections.Generic.List[string]]::new()
$script:findCount = 0
function Assert-SetupPlatform {}
function Assert-PackageIntegrity {}
function Test-Administrator { return $true }
function Find-SetupPython {
    $script:findCount++
    if ($script:findCount -eq 1) { return $null }
    return 'disposable-python.exe'
}
function Get-VerifiedDownload($Spec) {
    $script:events.Add('download:' + $Spec.file)
    $path = Join-Path $cache $Spec.file
    [IO.File]::WriteAllText($path, 'fixture-only-never-executed')
    return $path
}
function Invoke-DependencyInstaller([string]$Path, [string]$Arguments) {
    $script:events.Add('install:' + [IO.Path]::GetFileName($Path))
}
function Invoke-SetupCommand([string]$File, [string[]]$CommandArguments = @()) {
    $script:events.Add('command:' + [IO.Path]::GetFileName($File) + ':' + ($CommandArguments -join ' '))
    if ($CommandArguments -contains 'venv') {
        $directory = Join-Path $SetupRoot '.venv\Scripts'
        New-Item -ItemType Directory -Path $directory -Force | Out-Null
        New-Item -ItemType File -Path (Join-Path $directory 'python.exe') -Force | Out-Null
    }
}
Invoke-RemoteDesktopSetup
$eventsText = $script:events -join "`n"
foreach ($expected in @('install:python-3.12.10-amd64.exe', 'install:vc_redist.x64.exe', 'bootstrap.ps1:', 'install_streaming.ps1:', '-m pip install', 'launch.py --check', 'cloudflared.exe:--version')) {
    Assert ($eventsText.Contains($expected)) "full setup reaches $expected"
}
Assert (!(Test-Path -LiteralPath (Join-Path $sandbox 'logs\runtime'))) 'mocked setup did not start engines or touch display runtime'
$script:events.Clear()
$PreVncOnly = $true
Invoke-RemoteDesktopSetup
$eventsText = $script:events -join "`n"
Assert (!$eventsText.Contains('install_streaming.ps1')) 'PreVNC-only setup skips streaming'
Assert (!(Get-Content -LiteralPath (Join-Path $sandbox 'config\streaming.json') -Raw | ConvertFrom-Json).enabled) 'PreVNC-only disables streaming'
Write-Host 'PASS: clean-PC dependency ordering, normal setup, and PreVNC-only setup orchestration (external installers mocked).'
Write-Host 'All setup tests passed; no host services or scheduled tasks were changed.'
# The failure-propagation test intentionally invokes native exit 7. Do not let
# that stale native exit status make a successful PowerShell CI step fail.
$global:LASTEXITCODE = 0
