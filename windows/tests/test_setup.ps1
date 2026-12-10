param([string]$PackageRoot)
$ErrorActionPreference = 'Stop'
$project = Split-Path $PSScriptRoot -Parent
function Assert([bool]$Condition, [string]$Message) {
    if (!$Condition) { throw "FAIL: $Message" }
}
foreach ($file in @('setup.ps1', 'scripts\bootstrap.ps1', 'scripts\install_streaming.ps1', 'scripts\install_gamepad.ps1', 'scripts\install_novnc.ps1', 'scripts\build_display_helper.ps1')) {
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
# Load only the pure INI merge function, never execute bootstrap on the host.
$bootstrapAst=[Management.Automation.Language.Parser]::ParseInput($bootstrapSource,[ref]$null,[ref]$null)
$rebinding=$bootstrapAst.FindAll({
    param($node)
    $node -is [Management.Automation.Language.AssignmentStatementAst] -and
    $node.Left -is [Management.Automation.Language.VariableExpressionAst] -and
    $node.Left.VariablePath.UserPath -ieq 'VncPassword'
},$true)
Assert (!$rebinding.Count) 'bootstrap never rebinds its fresh-install secure password parameter'

$mergeAst=$bootstrapAst.Find({param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Merge-UltraVncSettings'},$true)
Invoke-Expression $mergeAst.Extent.Text
$oldIni="[admin]`r`npasswd=existing-encrypted-value`r`npasswd2=existing-viewonly-value`r`nCustomPreference=keep`r`nLoopbackOnly=0`r`n[custom]`r`nvalue=keep-too"
$newIni=Merge-UltraVncSettings $oldIni "[admin]`r`npasswd=placeholder`r`npasswd2=placeholder`r`nLoopbackOnly=1`r`nNewDefault=yes"
Assert ($newIni.Contains('passwd=existing-encrypted-value') -and $newIni.Contains('passwd2=existing-viewonly-value')) 'both existing VNC password entries are preserved'
Assert ($newIni.Contains('CustomPreference=keep') -and $newIni.Contains('value=keep-too')) 'custom VNC preferences are preserved'
Assert ($newIni.Contains('LoopbackOnly=1') -and $newIni.Contains('NewDefault=yes')) 'required security and missing defaults are applied'
Write-Host 'PASS: actual UltraVNC INI merge preserves password entries and preferences.'
. (Join-Path $project 'setup.ps1')
$prepareDependencyUpdate = ${function:Prepare-DependencyUpdate}
$detectExistingInstallation = ${function:Test-ExistingInstallation}
$sandbox = Join-Path $project ('.package-cache\setup-test-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path (Join-Path $sandbox 'config') -Force | Out-Null
$SetupRoot = $sandbox
$basePython = Find-SetupPython
Assert ([bool]$basePython) 'Python 3.12 is available for the empty environment regression'
$emptyVenv = Join-Path $sandbox 'empty-python'
Invoke-SetupCommand $basePython @('-I', '-m', 'venv', '--without-pip', $emptyVenv)
Assert (!(Test-UserPythonPins (Join-Path $emptyVenv 'Scripts\python.exe'))) 'missing Python imports return an incomplete dependency check and do not abort setup'
$aclAst=$bootstrapAst.Find({param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Set-SecretAcl'},$true)
Invoke-Expression $aclAst.Extent.Text
$aclProbe=Join-Path $sandbox 'acl-probe.ini'
[IO.File]::WriteAllText($aclProbe,'scratch fixture')
$originalDomain=$env:USERDOMAIN
try {
    $env:USERDOMAIN='nonexistent-fixture-domain'
    Set-SecretAcl $aclProbe
} finally { $env:USERDOMAIN=$originalDomain }
$tokenSid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$acl=Get-Acl -LiteralPath $aclProbe
$grants=@($acl.Access | ForEach-Object {$_.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value})
Assert ($acl.AreAccessRulesProtected -and $tokenSid -in $grants) 'capture settings use the current token SID even when shell domain aliases are invalid'

Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
$archivePath=Join-Path $sandbox 'installer-fixture.zip'
$entryName='RemoteDesktop/vendor/installers/pinned-fixture.exe'
$archive=[IO.Compression.ZipFile]::Open($archivePath,[IO.Compression.ZipArchiveMode]::Create)
try {
    $entry=$archive.CreateEntry($entryName)
    $writer=[IO.StreamWriter]::new($entry.Open())
    try { $writer.Write('fixture binary') } finally { $writer.Dispose() }
} finally { $archive.Dispose() }
$extracted=Join-Path $sandbox 'checked-fixture.exe'
$archivePin=@{archive_sha256=(Get-FileHash -LiteralPath $archivePath -Algorithm SHA256).Hash;archive_entry=$entryName}
Copy-PinnedArchiveEntry $archivePin $archivePath $extracted
Assert ((Get-Content -LiteralPath $extracted -Raw) -ceq 'fixture binary') 'extract only the pinned dependency from the verified release archive'
$archivePin.archive_sha256='0'*64
$rejectedArchive=$false
try { Copy-PinnedArchiveEntry $archivePin $archivePath ($extracted + '.invalid') } catch { $rejectedArchive=$true }
Assert ($rejectedArchive -and !(Test-Path ($extracted + '.invalid'))) 'archive hash mismatch is rejected before extraction'
Write-Host 'PASS: verified release archive dependency and fail-closed hash check.'

$legacyRoot=Join-Path $sandbox 'old install with spaces'
New-Item -ItemType Directory -Path (Join-Path $legacyRoot 'config') -Force|Out-Null
[IO.File]::WriteAllText((Join-Path $legacyRoot 'launch.py'),'# old fixture')
[IO.File]::WriteAllText((Join-Path $legacyRoot 'config\private.txt'),'disposable legacy fixture')
$legacyShim=Join-Path $sandbox 'old-remote.cmd'
[IO.File]::WriteAllText($legacyShim,('"{0}\.venv\Scripts\python.exe" "{0}\launch.py" %*' -f $legacyRoot))
Assert ((Find-LegacyInstall -ShimPath $legacyShim) -eq $legacyRoot) 'old registered folder is detected without copying preferences'
[IO.File]::WriteAllText($legacyShim,'@echo unrelated command')
Assert (!(Find-LegacyInstall -ShimPath $legacyShim)) 'unrelated command is not treated as an installation'
Write-Host 'PASS: previous installation detection, including paths with spaces.'

# Use a real Python 3.12 venv before replacing installer commands with mocks.
$basePython = Find-SetupPython
Assert ([bool]$basePython) 'a base Python 3.12 x64 interpreter is available in CI'
$brokenVenv = Join-Path $sandbox 'broken venv'
try {
    New-SetupVenv $brokenVenv $basePython
    Assert (Test-SetupVenv $brokenVenv) 'a working venv is accepted'
    $previousPath = $env:Path
    try {
        $env:Path = (Join-Path $brokenVenv 'Scripts') + ';' + $previousPath
        Assert ((Find-SetupPython) -eq $basePython) 'an activated-project Python is never selected as the base'
    }
    finally { $env:Path = $previousPath }
    $venvConfig = Join-Path $brokenVenv 'pyvenv.cfg'
    [IO.File]::WriteAllText($venvConfig, 'home = C:\missing-python-fixture')
    Assert (!(Test-SetupVenv $brokenVenv)) 'a venv with a missing base Python is rejected'
    Remove-Item -LiteralPath $venvConfig
    Assert (Test-Path -LiteralPath (Join-Path $brokenVenv 'Scripts\python.exe')) 'the orphaned Python launcher still exists'
    Assert (!(Test-SetupVenv $brokenVenv)) 'a venv without pyvenv.cfg is rejected'
    $staleMarker = Join-Path $brokenVenv 'stale.txt'
    [IO.File]::WriteAllText($staleMarker, 'stale fixture')
    New-SetupVenv $brokenVenv $basePython
    Assert (Test-SetupVenv $brokenVenv) 'the bad venv is replaced with a working venv'
    Assert (!(Test-Path -LiteralPath $staleMarker)) 'the old venv is removed before rebuilding'
}
finally { Remove-Item -LiteralPath $brokenVenv -Recurse -Force -ErrorAction SilentlyContinue }
Write-Host 'PASS: real Python 3.12 venv validation and rebuilding.'

# The VNC password (kept by UltraVNC outside the folder) is the login. Never read the host's real settings.
$realProgramData = $env:ProgramData
$env:ProgramData = Join-Path $sandbox 'program-data'
New-Item -ItemType Directory -Path (Join-Path $env:ProgramData 'UltraVNC') -Force | Out-Null
Assert (!(Test-VncPasswordSet)) 'no VNC password in an empty settings folder'
$legacyKey = Join-Path $legacyRoot 'config\access-key.txt'
$localKey = Join-Path $sandbox 'config\access-key.txt'
[IO.File]::WriteAllText($legacyKey,'original disposable key')
Import-LegacyState $legacyRoot
Assert ((Get-FileHash -LiteralPath $localKey).Hash -eq (Get-FileHash -LiteralPath $legacyKey).Hash) 'moving installs preserves the original access key'
[IO.File]::WriteAllText($legacyKey,'different disposable key')
$localKeyHash = (Get-FileHash -LiteralPath $localKey).Hash
Import-LegacyState $legacyRoot
Assert ((Get-FileHash -LiteralPath $localKey).Hash -eq $localKeyHash) 'moving installs never overwrites a destination key'
Remove-Item -LiteralPath $localKey, (Join-Path $sandbox 'config\private.txt')
# Real secret input logic, with queued disposable SecureStrings replacing UI.
$script:answers = [Collections.Generic.Queue[string]]::new()
foreach ($value in @('short', 'short', 'ninechars', 'ninechars', 'abcdefgh', 'abcdefgX', 'has spce', 'has spce', 'good-pw8', 'good-pw8')) {
    $script:answers.Enqueue($value)
}
function Read-Host {
    param([string]$Prompt, [switch]$AsSecureString)
    return ConvertTo-SecureString $script:answers.Dequeue() -AsPlainText -Force
}
$PreserveExisting = $false
New-BridgePassword
Assert ($script:answers.Count -eq 0) 'wrong lengths, mismatches and spaces all retried'
Assert ($script:NewVncPassword -and (ConvertFrom-PrivateInput $script:NewVncPassword) -ceq 'good-pw8') 'confirmed 8-character password is kept for the VNC server'
Assert (!(Test-Path -LiteralPath (Join-Path $sandbox 'config\private.txt'))) 'no login password file is written into the folder'
$script:NewVncPassword = $null
# An existing VNC password is kept without a prompt.
$iniPath = Join-Path $env:ProgramData 'UltraVNC\ultravnc.ini'
[IO.File]::WriteAllText($iniPath, "[admin]`r`nLoopbackOnly=1`r`n[ultravnc]`r`npasswd=0123456789ABCDEF01`r`npasswd2=`r`n")
Assert (Test-VncPasswordSet) 'existing VNC password is detected without reading it aloud'
Assert (Test-ExistingInstallation) 'an existing VNC password counts as an existing installation'
New-BridgePassword
Assert (!$script:NewVncPassword) 'existing VNC password is never replaced by a prompt'
[IO.File]::WriteAllText($iniPath, "[ultravnc]`r`npasswd=`r`n")
Assert (!(Test-VncPasswordSet)) 'an empty passwd= is not a password'
Remove-Item -LiteralPath $iniPath
# Fallback: older file-based installs without any VNC password keep config\private.txt (restricted ACL).
$secretPath = Join-Path $sandbox 'config\private.txt'
[IO.File]::WriteAllText($secretPath, 'gateway_password=disposable-bridge-password-for-test')
New-BridgePassword
$before = [IO.File]::ReadAllBytes($secretPath)
$acl = Get-Acl -LiteralPath $secretPath
Assert $acl.AreAccessRulesProtected 'password file has protected ACL'
$allowed = @([Security.Principal.WindowsIdentity]::GetCurrent().User.Value, 'S-1-5-32-544', 'S-1-5-18')
foreach ($rule in $acl.Access) {
    $sid = $rule.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value
    Assert ($sid -in $allowed) 'password file has no other account permissions'
}
New-BridgePassword
Assert ([Convert]::ToBase64String($before) -ceq [Convert]::ToBase64String([IO.File]::ReadAllBytes($secretPath))) 'rerun preserves password'
Write-Host 'PASS: VNC password login, password confirmation, file fallback, restricted ACL and rerun preservation.'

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
function Invoke-WebRequest { param([switch]$UseBasicParsing,[string]$Uri,[string]$OutFile,[int]$TimeoutSec)
    [IO.File]::WriteAllText($OutFile, 'known-test-data')
}
$spec | Add-Member -NotePropertyName url -NotePropertyValue 'https://example.invalid/owned-fixture'
Assert ((Get-VerifiedDownload $spec) -eq $testFile) 'repair replaces a corrupted cache with a checked download'
Assert ((Get-FileHash -LiteralPath $testFile).Hash -eq $spec.sha256) 'repaired cache has the exact pinned digest'
Remove-Item Function:\Invoke-WebRequest
$python = Find-SetupPython
Assert ([bool]$python) 'Python detection works under Windows PowerShell'
Invoke-SetupCommand $python @('-c', 'import struct; assert struct.calcsize(''P'') == 8')
function Test-NamedSetupSwitch { param([string]$Value, [switch]$PreserveLocalState) Assert ($PreserveLocalState -and $Value -eq 'quoted path with spaces') 'native PowerShell switch forwarding works' }
Invoke-SetupCommand 'Test-NamedSetupSwitch' @('quoted path with spaces') @{PreserveLocalState=$true}
$rejected = $false
try { Invoke-SetupCommand $python @('-c', 'raise SystemExit(7)') } catch { $rejected = $true }
Assert $rejected 'failed native commands stop setup'
Write-Host 'PASS: download hash validation, native quoting and failure propagation.'

$commandDirectory = Join-Path $sandbox 'command test bin'
$fixtureScripts = Join-Path $sandbox 'command project\scripts'
New-Item -ItemType Directory -Path $fixtureScripts -Force | Out-Null
foreach ($name in 'install_command.ps1','remote_paths.ps1') {
    Copy-Item -LiteralPath (Join-Path $project "scripts\$name") -Destination $fixtureScripts
}
$installCommand = Join-Path $fixtureScripts 'install_command.ps1'
& $installCommand -CommandDirectory $commandDirectory -NoPathChange -SearchPath @()
$shim = [IO.File]::ReadAllText((Join-Path $commandDirectory 'remote.cmd'))
Assert ($shim.Contains('.venv\Scripts\python.exe')) 'remote command uses project Python'
Assert ($shim.Contains('launch.py" %*')) 'remote command forwards all arguments'
Assert (!$shim.Contains('cd /d')) 'remote does not depend on caller working directory'
$fixtureApp = Split-Path $fixtureScripts -Parent
Assert ((Get-RemoteWrapperRoot (Join-Path $commandDirectory 'remote.cmd')) -eq $fixtureApp) 'current Windows shim remains recognizable with the Python repair preamble'
$bat = Join-Path $commandDirectory 'remote.bat'
[IO.File]::WriteAllText($bat, '@echo unrelated user command')
$refused = $false
try { & $installCommand -CommandDirectory $commandDirectory -NoPathChange -SearchPath @() }
catch { $refused = $true }
Assert ($refused -and [IO.File]::ReadAllText($bat) -eq '@echo unrelated user command') 'unrecognized collision is preserved'
Assert ((Get-RemotePathFirst "C:\Other;$commandDirectory\;C:\Later;$commandDirectory" $commandDirectory) -eq "$commandDirectory;C:\Other;C:\Later") 'canonical user PATH comes first, once'
& {
    function Get-ScheduledTask { param($TaskName,$ErrorAction) }
    $saved = $env:Path
    $savedAppData = $env:LOCALAPPDATA
    try {
        $env:LOCALAPPDATA = $sandbox
        $env:Path = $commandDirectory
        [IO.File]::WriteAllText($bat, ('call "{0}\launch.cmd" --start' -f $legacyRoot))
        Assert ((Find-LegacyInstall -SearchPath @($commandDirectory)) -eq $legacyRoot) 'discovers the active old launcher on PATH even outside the default directory'
    } finally { $env:Path=$saved; $env:LOCALAPPDATA=$savedAppData }
}

$oldBin = Join-Path $sandbox 'old bin'
$secondBin = Join-Path $sandbox 'second bin'
$retiredApp = Join-Path $sandbox 'retired install'
New-Item -ItemType Directory -Path $oldBin,$secondBin,$retiredApp -Force | Out-Null
$legacyAlias = Join-Path $oldBin 'remote.bat'
$legacyLocal = Join-Path $retiredApp 'remote.cmd'
$unrelated = Join-Path $secondBin 'remote.cmd'
[IO.File]::WriteAllText($legacyAlias, ('@"{0}\.venv\Scripts\python.exe" "{0}\launch.py" --foreground %*' -f $retiredApp))
[IO.File]::WriteAllText($legacyLocal, '@call "%~dp0launch.cmd" --start %*')
[IO.File]::WriteAllText($unrelated, '@echo unrelated')
New-SetupVenv (Join-Path $fixtureApp '.venv') $basePython
[IO.File]::WriteAllText((Join-Path $fixtureApp 'launch.py'), 'import sys; print("updated", *sys.argv[1:])')
& $installCommand -CommandDirectory $commandDirectory -NoPathChange -RepairRegistered -SearchPath @("$oldBin;$secondBin")
foreach ($alias in @($legacyAlias,$legacyLocal,$bat)) {
    Assert ((Get-RemoteWrapperRoot $alias) -eq $fixtureApp) "old command now targets the current install: $alias"
    Assert (@(Get-ChildItem -LiteralPath ([IO.Path]::GetDirectoryName($alias)) -Filter (([IO.Path]::GetFileName($alias)) + '.before-setup-*.bak')).Count -eq 1) 'keeps a backup of the old alias'
}
Assert ([IO.File]::ReadAllText($unrelated) -eq '@echo unrelated') 'unrelated command elsewhere on PATH survives'
$beforePath = $env:Path
try {
    $env:Path = "$oldBin;$commandDirectory;$beforePath"
    $found = Get-Command remote
    Assert ($found.Path -eq $legacyAlias) 'existing PowerShell PATH still resolves the old alias first'
    Assert ((& remote --status) -eq 'updated --status') 'PowerShell laid out with old PATH runs the current launcher'
    Push-Location -LiteralPath $retiredApp
    try {
        Assert ((& "$env:SystemRoot\System32\cmd.exe" /d /c 'remote --status') -eq 'updated --status') 'CMD in the old install folder runs the current launcher'
    } finally { Pop-Location }
} finally { $env:Path = $beforePath }
& $installCommand -CommandDirectory $commandDirectory -NoPathChange -RepairRegistered -SearchPath @($oldBin)
Assert (@(Get-ChildItem -LiteralPath $oldBin -Filter 'remote.bat.before-setup-*.bak').Count -eq 1) 'rerunning Update does not duplicate backups'

$caller = Join-Path $sandbox 'caller with relative path'
$relativeToolDir = Join-Path $caller 'old-tools'
New-Item -ItemType Directory -Path $relativeToolDir -Force | Out-Null
$relativeAlias = Join-Path $relativeToolDir 'remote.cmd'
$callerDrive = [IO.Path]::GetPathRoot($caller).TrimEnd('\')
$beforePath = $env:Path
try {
    foreach ($entry in 'old-tools', "${callerDrive}old-tools") {
        [IO.File]::WriteAllText($relativeAlias, ('@call "{0}\launch.cmd" --foreground %*' -f $retiredApp))
        $env:Path = "$entry;$commandDirectory;$beforePath"
        Push-Location -LiteralPath $caller
        try {
            $first = @(& "$env:SystemRoot\System32\where.exe" remote)[0]
            Assert ($first -eq $relativeAlias) "CMD finds the stale wrapper through PATH entry $entry"
        } finally { Pop-Location }
        $invalidPath = "$caller\bad|folder"
        & $installCommand -CommandDirectory $commandDirectory -NoPathChange -RepairRegistered -CallerDirectory $caller -SearchPath @($invalidPath, $entry)
        Assert ((Get-RemoteWrapperRoot $relativeAlias) -eq $fixtureApp) "Update finds the wrapper through PATH entry $entry"
        Push-Location -LiteralPath $caller
        try {
            Assert ((& "$env:SystemRoot\System32\cmd.exe" /d /c 'remote --status') -eq 'updated --status') "CMD runs the updated wrapper through PATH entry $entry"
        } finally { Pop-Location }
    }
} finally { $env:Path = $beforePath }
$rootRelative = $relativeToolDir.Substring([IO.Path]::GetPathRoot($relativeToolDir).Length - 1)
Assert ($relativeToolDir -in @(Get-RemoteSearchDirectories @() @($rootRelative) @($caller))) 'root-relative PATH is resolved on the caller drive'
Assert (@(Get-RemoteSearchDirectories @() @('\\example.invalid\share') @($caller)).Count -eq 0) 'UNC entries remain outside local launcher discovery'
$discovered = @(Get-RemoteSearchDirectories @() @($invalidPath, $relativeToolDir) @($caller))
Assert ($discovered.Count -eq 1 -and $discovered[0] -eq $relativeToolDir) 'one malformed PATH entry does not block subsequent valid entries'
Write-Host 'PASS: remote command quoting and argument forwarding without PATH modification.'

& {
    $fixtureProject=Split-Path $fixtureScripts -Parent
    $pyw=Join-Path $fixtureProject '.venv\Scripts\pythonw.exe'
    [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($pyw)) | Out-Null
    [IO.File]::WriteAllBytes($pyw,[byte[]]@())
    Copy-Item -LiteralPath (Join-Path $project 'scripts\install_console_agent.ps1') -Destination $fixtureScripts
    $me=[Security.Principal.WindowsIdentity]::GetCurrent()
    $oldAction=[pscustomobject]@{WorkingDirectory=$legacyRoot;Execute=(Join-Path $legacyRoot '.venv\Scripts\pythonw.exe');Arguments='-m pre_vnc.console_agent'}
    $agent=[pscustomobject]@{TaskName='PreVNC-ConsoleAgent';TaskPath='\';State='Disabled';Actions=@($oldAction);
        Principal=[pscustomobject]@{LogonType='Interactive';RunLevel='Limited';UserId=$me.User.Value}}
    function Get-ScheduledTask { param($TaskName,$TaskPath,$ErrorAction) return $agent }
    function New-ScheduledTaskAction { param($Execute,$Argument,$WorkingDirectory)
        Assert ($Execute -eq $pyw -and $Argument -eq '-m pre_vnc.console_agent' -and $WorkingDirectory -eq $fixtureProject) 'worker action points at new install'
        return $oldAction
    }
    function Set-ScheduledTask { param($TaskName,$TaskPath,$Action)
        Assert ($TaskName -eq $agent.TaskName -and $TaskPath -eq '\' -and $null -ne $Action) 'only exact task action rebound'
        $agent | Add-Member -NotePropertyName Rebound -NotePropertyValue $true
    }
    function Start-ScheduledTask { throw 'Disabled worker must not be started.' }
    & (Join-Path $fixtureScripts 'install_console_agent.ps1') -PreviousRoot $legacyRoot -PreserveLocalState
    Assert $agent.Rebound 'disabled matching task was retargeted'
    $agent.Principal.UserId='S-1-5-18'
    $blocked=$false
    try { & (Join-Path $fixtureScripts 'install_console_agent.ps1') -PreviousRoot $legacyRoot -PreserveLocalState }
    catch { $blocked=$_.Exception.Message.Contains('different installation') }
    Assert $blocked 'foreign worker is never migrated'
    $oldAction.WorkingDirectory=$fixtureProject
    $oldAction.Execute=$pyw
    $blocked=$false
    try { & (Join-Path $fixtureScripts 'install_console_agent.ps1') -PreserveLocalState }
    catch { $blocked=$_.Exception.Message.Contains('different Windows account') }
    Assert $blocked 'matching install path never transfers a different Windows account task'
}
Write-Host 'PASS: scheduled task relocation and foreign-task rejection (scheduler mocked).'

& {
    $SetupRoot = Join-Path $sandbox 'signed-acl'
    $module = Join-Path $SetupRoot 'pre_vnc\console_agent.py'
    $access = Join-Path $SetupRoot 'config\access-key.txt'
    foreach ($path in @($module,$access)) {
        [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($path)) | Out-Null
        [IO.File]::WriteAllText($path, 'disposable fixture')
        Set-PrivateFileAcl $path
    }
    $accessAcl = (Get-Acl -LiteralPath $access).Sddl
    @{files=@(@{path='pre_vnc/console_agent.py';sha256=(Get-FileHash -LiteralPath $module).Hash})} |
        ConvertTo-Json | Set-Content -LiteralPath (Join-Path $SetupRoot 'package-manifest.json')
    Assert-PackageIntegrity -RestoreProgramInheritance
    Assert (!(Get-Acl -LiteralPath $module).AreAccessRulesProtected) 'signed program file inherits its installed ACL'
    Assert ((Get-Acl -LiteralPath $access).Sddl -eq $accessAcl) 'signed program repair leaves the access key ACL intact'
}

if ($PackageRoot) {
    $SetupRoot = $PackageRoot
    Assert-SetupPlatform
    Assert-PackageIntegrity
    Write-Host 'PASS: actual extracted package and platform validation.'
}

# Record the entire setup sequence using mock external installers/commands.
# No host service, task, Python installation, or display setting is modified.
function Test-ExistingInstallation { return $false }
function Prepare-DependencyUpdate { $script:events.Add('update-preflight') }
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
function Test-SetupVenv([string]$Directory) { Test-Path -LiteralPath (Join-Path $Directory 'Scripts\python.exe') }
function Get-VerifiedDownload($Spec) {
    $script:events.Add('download:' + $Spec.file)
    $path = Join-Path $cache $Spec.file
    if ($Spec.file -like 'caddy_*.zip') {
        $stage = Join-Path $cache 'caddy-fixture'
        New-Item -ItemType Directory -Path $stage -Force | Out-Null
        [IO.File]::WriteAllText((Join-Path $stage 'caddy.exe'), 'fixture-caddy-never-executed')
        if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Force }
        Compress-Archive -LiteralPath (Join-Path $stage 'caddy.exe') -DestinationPath $path
    } else {
        [IO.File]::WriteAllText($path, 'fixture-only-never-executed')
    }
    return $path
}
function Invoke-DependencyInstaller([string]$Path, [string]$Arguments) {
    $script:events.Add('install:' + [IO.Path]::GetFileName($Path))
}
function Invoke-SetupCommand([string]$File, [string[]]$CommandArguments = @(), [hashtable]$NamedArguments = @{}) {
    $names = @($NamedArguments.Keys | ForEach-Object { '-' + $_ })
    $script:events.Add('command:' + [IO.Path]::GetFileName($File) + ':' + ((@($CommandArguments) + $names) -join ' '))
    if ($CommandArguments -contains 'pre_vnc.updater') {
        Assert ((Get-Location).Path -eq $SetupRoot) 'receipt command uses the installed target as working directory'
    }
    if ([IO.Path]::GetFileName($File) -eq 'install_streaming.ps1') {
        if ($script:simulateStreamingFailure) { throw 'simulated streaming installer failure' }
        if ($streamingPath -and !(Test-Path -LiteralPath $streamingPath)) {
            [IO.File]::WriteAllText($streamingPath, '{"enabled":true}')
        }
        $script:provisioned = $true
    }
    if ($CommandArguments -contains 'venv') {
        $directory = Join-Path $SetupRoot '.venv\Scripts'
        New-Item -ItemType Directory -Path $directory -Force | Out-Null
        New-Item -ItemType File -Path (Join-Path $directory 'python.exe') -Force | Out-Null
    }
}
Invoke-RemoteDesktopSetup
$eventsText = $script:events -join "`n"
foreach ($expected in @('install:python-3.12.10-amd64.exe', 'install:vc_redist.x64.exe', 'bootstrap.ps1:', 'install_streaming.ps1:', '-m pip install', 'launch.py --check', '-m pre_vnc.updater --record-install')) {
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

# Update uses the same pinned installers after preflight, but never re-asks for
# passwords, rewrites command ownership, or loses custom streaming preferences.
$UpdateOnly = $true
$PreVncOnly = $false
$streamingPath = Join-Path $sandbox 'config\streaming.json'
$customStreaming = [Text.UTF8Encoding]::new($false).GetBytes("{`"enabled`":true,`"fps`":120,`"bitrate_kbps`":40000,`"custom`":`"keep exact bytes`"}`r`n")
[IO.File]::WriteAllBytes($streamingPath, $customStreaming)
$privateAcl = (Get-Acl -LiteralPath $secretPath).Sddl
$script:provisioned = $false
$script:taskState = 'Missing'
function Get-ConsoleTaskState($Root) { $script:taskState }
function Invoke-SetupPythonProbe([string]$File, [string]$Code) {
    if ($Code.Contains("print('ready')")) {
        if ($script:provisioned) { return 'ready' }
        return
    }
    if (!(Test-Path -LiteralPath $streamingPath)) { return 'stream_unconfigured' }
    if (!(Get-Content $streamingPath -Raw | ConvertFrom-Json).enabled) { return 'stream_off' }
    if ($Code.Contains('streaming_digest') -or !$script:provisioned) { return 'sunshine_missing' }
    return 'healthy'
}

Remove-Item -LiteralPath (Join-Path $sandbox 'vendor\tools\caddy.exe'), (Join-Path $sandbox 'vendor\tools\caddy.sha256') -Force -ErrorAction SilentlyContinue
$script:events.Clear()
Invoke-RemoteDesktopSetup
$eventsText = $script:events -join "`n"
Assert (Test-Path -LiteralPath (Join-Path $sandbox 'vendor\tools\caddy.exe')) 'update installs Caddy for direct friend tunnels'
Assert ($eventsText.Contains('download:caddy_')) 'update downloads the pinned Caddy archive'
Assert ($script:events[0] -eq 'update-preflight') 'update preflights before pip or installers'
Assert ($eventsText.Contains('-m pip install')) 'Update refreshes Python requirements'
Assert ($eventsText.Contains('install_console_agent.ps1:-PreserveLocalState')) 'Update preserves console task and runtime ownership'
Assert ($eventsText.Contains('-PreserveLocalState')) 'Update preserves private ACLs'
Assert (!$eventsText.Contains('install_command.ps1')) 'Update does not rewrite another elevated account command alias'
Assert ($script:events[$script:events.Count-1].Contains('--record-install')) 'verified receipt is the last operation'
Assert ([Convert]::ToBase64String($customStreaming) -ceq [Convert]::ToBase64String([IO.File]::ReadAllBytes($streamingPath))) 'Update preserves custom streaming settings byte for byte'
Assert ([Convert]::ToBase64String($before) -ceq [Convert]::ToBase64String([IO.File]::ReadAllBytes($secretPath))) 'Update preserves password bytes'
Assert ((Get-Acl -LiteralPath $secretPath).Sddl -eq $privateAcl) 'Update keeps private ACL ownership'

$script:simulateStreamingFailure = $true
$script:events.Clear()
$rejected = $false
try { Invoke-RemoteDesktopSetup } catch { $rejected = $true }
Assert $rejected 'Update propagates installation failure'
Assert (!(($script:events -join "`n").Contains('--record-install'))) 'failed Update never records success'
Assert ([Convert]::ToBase64String($customStreaming) -ceq [Convert]::ToBase64String([IO.File]::ReadAllBytes($streamingPath))) 'failed Update restores custom settings'
$script:simulateStreamingFailure = $false

[IO.File]::WriteAllText($streamingPath, '{"enabled":false,"fps":120}')
$script:events.Clear()
Invoke-RemoteDesktopSetup
Assert (!(($script:events -join "`n").Contains('install_streaming.ps1'))) 'Update respects intentionally disabled streaming'
Assert (!(Get-Content -LiteralPath $streamingPath -Raw | ConvertFrom-Json).enabled) 'Update leaves streaming disabled'
$script:events.Clear()
$heldLock = [IO.File]::Open((Join-Path $sandbox 'logs\runtime\dependency-update.lock'), [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
$rejected = $false
try { Invoke-RemoteDesktopSetup } catch { $rejected = $_.Exception.Message.Contains('already in progress') }
finally { $heldLock.Dispose() }
Assert $rejected 'concurrent dependency installers are refused'
Assert ($script:events.Count -eq 0) 'concurrent installer did not reach pip or change task state'
$UpdateOnly = $false
$PreVncOnly = $false
Write-Host 'PASS: automatic dependency updates, settings/ACL preservation, disabled-streaming preference and interrupted-install safety (external installers mocked).'

# Start uses HealthOnly and exercises the same inspection and provisioning as UpdateOnly.
$HealthOnly = $true
$UpdateOnly = $false
Remove-Item -LiteralPath $streamingPath
$script:provisioned = $false
$script:taskState = 'Missing'
$script:events.Clear()
Invoke-RemoteDesktopUserUpdate
Assert ((Get-Content -LiteralPath $streamingPath -Raw | ConvertFrom-Json).enabled) 'Start enables fast desktop on a fresh clone'
Assert (($script:events -join "`n").Contains('install_streaming.ps1')) 'Start provisions missing vendor engines'
Assert (($script:events -join "`n").Contains('install_console_agent.ps1')) 'Start repairs the missing console task'
$script:taskState = 'Running'
function Test-NoVncFiles($Root) { return $true }
$script:events.Clear()
Invoke-RemoteDesktopUserUpdate
Assert ($script:events.Count -eq 0) 'healthy Start performs no installation'
$HealthOnly = $false


# Plain setup.cmd must upgrade installations from BEFORE receipt-based Update.
Set-Item -Path Function:\Test-ExistingInstallation -Value $detectExistingInstallation
Assert (Test-ExistingInstallation) 'legacy installation is detected from durable local state'
Assert (!(Test-Path -LiteralPath (Join-Path $sandbox 'config\update-state.json'))) 'legacy fixture has no new updater receipt'
[IO.File]::WriteAllBytes($streamingPath, $customStreaming)
$pairingPath = Join-Path $sandbox 'logs\runtime\engine-secrets.json'
[IO.File]::WriteAllText($pairingPath, '{"agent_token":"disposable-pairing-fixture"}')
$pairingBytes = [IO.File]::ReadAllBytes($pairingPath)
$script:events.Clear()
Invoke-RemoteDesktopSetup
$eventsText = $script:events -join "`n"
Assert ($script:events[0] -eq 'update-preflight') 'normal legacy setup checks quiescence before replacing components'
Assert ($eventsText.Contains('install_console_agent.ps1:-PreserveLocalState')) 'normal legacy setup preserves worker ownership'
Assert ($eventsText.Contains('--begin-install')) 'normal legacy setup guards interrupted upgrades'
Assert ($eventsText.Contains('install_command.ps1')) 'normal legacy setup adds the new remote command'
Assert ([Convert]::ToBase64String($customStreaming) -ceq [Convert]::ToBase64String([IO.File]::ReadAllBytes($streamingPath))) 'normal legacy setup retains ALL custom preferences exactly'
Assert ([Convert]::ToBase64String($before) -ceq [Convert]::ToBase64String([IO.File]::ReadAllBytes($secretPath))) 'normal legacy setup retains password bytes'
Assert ((Get-Acl -LiteralPath $secretPath).Sddl -eq $privateAcl) 'normal legacy setup preserves existing private permissions'
Assert ([Convert]::ToBase64String($pairingBytes) -ceq [Convert]::ToBase64String([IO.File]::ReadAllBytes($pairingPath))) 'normal legacy setup does not replace pairing keys'

$script:simulateStreamingFailure = $true
$rejected = $false
try { Invoke-RemoteDesktopSetup } catch { $rejected = $true }
Assert $rejected 'normal legacy setup propagates failed component replacement'
Assert ([Convert]::ToBase64String($customStreaming) -ceq [Convert]::ToBase64String([IO.File]::ReadAllBytes($streamingPath))) 'normal legacy setup preserves preferences even if replacement fails'
$script:simulateStreamingFailure = $false
[IO.File]::WriteAllText($streamingPath, '{"enabled":false,"fps":120,"custom":"legacy disabled"}')
$script:events.Clear()
Invoke-RemoteDesktopSetup
Assert (!(($script:events -join "`n").Contains('install_streaming.ps1'))) 'normal legacy setup retains intentionally disabled streaming'
Assert ((Get-Content -LiteralPath $streamingPath -Raw | ConvertFrom-Json).custom -eq 'legacy disabled') 'normal legacy setup retains unknown future/custom fields'
Write-Host 'PASS: normal setup upgrades pre-updater versions without resetting password, preferences, pairing or permissions (external installers mocked).'

# Exercise the real update preflight with fake process/task inventories only.
$script:fakeProcesses = @()
$script:fakeTaskRoot = $sandbox
$script:stoppedTasks = 0
function Get-CimInstance { param($ClassName) return $script:fakeProcesses }
function Get-ScheduledTask {
    param($TaskName,$TaskPath)
    if ($TaskName -ne 'PreVNC-ConsoleAgent') { return $null }
    if ($null -eq $script:fakeTaskRoot) { return $null }
    return [pscustomobject]@{State=$script:fakeTaskState; Actions=@([pscustomobject]@{WorkingDirectory=$script:fakeTaskRoot})}
}
function Stop-ScheduledTask { param($TaskName) $script:stoppedTasks++; $script:fakeTaskState='Ready' }
$script:fakeTaskState='Running'
& $prepareDependencyUpdate
Assert ($script:stoppedTasks -eq 1) 'preflight stops only the owned idle console task'
$script:fakeTaskRoot = Join-Path $sandbox 'different-installation'
$rejected = $false
try { & $prepareDependencyUpdate } catch { $rejected = $true }
Assert $rejected 'preflight refuses another installation console task'
Assert ($script:stoppedTasks -eq 1) 'foreign console task was not stopped'
$script:fakeTaskRoot = $null
$script:fakeProcesses = @([pscustomobject]@{Name='python.exe'; ExecutablePath=(Join-Path $sandbox '.venv\Scripts\python.exe'); CommandLine='python.exe launch.py'})
$rejected = $false
try { & $prepareDependencyUpdate } catch { $rejected = $true }
Assert $rejected 'preflight refuses other menus holding Python libraries'
$script:fakeProcesses = @([pscustomobject]@{Name='python.exe'; ExecutablePath=(Join-Path $sandbox '.venv\Scripts\python.exe'); CommandLine='python.exe launch.py --worker'})
$rejected = $false
try { & $prepareDependencyUpdate } catch { $rejected = $true }
Assert $rejected 'preflight refuses a live supervisor even if control is unresponsive'
$script:fakeProcesses = @([pscustomobject]@{Name='DisplayGuardV3.exe'; ExecutablePath=(Join-Path $sandbox 'vendor\display-helper\DisplayGuardV3.exe'); CommandLine='DisplayGuardV3.exe'})
$rejected = $false
try { & $prepareDependencyUpdate } catch { $rejected = $true }
Assert $rejected 'preflight refuses active native display recovery'
$script:fakeProcesses = @([pscustomobject]@{Name='python.exe'; ExecutablePath='C:\Python312\python.exe'; CommandLine=('python.exe "{0}"' -f (Join-Path $sandbox 'launch.py'))})
$rejected = $false
try { & $prepareDependencyUpdate } catch { $rejected = $true }
Assert $rejected 'preflight detects a legacy foreground launcher using system Python'
$script:fakeProcesses = @()
$script:fakeTaskRoot = $sandbox
$script:fakeTaskState = 'Disabled'
& $prepareDependencyUpdate
Assert ($script:stoppedTasks -eq 1) 'disabled task remains disabled and does not cause an infinite wait'
Write-Host 'PASS: owned-worker quiescence and live-process/foreign-task refusal (Windows inventories mocked).'

$script:exitingWorker = [pscustomobject]@{Name='python.exe'; ProcessId=4100
    ExecutablePath=(Join-Path $sandbox '.venv\Scripts\python.exe'); CommandLine='python.exe launch.py --worker'}
$script:workerPolls = 0
function Get-CimInstance {
    param($ClassName, $OperationTimeoutSec)
    $script:workerPolls++
    if ($script:workerPolls -eq 1) { return $script:exitingWorker }
    return $script:fakeProcesses
}
Wait-UserUpdateBridgeExit ($sandbox.TrimEnd('\') + '\') -Seconds 3
Assert ($script:workerPolls -eq 2) 'dependency update waits for the exiting bridge instead of failing immediately'
$script:fakeProcesses = @($script:exitingWorker)
$refused = $false
try { Wait-UserUpdateBridgeExit ($sandbox.TrimEnd('\') + '\') -Seconds 0 }
catch { $refused = $_.Exception.Message -match 'still running .*python\.exe.*4100' }
Assert $refused 'a live bridge still blocks dependency changes and the error names it'
$script:fakeProcesses = @()

# Exercise real directory moves inside the disposable fixture, including a
# failed rebuild. Nothing outside the fixture should move.
$oldMarker=Join-Path $sandbox '.venv\stale-runtime.txt'
[IO.File]::WriteAllText($oldMarker,'legacy-only')
$transaction=Move-OldComponents
Assert (!(Test-Path -LiteralPath $oldMarker)) 'stale runtime is out of the live install before rebuilding'
Assert ((Get-Content -LiteralPath (Join-Path $transaction.Backup '.venv\stale-runtime.txt') -Raw) -eq 'legacy-only') 'old runtime is recoverable'
New-Item -ItemType Directory -Path (Join-Path $sandbox '.venv') | Out-Null
[IO.File]::WriteAllText((Join-Path $sandbox '.venv\failed-output.txt'),'new incomplete output')
Restore-CleanComponents $transaction
Assert ((Get-Content -LiteralPath $oldMarker -Raw) -eq 'legacy-only') 'rollback restores old runtime'
Assert (Test-Path -LiteralPath (Join-Path $transaction.Failed '.venv\failed-output.txt')) 'failed output is out of the restored runtime'
Assert ((Get-Acl -LiteralPath $secretPath).Sddl -eq $privateAcl) 'component rollback does not touch private configuration'
Write-Host 'PASS: actual clean component replacement and rollback directory moves.'
Write-Host 'All setup tests passed; no host services or scheduled tasks were changed.'
# The failure-propagation test intentionally invokes native exit 7. Do not let
# that stale native exit status make a successful PowerShell CI step fail.
$global:LASTEXITCODE = 0
