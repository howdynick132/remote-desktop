# Requires Windows PowerShell 5.1, supplied with Windows 11.
[CmdletBinding()]
param([switch]$CheckOnly, [switch]$PreVncOnly, [switch]$ElevatedChild, [switch]$UpdateOnly, [switch]$RepairStreaming, [switch]$RepairCommand,
      [switch]$HealthOnly, [switch]$CheckHealth, [int]$WaitForPid = 0,[string]$InstallRoot='', [string]$InvokingUserSid='')

$ErrorActionPreference = 'Stop'
# setup.cmd can inherit PowerShell 7's module path over SSH. Load the inbox
# Windows PowerShell modules first in this process (no registry/profile edit).
if ($PSVersionTable.PSVersion.Major -eq 5) {
    $env:PSModulePath = (Join-Path $PSHOME 'Modules') + ';' + $env:PSModulePath
}
$SetupRoot = $PSScriptRoot
$SetupImportRoot=$PSScriptRoot
$SetupLaunchDirectory=(Get-Location).ProviderPath
$PreviousInstall=$null
. (Join-Path $SetupImportRoot 'scripts\remote_paths.ps1')

function Find-LegacyInstall([string]$ShimPath='', [string[]]$SearchPath) {
    $explicitShim=[bool]$ShimPath
    if(!$ShimPath){$ShimPath=Join-Path $env:LOCALAPPDATA 'RemoteDesktop\bin\remote.cmd'}
    $candidates=@()
    $wrappers = @($ShimPath)
    if (!$explicitShim) {
        $wrappers += [IO.Path]::ChangeExtension($ShimPath, 'bat')
        $locations=@([Environment]::GetFolderPath('UserProfile'), (Get-Location).ProviderPath,
            $SetupLaunchDirectory, $env:REMOTE_DESKTOP_COMMAND_DIRECTORY)
        if (!$PSBoundParameters.ContainsKey('SearchPath')) {
            $SearchPath=@($env:Path,[Environment]::GetEnvironmentVariable('Path','Machine'),[Environment]::GetEnvironmentVariable('Path','User'))
        }
        foreach ($dir in (Get-RemoteSearchDirectories $locations $SearchPath $locations)) {
            $wrappers += (Join-Path $dir 'remote.cmd'), (Join-Path $dir 'remote.bat')
        }
    }
    foreach ($wrapper in ($wrappers | Select-Object -Unique)) {
        $found = Get-RemoteWrapperRoot $wrapper
        if ($found) { $candidates += $found }
    }
    if(!$explicitShim){
        $task=Get-ScheduledTask -TaskName 'PreVNC-ConsoleAgent' -TaskPath '\' -ErrorAction SilentlyContinue
        if($task){$candidates+= @($task.Actions|Where-Object {$_.WorkingDirectory}|ForEach-Object {[IO.Path]::GetFullPath($_.WorkingDirectory)})}
    }
    $valid=@($candidates|Select-Object -Unique|Where-Object {
        (Test-Path -LiteralPath (Join-Path $_ 'launch.py')) -and
        (Test-LegacyPreferences $_)
    })
    if($valid.Count -gt 1 -and !$explicitShim){
        $homeRoot=Join-Path ([Environment]::GetFolderPath('UserProfile')) 'remotedesktop'
        $marker=Join-Path $homeRoot 'config\profile-install-origin.txt'
        if ($valid -contains $homeRoot -and (Test-Path -LiteralPath $marker -PathType Leaf)) {
            Assert-PlainSetupPath $marker
            $origin=[IO.File]::ReadAllText($marker)
            if ($valid.Count -eq 2 -and $valid -contains $origin) {
                if ($task -and (Test-RelocationTask $task $origin)) { return $origin }
                if ((Get-RemoteWrapperRoot $ShimPath) -eq $homeRoot -and (!$task -or (Test-RelocationTask $task $homeRoot))) { return $homeRoot }
            }
        }
        foreach ($root in $valid) {
            if (Test-RelocationTask $task $root) { return $root }
        }
        $registered = Get-RemoteWrapperRoot $ShimPath
        if ($registered -and $registered -in $valid) { return $registered }
    }
    if($valid.Count -gt 1){throw 'Multiple previous installations found. Rerun setup.cmd -InstallRoot with the folder to import.'}
    if($valid.Count -eq 1){return $valid[0]}
    return $null
}

function Test-LegacyPreferences([string]$Folder) {
    return ((Test-Path -LiteralPath (Join-Path $Folder 'config\private.txt') -PathType Leaf) -or
        (Test-Path -LiteralPath (Join-Path $Folder 'config\access-key.txt') -PathType Leaf))
}

function Get-ProfileInstallPlan([string]$ProfileDirectory = [Environment]::GetFolderPath('UserProfile')) {
    $destination = Join-Path $ProfileDirectory 'remotedesktop'
    $legacy = if ($InstallRoot) { [IO.Path]::GetFullPath($InstallRoot).TrimEnd('\') } else { Find-LegacyInstall }
    if (Test-LegacyPreferences $SetupRoot) {
        if ($legacy -and $legacy -ne $SetupRoot -and $SetupRoot -ne $destination) { throw 'Two installs contain settings. Use a clean extracted ZIP.' }
        if (!$legacy) { $legacy=$SetupRoot }
    }
    $hasPrevious = Test-LegacyPreferences $destination
    if (!$legacy -and $hasPrevious) { $legacy=$destination }
    [pscustomobject]@{Destination=$destination; Legacy=$legacy; Previous=$(if ($legacy -and $legacy -ne $destination) {$legacy});
        Overlay=($hasPrevious -and $SetupRoot -ne $destination)}
}

function Test-DeveloperCheckout([string]$Path) {
    # A Git clone is either this folder or, in the shared mac/ + windows/
    # repository, the windows folder inside it.
    if (Test-Path -LiteralPath (Join-Path $Path '.git')) { return $true }
    $parent = Split-Path -Parent $Path
    return ((Split-Path -Leaf $Path) -ieq 'windows' -and $parent -and
            (Test-Path -LiteralPath (Join-Path $parent '.git')))
}

function Import-LegacyState([string]$Previous) {
    # Copy what the previous install kept next to its code. Never overwrite a file
    # that already exists here, and never touch the previous folder. The login
    # password is only imported when the VNC server has no password of its own.
    $names = @('config\access-key.txt','config\streaming.json','config\turn.private.json',
        'config\terminal-settings.json','config\access-revocations.json','config\vnc-compat.private.json',
        'logs\runtime\engine-secrets.json','logs\runtime\moonlight-config.json','logs\runtime\moonlight-data.json',
        'logs\runtime\sunshine-state.json','logs\runtime\sunshine.conf','logs\runtime\sunshine-apps.json',
        'logs\runtime\sunshine-key.pem','logs\runtime\sunshine-cert.pem','logs\runtime\pairing.bin')
    if (!(Test-VncPasswordSet)) { $names = @('config\private.txt') + $names }
    $copied = 0
    foreach ($relative in $names) {
        $from = Join-Path $Previous $relative
        $to = Join-Path $SetupRoot $relative
        if (!(Test-Path -LiteralPath $from -PathType Leaf) -or (Test-Path -LiteralPath $to)) { continue }
        Assert-PlainSetupPath $from
        Assert-PlainSetupPath $to
        [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($to)) | Out-Null
        [IO.File]::Copy($from, $to)
        Set-PrivateFileAcl $to
        $copied++
    }
    Write-Host "Kept $copied setting file(s) from the previous install. VNC settings stay in C:\ProgramData\UltraVNC and are merged, not replaced."
}

function Initialize-CheckoutInstall {
    # Someone cloned the repository and ran setup. Find what an older install left
    # behind (an older ZIP install, or a pre-split clone), keep its settings, and
    # take over the console task it registered instead of refusing.
    $root = $SetupRoot.TrimEnd('\')
    $legacy = $null
    if ($InstallRoot) { $legacy = [IO.Path]::GetFullPath($InstallRoot).TrimEnd('\') }
    elseif (!(Test-LegacyPreferences $SetupRoot)) { $legacy = Find-LegacyInstall }
    if ($legacy -and $legacy -ne $root) {
        Assert-PlainSetupPath $legacy
        if (!(Test-Path -LiteralPath (Join-Path $legacy 'launch.py') -PathType Leaf)) { throw "Not a Remote Desktop folder: $legacy" }
        $script:PreviousInstall = $legacy
        Write-Host "Found the previous install at $legacy. Nothing there is changed or deleted."
        & { $SetupRoot = $legacy; Prepare-DependencyUpdate }
        Import-LegacyState $legacy
    }
    $task = Get-ScheduledTask -TaskName 'PreVNC-ConsoleAgent' -TaskPath '\' -ErrorAction SilentlyContinue
    $directory = if ($task) { @($task.Actions | Where-Object { $_.WorkingDirectory } | ForEach-Object { $_.WorkingDirectory.TrimEnd('\') })[0] }
    if ($task -and $directory -and $directory -ne $root -and $directory -ne $script:PreviousInstall) {
        if (Test-RelocationTask $task $directory) {
            $script:PreviousInstall = $directory
            Write-Host "Taking over the console task from $directory."
        }
        elseif (!(Test-Path -LiteralPath (Join-Path $directory 'launch.py') -PathType Leaf)) {
            Write-Host "The old console task points at a folder that no longer holds Remote Desktop ($directory). Replacing it."
            if ($task.State -in @('Running','Queued')) { Stop-ScheduledTask -InputObject $task }
            Unregister-ScheduledTask -InputObject $task -Confirm:$false
        }
        else { throw "The console task belongs to a different running install ($directory). Rerun: setup -InstallRoot ""$directory""" }
    }
}

function Initialize-ProfileHome([string]$Destination, [string]$Previous) {
    Assert-SetupPlatform
    Assert-PackageIntegrity
    Assert-PlainSetupPath $Destination
    $inventoryName = 'package-manifest.json'
    $manifest = Get-Content -LiteralPath (Join-Path $SetupRoot $inventoryName) -Raw | ConvertFrom-Json
    if ($Previous) {
        Assert-PlainSetupPath $Previous
        if ((Test-DeveloperCheckout $Previous) -or
            !(Test-Path -LiteralPath (Join-Path $Previous 'launch.py') -PathType Leaf) -or
            !(Test-LegacyPreferences $Previous)) {
            throw 'The previous folder is not a packaged Remote Desktop installation. Developer checkouts are left in place.'
        }
        $oldMeta = Join-Path $Previous 'project.json'
        if (Test-Path -LiteralPath $oldMeta) {
            $old = Get-Content -LiteralPath $oldMeta -Raw | ConvertFrom-Json
            $new = Get-Content -LiteralPath (Join-Path $SetupRoot 'project.json') -Raw | ConvertFrom-Json
            if ([version]$old.version -gt [version]$new.version) { throw 'Refusing to install an older version.' }
        }
    }
    if (!$Previous -and (Get-ScheduledTask -TaskName 'PreVNC-ConsoleAgent' -TaskPath '\' -ErrorAction SilentlyContinue)) {
        throw 'An existing console task could not be matched to a prior installation. Specify its old folder with -InstallRoot. Nothing replaced.'
    }
    if (Test-Path -LiteralPath $Destination) {
        if (Test-DeveloperCheckout $Destination) { throw 'Refusing to overwrite a developer checkout.' }
        if ($Previous -and $Previous -ne $Destination) {
            $marker = Join-Path $Destination 'config\profile-install-origin.txt'
            Assert-PlainSetupPath $marker
            if (!(Test-Path -LiteralPath $marker -PathType Leaf) -or [IO.File]::ReadAllText($marker) -ne $Previous) {
                throw 'The destination and a separate installation both exist. Nothing merged. Extract the ZIP outside the destination and resolve the folder conflict first.'
            }
        }
        if ($Destination -eq $SetupRoot -or ((Test-Path -LiteralPath (Join-Path $Destination 'launch.py')) -and
            (Test-LegacyPreferences $Destination))) { return }
        $inventory = Join-Path $Destination $inventoryName
        if ((Test-Path -LiteralPath $inventory -PathType Leaf) -and
            (Get-FileHash -LiteralPath $inventory).Hash -eq (Get-FileHash -LiteralPath (Join-Path $SetupRoot $inventoryName)).Hash) {
            & { $SetupRoot=$Destination; Assert-PackageIntegrity }
            return
        }
        throw "The destination already exists and is not a recognized install: $Destination. Nothing overwritten."
    }
    if ($Previous) { & { $SetupRoot=$Previous; Prepare-DependencyUpdate } }
    $stage = Join-Path ([IO.Path]::GetDirectoryName($Destination)) ('.remotedesktop-install-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $stage -ErrorAction Stop | Out-Null
    try {
        # Deny broad inherited access before copying any local credentials.
        $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
        & "$env:SystemRoot\System32\icacls.exe" $stage /inheritance:r /grant:r ('*' + $sid + ':(OI)(CI)F') '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' | Out-Null
        if ($LASTEXITCODE) { throw 'Could not protect the staging directory.' }
        foreach ($entry in $manifest.files) {
            if ([IO.Path]::IsPathRooted($entry.path) -or $entry.path -match '(^|[\\/])\.\.([\\/]|$)|:') {
                throw 'Refusing non-relative package path.'
            }
            $from = Join-Path $SetupRoot $entry.path
            $to = Join-Path $stage $entry.path
            [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($to)) | Out-Null
            [IO.File]::Copy($from, $to)
        }
        [IO.File]::Copy((Join-Path $SetupRoot $inventoryName), (Join-Path $stage $inventoryName))
        if ($Previous) {
            foreach ($rel in @('config\private.txt','config\access-key.txt','config\streaming.json','config\turn.private.json','config\vnc-compat.private.json','config\update-access.json',
                  'logs\runtime\engine-secrets.json','logs\runtime\moonlight-config.json','logs\runtime\moonlight-data.json','logs\runtime\sunshine-state.json',
                  'logs\runtime\sunshine.conf','logs\runtime\sunshine-apps.json','logs\runtime\sunshine-key.pem','logs\runtime\sunshine-cert.pem','logs\runtime\pairing.bin')) {
                $from = Join-Path $Previous $rel
                Assert-PlainSetupPath $from
                if (!(Test-Path -LiteralPath $from -PathType Leaf)) { continue }
                $to = Join-Path $stage $rel
                if ($rel -eq 'config\access-key.txt' -and (Test-Path -LiteralPath $to)) { continue }
                if ($rel -eq 'config\update-access.json' -and (Test-Path -LiteralPath $to) -and
                    (Get-FileHash -LiteralPath $to).Hash -ne (Get-FileHash -LiteralPath $from).Hash) {
                    $manifest.files = @($manifest.files | Where-Object path -ne 'config/update-access.json')
                    [IO.File]::WriteAllText((Join-Path $stage $inventoryName), ($manifest | ConvertTo-Json -Depth 8))
                }
                [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($to)) | Out-Null
                [IO.File]::Copy($from,$to,$true)
                if ($rel -eq 'config\access-key.txt') { Set-PrivateFileAcl $to }
            }
            [IO.File]::WriteAllText((Join-Path $stage 'config\profile-install-origin.txt'), $Previous)
        }
        & { $SetupRoot=$stage; Assert-PackageIntegrity }
        [IO.Directory]::Move($stage,$Destination)
    } catch { throw "Profile installation did not finish. Original files were kept. Staging folder: $stage. $($_.Exception.Message)" }
}

function Test-Administrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    return ([Security.Principal.WindowsPrincipal]$identity).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Assert-SetupPlatform {
    $os = Get-CimInstance Win32_OperatingSystem
    if ([int]$os.BuildNumber -lt 22000 -or $os.ProductType -ne 1) {
        throw 'This package requires Windows 11.'
    }
    $architecture = [Environment]::GetEnvironmentVariable('PROCESSOR_ARCHITECTURE', 'Machine')
    if ($architecture -ne 'AMD64' -or -not [Environment]::Is64BitProcess) {
        throw 'This package requires x64 Windows 11. Windows on ARM is not supported.'
    }
    if ($SetupRoot.StartsWith('\\')) {
        throw 'Extract the zip to a local NTFS drive before running setup.'
    }
    $drive = [IO.DriveInfo]::new([IO.Path]::GetPathRoot($SetupRoot))
    if ($drive.DriveFormat -ne 'NTFS') {
        throw 'Extract the zip to an NTFS drive so private files can have Windows access permissions.'
    }
}

function Assert-PackageIntegrity {
    param([switch]$RestoreProgramInheritance)
    Assert-PlainSetupPath $SetupRoot
    $manifestPath = Join-Path $SetupRoot 'package-manifest.json'
    if (!(Test-Path -LiteralPath $manifestPath)) {
        # Git clones and GitHub source ZIPs have no generated release manifest.
        # Dependency archives remain checksum-pinned in both installation modes.
        foreach ($required in @('project.json','launch.py','config\setup.lock.json','scripts\bootstrap.ps1','scripts\install_novnc.ps1')) {
            if (!(Test-Path -LiteralPath (Join-Path $SetupRoot $required) -PathType Leaf)) { throw "Incomplete source installation: $required" }
        }
        Write-Host 'Source checkout detected. Downloaded dependencies will be checksum-verified.'
        return
    }
    Assert-PlainSetupPath $manifestPath
    $manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
    $prefix = [IO.Path]::GetFullPath($SetupRoot).TrimEnd('\') + '\'
    $publicFiles = @('launch.py','launch.cmd','setup.ps1','setup.cmd','project.json','requirements.txt','vendor-lock.json',
        'README.txt','THIRD_PARTY_NOTICES.txt','config/update-signing-public.pem','config/private.example.txt',
        'config/streaming.example.json','config/ultravnc.ini.template','config/setup.lock.json','vendor/streaming.lock.json')
    $program = [Collections.Generic.List[string]]::new()
    $program.Add($manifestPath)
    foreach ($entry in $manifest.files) {
        $path = [IO.Path]::GetFullPath((Join-Path $SetupRoot $entry.path))
        if (!$path.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
            throw 'Invalid path in package manifest.'
        }
        Assert-PlainSetupPath $path
        if (!(Test-Path -LiteralPath $path -PathType Leaf)) { throw "Package file missing: $($entry.path)" }
        if ((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ne $entry.sha256) {
            throw "Package file changed or damaged: $($entry.path). Extract a fresh copy of the zip."
        }
        if ($entry.path -in $publicFiles -or
            $entry.path -match '^(pre_vnc|scripts|native|web|vendor/noVNC)/(?:[\w.-]+/)*[\w.-]+$' -and
            $entry.path -notmatch '(^|/)\.{1,2}(/|$)') {
            $program.Add($path)
        }
    }
    if ($RestoreProgramInheritance) {
        # The pre-0.5.17 updater moved verified program files out of its private
        # staging directory. The limited console task needs their destination ACL.
        foreach ($path in $program) {
            & "$env:SystemRoot\System32\icacls.exe" $path /reset /q | Out-Null
            if ($LASTEXITCODE -ne 0) { throw 'Could not restore inherited permissions on the signed program files.' }
        }
    }
    Write-Host "Package integrity verified ($($manifest.files.Count) files)."
}

function Copy-PinnedArchiveEntry($Spec, [string]$Archive, [string]$Destination) {
    if ((Get-FileHash -LiteralPath $Archive -Algorithm SHA256).Hash -ne $Spec.archive_sha256) {
        throw 'The published dependency archive failed its SHA-256 check.'
    }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $zip = [IO.Compression.ZipFile]::OpenRead($Archive)
    try {
        $entry = $zip.GetEntry($Spec.archive_entry)
        if (!$entry -or $entry.Length -le 0 -or $entry.Length -gt 64MB) {
            throw 'The published dependency archive does not contain the pinned installer.'
        }
        $entryStream = $entry.Open()
        try {
            $output = [IO.File]::Open($Destination, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write)
            try { $entryStream.CopyTo($output) } finally { $output.Dispose() }
        } finally { $entryStream.Dispose() }
    } finally { $zip.Dispose() }
}

function Get-VerifiedDownload($Spec) {
    $directory = Join-Path $SetupRoot 'vendor\installers'
    New-Item -ItemType Directory -Path $directory -Force | Out-Null
    $path = Join-Path $directory $Spec.file
    $verified = (Test-Path -LiteralPath $path -PathType Leaf) -and
        ((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -eq $Spec.sha256)
    if (!$verified) {
        if (!$Spec.url -and !$Spec.archive_url) { throw "Bundled installer missing or damaged: $($Spec.file). Extract the complete zip." }
        Write-Host "Downloading $($Spec.file)..."
        $partial = "$path.$([guid]::NewGuid().ToString('N')).partial"
        try {
            $fromArchive = $false
            if ($Spec.archive_url) {
                $archive = "$partial.zip"
                try {
                    Invoke-WebRequest -UseBasicParsing -Uri $Spec.archive_url -OutFile $archive -TimeoutSec 90
                    Copy-PinnedArchiveEntry $Spec $archive $partial
                    if ((Get-FileHash -LiteralPath $partial -Algorithm SHA256).Hash -ne $Spec.sha256) {
                        throw 'The extracted installer failed its SHA-256 check.'
                    }
                    $fromArchive = $true
                }
                catch {
                    if ([IO.File]::Exists($partial)) { [IO.File]::Delete($partial) }
                    Write-Warning "The pinned release copy of $($Spec.file) was unavailable. Trying the vendor download."
                }
                finally { if ([IO.File]::Exists($archive)) { [IO.File]::Delete($archive) } }
            }
            if (!$fromArchive) {
                if (!$Spec.url) { throw "No verified download was available for $($Spec.file)." }
                Invoke-WebRequest -UseBasicParsing -Uri $Spec.url -OutFile $partial -TimeoutSec 90
                if ((Get-FileHash -LiteralPath $partial -Algorithm SHA256).Hash -ne $Spec.sha256) {
                    throw "Download checksum failed: $($Spec.file). Nothing from this download was executed."
                }
            }
            if ([IO.File]::Exists($path)) { [IO.File]::Replace($partial,$path,[NullString]::Value) }
            else { [IO.File]::Move($partial,$path) }
        }
        finally { if ([IO.File]::Exists($partial)) { [IO.File]::Delete($partial) } }
    }
    if ((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ne $Spec.sha256) {
        throw "Installer checksum failed: $($Spec.file). Remove this cached installer and rerun setup."
    }
    if ($Spec.publisher) {
        $signature = Get-AuthenticodeSignature -LiteralPath $path
        $publisher = 'CN=' + [regex]::Escape($Spec.publisher) + '(,|$)'
        if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch $publisher) {
            throw "Installer publisher verification failed: $($Spec.file)."
        }
    }
    return $path
}

function Invoke-DependencyInstaller([string]$Path, [string]$Arguments) {
    $process = Start-Process -FilePath $Path -ArgumentList $Arguments -WindowStyle Hidden -Wait -PassThru
    if ($process.ExitCode -notin @(0, 1638, 3010)) {
        throw "Dependency installer failed: $([IO.Path]::GetFileName($Path)) (exit $($process.ExitCode))."
    }
    if ($process.ExitCode -eq 3010) { Write-Warning 'Windows requested a restart. Restart after setup before testing remote access.' }
}

function Invoke-SetupCommand([string]$File, [string[]]$CommandArguments = @(), [hashtable]$NamedArguments = @{}) {
    $global:LASTEXITCODE = 0
    & $File @NamedArguments @CommandArguments | Out-Host
    if ($LASTEXITCODE -ne 0) {
        throw "$([IO.Path]::GetFileName($File)) failed (exit $LASTEXITCODE). Check the message above and rerun setup."
    }
}

function Invoke-SetupPythonProbe([string]$File, [string]$Code, [switch]$Launcher) {
    $info = New-Object Diagnostics.ProcessStartInfo
    $info.FileName = $File
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $info.StandardOutputEncoding = [Text.Encoding]::UTF8
    $info.Arguments = '-I -X utf8 -c "' + $Code + '"'
    if ($Launcher) { $info.Arguments = '-3.12 ' + $info.Arguments }
    $process = $null
    try {
        $process = [Diagnostics.Process]::Start($info)
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        if (!$process.WaitForExit(10000)) {
            $process.Kill()
            return
        }
        if ($process.ExitCode -eq 0 -and $stdout.Wait(1000) -and $stderr.Wait(1000)) {
            return $stdout.Result.TrimEnd("`r", "`n")
        }
    }
    catch { return } # Missing or broken interpreters are skipped during discovery.
    finally { if ($process) { $process.Dispose() } }
}

function Find-SetupPython {
    $candidates = @(
        (Join-Path $env:ProgramFiles 'Python312\python.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe')
    )
    $check = 'import sys, struct; assert sys.version_info[:2] == (3, 12) and struct.calcsize(''P'') == 8; '
    $baseCheck = $check + 'assert sys.prefix == sys.base_prefix; print(sys.executable)'
    $launcher = Get-Command py.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($launcher) {
        $found = Invoke-SetupPythonProbe $launcher.Source $baseCheck -Launcher
        if ($found) { $candidates = @($found) + $candidates }
    }
    $candidates += @(Get-Command python.exe -CommandType Application -All -ErrorAction SilentlyContinue |
        Where-Object { $_.Source -notmatch '\\WindowsApps\\' } | Select-Object -ExpandProperty Source)
    foreach ($candidate in ($candidates | Select-Object -Unique)) {
        if (!(Test-Path -LiteralPath $candidate -PathType Leaf)) { continue }
        $directory = Split-Path -Parent $candidate
        $parent = Split-Path -Parent $directory
        if ((Test-Path -LiteralPath (Join-Path $directory 'pyvenv.cfg')) -or
            ($parent -and (Test-Path -LiteralPath (Join-Path $parent 'pyvenv.cfg')))) { continue }
        if (Invoke-SetupPythonProbe $candidate $baseCheck) { return $candidate }
    }
    return $null
}

function Test-SetupVenv([string]$Directory) {
    $config = Join-Path $Directory 'pyvenv.cfg'
    $python = Join-Path $Directory 'Scripts\python.exe'
    foreach ($path in @($config, $python)) {
        if (!(Test-Path -LiteralPath $path -PathType Leaf)) { return $false }
        Assert-PlainSetupPath $path
    }
    $homeLine = Get-Content -LiteralPath $config -Encoding UTF8 | Where-Object { $_ -match '^\s*home\s*=' } | Select-Object -First 1
    if (!$homeLine) { return $false }
    $homePath = ($homeLine -split '=', 2)[1].Trim()
    if (!$homePath -or ![IO.Path]::IsPathRooted($homePath) -or
        !(Test-Path -LiteralPath (Join-Path $homePath 'python.exe') -PathType Leaf)) { return $false }
    $prefix = Invoke-SetupPythonProbe $python ('import sys, struct; assert sys.prefix != sys.base_prefix and ' +
        'sys.version_info[:2] == (3, 12) and struct.calcsize(''P'') == 8; print(sys.prefix)')
    return ($prefix -eq $Directory)
}

function Get-SetupBasePython([switch]$PerUser) {
    $python = Find-SetupPython
    if (!$python) {
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        $pin = (Get-Content -LiteralPath (Join-Path $SetupRoot 'config\setup.lock.json') -Raw | ConvertFrom-Json).python
        $installer = Get-VerifiedDownload $pin
        $scope = if ($PerUser) { 'InstallAllUsers=0 PrependPath=0 Include_launcher=0' }
            else { 'InstallAllUsers=1 PrependPath=1 Include_launcher=1 InstallLauncherAllUsers=1' }
        Invoke-DependencyInstaller $installer "/quiet $scope Include_pip=1 Include_test=0 Include_doc=0 Shortcuts=0"
        $python = Find-SetupPython
        if (!$python) { throw 'Python 3.12 x64 was not found after installation. Restart Windows if requested, then rerun setup.' }
    }
    return $python
}

function New-SetupVenv([string]$Directory, [string]$BasePython) {
    Assert-PlainSetupPath $Directory
    if (Test-Path -LiteralPath $Directory) { Remove-Item -LiteralPath $Directory -Recurse -Force }
    Invoke-SetupCommand $BasePython @('-I', '-m', 'venv', $Directory)
    if (!(Test-SetupVenv $Directory)) { throw 'The new Python environment did not pass verification. Rerun setup to rebuild it.' }
}

function ConvertFrom-PrivateInput([Security.SecureString]$Value) {
    $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Value)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer) }
}

function Set-PrivateFileAcl([string]$Path) {
    # Preserve the file's owner/group and avoid requesting SACL privileges on
    # reruns under Windows PowerShell 5.1.
    $acl = Get-Acl -LiteralPath $Path
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($rule in @($acl.Access)) { [void]$acl.RemoveAccessRuleAll($rule) }
    $allow = [Security.AccessControl.AccessControlType]::Allow
    foreach ($sid in @(
        [Security.Principal.WindowsIdentity]::GetCurrent().User,
        [Security.Principal.SecurityIdentifier]::new('S-1-5-32-544'),
        [Security.Principal.SecurityIdentifier]::new('S-1-5-18')
    )) {
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
            $sid, [Security.AccessControl.FileSystemRights]::FullControl, $allow))
    }
    # Persist only the modified DACL through .NET. Set-Acl's provider may also
    # try to persist SACL data, which requires SeSecurityPrivilege on reruns.
    [IO.File]::SetAccessControl($Path, $acl)
}

function Test-VncPasswordSet {
    # UltraVNC keeps its password in C:\ProgramData\UltraVNC\ultravnc.ini, outside
    # every project folder. Never read or print the value here, only its presence.
    $ini = Join-Path $env:ProgramData 'UltraVNC\ultravnc.ini'
    if (!(Test-Path -LiteralPath $ini -PathType Leaf)) { return $false }
    $inSection = $false
    foreach ($line in [IO.File]::ReadAllLines($ini)) {
        $trimmed = $line.Trim()
        if ($trimmed.StartsWith('[')) { $inSection = ($trimmed -ieq '[ultravnc]'); continue }
        if ($inSection -and $trimmed -match '^passwd=\S+') { return $true }
    }
    return $false
}

$script:NewVncPassword = $null
function New-BridgePassword {
    $path = Join-Path $SetupRoot 'config\private.txt'
    if (Test-VncPasswordSet) {
        Write-Host 'Keeping the VNC password already set on this PC. It is also your remote desktop login and is stored outside this folder.'
        Write-Host 'To change it later, open Command Prompt as administrator and run: remote --set-password'
        if ((Test-Path -LiteralPath $path) -and !$PreserveExisting) { Set-PrivateFileAcl $path }
        return
    }
    if (Test-Path -LiteralPath $path) {
        if (!$PreserveExisting) { Set-PrivateFileAcl $path }
        Write-Host 'Keeping the bridge password already configured on this PC (config\private.txt).'
        return
    }
    Write-Host 'Choose a remote desktop password: exactly 8 characters (VNC passwords are 8 characters). Input is hidden.'
    Write-Host 'It becomes the VNC password and the web login. It is stored by the VNC server outside this folder.'
    while ($true) {
        $first = Read-Host 'New remote desktop password' -AsSecureString
        $second = Read-Host 'Confirm password' -AsSecureString
        try {
            $plain = ConvertFrom-PrivateInput $first
            $confirmation = ConvertFrom-PrivateInput $second
            if ($plain.Length -ne 8 -or $plain -notmatch '^[\x21-\x7e]{8}$') {
                Write-Host 'Use exactly 8 characters from the keyboard (letters, digits, symbols; no spaces).'
                continue
            }
            if ($plain -cne $confirmation) { Write-Host 'Passwords did not match. Try again.'; continue }
            $copy = $first.Copy()
            $copy.MakeReadOnly()
            $script:NewVncPassword = $copy
            Write-Host 'The password will be saved to the VNC server settings during setup.'
            break
        }
        finally {
            $plain = $null
            $confirmation = $null
            $first.Dispose()
            $second.Dispose()
        }
    }
}

function Prepare-DependencyUpdate {
    $venv = Join-Path $SetupRoot '.venv\Scripts\python.exe'
    if ($UpdateOnly -and !(Test-Path -LiteralPath (Join-Path $SetupRoot 'config\private.txt')) -and !(Test-VncPasswordSet)) { throw 'Initial setup is required before automatic dependency updates.' }
    $prefix = [IO.Path]::GetFullPath($SetupRoot).TrimEnd('\') + '\'
    $launcher = [regex]::Escape((Join-Path $SetupRoot 'launch.py'))
    $processes = @(Get-CimInstance Win32_Process)
    if ($processes | Where-Object {
        ($_.ExecutablePath -and $_.ExecutablePath.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase) -and
            ($_.Name -in @('sunshine.exe','sunshine-cursor-excluded.exe','web-server.exe','streamer.exe','DisplayBridge.exe','cloudflared.exe') -or
             $_.Name -match '^DisplayGuard(?:V\d+)?\.exe$' -or $_.CommandLine -match 'launch\.py.*--(worker|foreground)')) -or
        ($_.Name -in @('python.exe','pythonw.exe') -and $_.CommandLine -match ($launcher + '(?=["\s]|$)'))
    }) {
        throw 'Stop the bridge before installing dependency updates.'
    }
    # Retired scheduler hooks can restart an old foreground launcher before
    # its replacement menu opens. Disable only hooks tied to this directory.
    foreach ($name in @('PreVNC-Start','PreVNC-Cleanup','PreVNC-Reclaim-6080')) {
        $legacy = Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue
        if (!$legacy -or $legacy.State -eq 'Disabled' -or @($legacy.Actions).Count -ne 1) { continue }
        $action = $legacy.Actions[0]
        $owned = ($action.WorkingDirectory -and $action.WorkingDirectory.TrimEnd('\') -eq $prefix.TrimEnd('\')) -or
            ($action.Arguments -match ($launcher + '(?=["\s]|$)'))
        if (!$owned) { continue }
        if ($legacy.State -in @('Running','Queued')) {
            throw 'An old Remote Desktop scheduled action is still running. Stop the old bridge and retry.'
        }
        Disable-ScheduledTask -InputObject $legacy | Out-Null
    }
    # The logon worker imports native Python libraries even when idle. Stop
    # only this installation's task before pip can replace those DLLs.
    $task = Get-ScheduledTask -TaskName 'PreVNC-ConsoleAgent' -ErrorAction SilentlyContinue
    if ($task) {
        if ($PreviousInstall -and @($task.Actions | Where-Object WorkingDirectory -eq $PreviousInstall).Count -gt 0 -and
            !(Test-RelocationTask $task $PreviousInstall)) { throw 'Unrecognized old console task; nothing rebound.' }
        if (@($task.Actions | Where-Object { $_.WorkingDirectory -and [IO.Path]::GetFullPath($_.WorkingDirectory).TrimEnd('\') -eq $prefix.TrimEnd('\') }).Count -eq 0 -and
            !(Test-RelocationTask $task $PreviousInstall)) {
            throw 'A different installation owns the console worker. It was not stopped.'
        }
        if ($task.State -in @('Running','Queued')) { Stop-ScheduledTask -TaskName 'PreVNC-ConsoleAgent' }
        $deadline = (Get-Date).AddSeconds(15)
        while ((Get-ScheduledTask -TaskName 'PreVNC-ConsoleAgent').State -in @('Running','Queued')) {
            if ((Get-Date) -gt $deadline) { throw 'The console worker has not stopped. Retry Update after it exits.' }
            Start-Sleep -Milliseconds 100
        }
    }
    if (Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and [IO.Path]::GetFullPath($_.ExecutablePath) -in @($venv, (Join-Path $SetupRoot '.venv\Scripts\pythonw.exe')) }) {
        throw 'Close other remote menus before retrying Update; their Python libraries are still loaded.'
    }
}

function Assert-PlainSetupPath([string]$Path) {
    # Reject junctions/symlinks, including an innocent-looking child inside
    # one. Do not let an elevated migration write outside the install folder.
    $current = [IO.Path]::GetFullPath($Path)
    while ($current) {
        $entry = Get-Item -LiteralPath $current -Force -ErrorAction SilentlyContinue
        if ($entry -and ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Linked installation paths are not supported. Extract to a normal local folder.'
        }
        $current = [IO.Path]::GetDirectoryName($current)
    }
}

function Restore-CleanComponents($Transaction) {
    # Keep both copies instead of deleting potentially useful prior program
    # data. A restore is complete only after every recorded rename succeeds.
    foreach ($name in $Transaction.Touched) {
        $target = Join-Path $SetupRoot $name
        $previous = Join-Path $Transaction.Backup $name
        $failed = Join-Path $Transaction.Failed $name
        if ([IO.Directory]::Exists($target)) {
            [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($failed)) | Out-Null
            [IO.Directory]::Move($target,$failed)
        }
        if ([IO.Directory]::Exists($previous)) { [IO.Directory]::Move($previous,$target) }
    }
}

function Move-OldComponents([string[]]$Names = @('.venv','vendor\tools','vendor\sunshine','vendor\moonlight-web','vendor\display-helper')) {
    foreach ($name in $names) {
        if ($name -notin @('.venv','vendor\tools','vendor\sunshine','vendor\moonlight-web','vendor\display-helper')) {
            throw 'Unrecognized program directory; no components were moved.'
        }
        $path = Join-Path $SetupRoot $name
        Assert-PlainSetupPath $path
        if ([IO.File]::Exists($path)) { throw "Expected a program directory, found a file: $name" }
    }
    $bundle = Join-Path $SetupRoot ('logs\runtime\component-backup-' + [guid]::NewGuid().ToString('N'))
    Assert-PlainSetupPath $bundle
    $transaction = @{Backup=(Join-Path $bundle 'previous'); Failed=(Join-Path $bundle 'failed'); Touched=[Collections.Generic.List[string]]::new()}
    try {
        foreach ($name in $names) {
            $path = Join-Path $SetupRoot $name
            if ([IO.Directory]::Exists($path)) {
                $previous = Join-Path $transaction.Backup $name
                [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($previous)) | Out-Null
                [IO.Directory]::Move($path,$previous)
            }
            $transaction.Touched.Add($name)
        }
    }
    catch {
        Restore-CleanComponents $transaction
        throw
    }
    return $transaction
}

function Invoke-RemoteDesktopSetupCore {
    Assert-SetupPlatform
    Assert-PackageIntegrity
    if ($CheckOnly) { Write-Host 'Package check passed. No installation or configuration changes made.'; return }
    if (!(Test-Administrator)) { throw 'Run setup.cmd and accept the Windows administrator prompt.' }
    if ($PreserveExisting -and !$MigrationPrepared) {
        Write-Host 'Existing installation detected. Upgrading components and keeping local preferences.'
        Prepare-DependencyUpdate
    }
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    $ProgressPreference = 'SilentlyContinue'
    New-Item -ItemType Directory -Path (Join-Path $SetupRoot 'logs') -Force | Out-Null
    $lock = Get-Content -LiteralPath (Join-Path $SetupRoot 'config\setup.lock.json') -Raw | ConvertFrom-Json
    New-BridgePassword
    $accessPath=Join-Path $SetupRoot 'config\update-access.json'
    if(Test-Path -LiteralPath $accessPath){Set-PrivateFileAcl $accessPath}
    Write-Host 'Installing dependencies. Internet access is required.'
    $python = Get-SetupBasePython
    if ($PreserveExisting) {
        # Never run the old project's possibly broken Python to rebuild it.
        Invoke-SetupCommand $python @('-I','-c','import sys; from pathlib import Path; sys.path.insert(0,sys.argv[1]); from pre_vnc.updater import assert_bridge_stopped; assert_bridge_stopped(Path(sys.argv[2]))',$SetupImportRoot,$SetupRoot)
        if (!$MigrationPrepared -and (Test-Path -LiteralPath (Join-Path $SetupRoot 'package-manifest.json'))) {
            Invoke-SetupCommand $python @('-I',(Join-Path $SetupRoot 'scripts\migrate_install.py'),'--source',$SetupRoot,'--target',$SetupRoot)
        }
        Invoke-SetupCommand $python @('-I','-c','import sys; from pathlib import Path; sys.path.insert(0,sys.argv[1]); from pre_vnc.updater import save_install_state,install_state; p=Path(sys.argv[1]); save_install_state(p,dict(install_state(p),pending=True))',$SetupRoot)
    }
    $transaction = if ($PreserveExisting) { Move-OldComponents }
    try { Install-RemoteDesktopComponents $python $lock }
    catch {
        if ($transaction) {
            try {
                # A late error (for example writing the receipt) can follow
                # worker registration. Quiesce only this install before moving.
                Prepare-DependencyUpdate
                Restore-CleanComponents $transaction
            }
            catch { throw "Setup failed and could not completely restore the old components. Backups are in $($transaction.Backup). Rerun setup from a fresh ZIP." }
            Write-Warning 'Previous components were restored. No tunnel was started. Rerun setup to finish the pending update.'
        }
        throw
    }
}

function Install-CaddyTool($pin, [string]$tools) {
    # Direct friend tunnels serve HTTPS through Caddy. Refresh it when the pinned archive changes.
    $exe = Join-Path $tools 'caddy.exe'
    $marker = Join-Path $tools 'caddy.sha256'
    $expected = ([string]$pin.sha256).ToUpperInvariant()
    if ((Test-Path -LiteralPath $exe -PathType Leaf) -and (Test-Path -LiteralPath $marker -PathType Leaf) -and
        ((Get-Content -LiteralPath $marker -Raw).Trim().ToUpperInvariant() -eq $expected)) { return }
    New-Item -ItemType Directory -Path $tools -Force | Out-Null
    $caddyZip = Get-VerifiedDownload $pin
    $caddyStage = Join-Path $SetupRoot ('vendor\installers\caddy-extract-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $caddyStage -Force | Out-Null
    try {
        Expand-Archive -LiteralPath $caddyZip -DestinationPath $caddyStage -Force
        $caddyExe = Get-ChildItem -LiteralPath $caddyStage -Filter 'caddy.exe' -Recurse | Select-Object -First 1
        if (!$caddyExe) { throw 'The Caddy download did not contain caddy.exe.' }
        Copy-Item -LiteralPath $caddyExe.FullName -Destination $exe -Force
        Set-Content -LiteralPath $marker -Value $expected -Encoding ASCII
    }
    finally { Remove-Item -LiteralPath $caddyStage -Recurse -Force -ErrorAction SilentlyContinue }
}

function Install-RemoteDesktopComponents([string]$python, $lock) {
    $venvDirectory = Join-Path $SetupRoot '.venv'
    $venv = Join-Path $venvDirectory 'Scripts\python.exe'
    if (!(Test-SetupVenv $venvDirectory)) { New-SetupVenv $venvDirectory $python }
    if ($PreserveExisting) { Invoke-SetupCommand $venv @('-m', 'pre_vnc.updater', '--begin-install') }
    Invoke-SetupCommand $venv @('-m', 'pip', 'install', '--disable-pip-version-check', '-r', (Join-Path $SetupRoot 'requirements.txt'))
    $vcInstaller = Get-VerifiedDownload $lock.vc_runtime
    Invoke-DependencyInstaller $vcInstaller '/install /quiet /norestart'
    if ((Test-DeveloperCheckout $SetupRoot) -and !(Get-Command git.exe -ErrorAction SilentlyContinue) -and !(Test-Path -LiteralPath (Join-Path $env:ProgramFiles 'Git\cmd\git.exe'))) {
        $gitInstaller = Get-VerifiedDownload $lock.git
        Invoke-DependencyInstaller $gitInstaller '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP- /NOCANCEL'
    }
    Invoke-SetupCommand (Join-Path $SetupRoot 'scripts\install_novnc.ps1')
    $tools = Join-Path $SetupRoot 'vendor\tools'
    New-Item -ItemType Directory -Path $tools -Force | Out-Null
    Install-CaddyTool $lock.caddy $tools
    netsh advfirewall firewall show rule name="Remote Desktop inbound 8444" | Out-Null
    if ($LASTEXITCODE -ne 0) {
        netsh advfirewall firewall add rule name="Remote Desktop inbound 8444" dir=in action=allow protocol=TCP localport=8444 profile=any | Out-Host
        if ($LASTEXITCODE -ne 0) { Write-Warning 'Could not add the Windows Firewall rule for TCP 8444. Add it later if direct access is blocked.' }
    }
    $uvncInstaller = Get-VerifiedDownload $lock.ultravnc
    $updateOptions = @{}
    if ($PreserveExisting) { $updateOptions.PreserveLocalState = $true }
    $bootstrapOptions = $updateOptions.Clone()
    if ($script:NewVncPassword) { $bootstrapOptions.VncPassword = $script:NewVncPassword }
    if ($lock.ultravnc_cursor_excluded) {
        $bootstrapOptions.CursorExcludedVnc = Get-VerifiedDownload $lock.ultravnc_cursor_excluded
    }
    Invoke-SetupCommand (Join-Path $SetupRoot 'scripts\bootstrap.ps1') @($uvncInstaller) $bootstrapOptions
    $streamingPath = Join-Path $SetupRoot 'config\streaming.json'
    $savedStreaming = $null
    if ($PreserveExisting -and (Test-Path -LiteralPath $streamingPath)) {
        $savedStreaming = [IO.File]::ReadAllBytes($streamingPath)
        $streamingEnabled = ([Text.Encoding]::UTF8.GetString($savedStreaming).TrimStart([char]0xFEFF) | ConvertFrom-Json).enabled
        if (!$streamingEnabled) { $PreVncOnly = $true }
    }
    try {
        if ($PreVncOnly) {
            if ($null -eq $savedStreaming) {
                $defaults = Get-Content -LiteralPath (Join-Path $SetupRoot 'config\streaming.example.json') -Raw | ConvertFrom-Json
                $defaults.enabled = $false
                $defaults | ConvertTo-Json | Set-Content -LiteralPath $streamingPath -Encoding UTF8
            }
            Write-Host 'PreVNC-only mode selected.'
        }
        else {
            Invoke-SetupCommand (Join-Path $SetupRoot 'scripts\install_streaming.ps1') @() ($updateOptions + @{DeferAgent=$true})
        }
    }
    finally {
        if ($null -ne $savedStreaming) { [IO.File]::WriteAllBytes($streamingPath, $savedStreaming) }
    }
    Invoke-SetupCommand $venv @('-c', 'import aiohttp; from Crypto.Cipher import DES; print(''Python dependencies verified.'')')
    Invoke-SetupCommand $venv @('-m', 'pip', 'check', '--disable-pip-version-check')
    Invoke-SetupCommand $venv @((Join-Path $SetupRoot 'launch.py'), '--check')
    $commandOptions = @{CallerDirectory=$SetupLaunchDirectory}
    if ($PreviousInstall) {
        $commandOptions.PreviousRoot=$PreviousInstall
        $updateOptions.PreviousRoot=$PreviousInstall
    }
    if (!$PreVncOnly) { Invoke-SetupCommand (Join-Path $SetupRoot 'scripts\install_console_agent.ps1') @() $updateOptions }
    elseif ($PreviousInstall -and (Get-ScheduledTask -TaskName 'PreVNC-ConsoleAgent' -ErrorAction SilentlyContinue)) {
        Invoke-SetupCommand (Join-Path $SetupRoot 'scripts\install_console_agent.ps1') @() ($updateOptions + @{LeaveStopped=$true})
    }
    if (!$PreserveExisting -or !$UpdateOnly) { Invoke-SetupCommand (Join-Path $SetupRoot 'scripts\install_command.ps1') @() $commandOptions }
    Invoke-SetupCommand $venv @('-m', 'pre_vnc.updater', '--record-install')
    Write-Host ''
    Write-Host 'Setup complete. In a NEW terminal or SSH connection, run remote from anywhere.'
    Write-Host 'Next steps (in a NEW Command Prompt window):'
    Write-Host '  1. remote --set-key       paste the access key Nick sent you'
    Write-Host '  2. remote --start         starts the remote desktop and prints its URL'
    Write-Host '  3. Open the URL and sign in with your VNC password (the one just set or kept).'
    Write-Host '     Forgot it, or want a new one? From an administrator Command Prompt: remote --set-password'
    Write-Host '  Update later with: remote --check-updates   then   remote --upgrade'
    Write-Host 'Start uses TunnelRunner when configured. Otherwise, the access key provides direct HTTPS. Serveo is an explicit option.'
    Write-Host 'For lock/login access, sign in with THIS PC''s own Windows account.'
    Write-Host "Installed folder (keep in place): $SetupRoot"
}

function Test-ExistingInstallation {
    # Older installations have no update receipt. Detect their durable local
    # state rather than relying on version metadata introduced by this release.
    # The VNC password and the console task live outside the project folder, so
    # they still identify an install whose folder was wiped and re-cloned.
    foreach ($relative in @('config\private.txt', 'config\access-key.txt', 'config\streaming.json', 'logs\runtime\engine-secrets.json')) {
        if (Test-Path -LiteralPath (Join-Path $SetupRoot $relative) -PathType Leaf) { return $true }
    }
    if (Test-VncPasswordSet) { return $true }
    return [bool](Get-ScheduledTask -TaskName 'PreVNC-ConsoleAgent' -TaskPath '\' -ErrorAction SilentlyContinue)
}

function Test-UserPythonPins([string]$Python) {
    # An empty environment is expected during repair. Inspect the process
    # result without letting PowerShell 5.1 treat import errors as terminating.
    $probe = Invoke-SetupPythonProbe $Python "import aiohttp; from Crypto.Cipher import DES; from cryptography import x509; print('ready')"
    if ($probe -ne 'ready') { return $false }
    $listing = & $Python -m pip list --format=json --disable-pip-version-check
    if ($LASTEXITCODE -ne 0) { return $false }
    $packages = @{}
    foreach ($item in ($listing -join "`n" | ConvertFrom-Json)) {
        $packages[($item.name -replace '[-_.]+','-')] = $item.version
    }
    foreach ($line in (Get-Content -LiteralPath (Join-Path $SetupRoot 'requirements.txt'))) {
        if ($line -match '^\s*(?:#|$)') { continue }
        if ($line -notmatch '^\s*([A-Za-z0-9_.-]+)==([^;\s]+)\s*$') { return $false }
        if ($packages[($Matches[1] -replace '[-_.]+','-')] -ne $Matches[2]) { return $false }
    }
    & $Python -m pip check --disable-pip-version-check | Out-Null
    return $LASTEXITCODE -eq 0
}

function Stop-UserUpdateAgentIfNeeded {
    # Only the previously installed same-user worker can be stopped. Never
    # register/reconfigure a task, change its permissions, or elevate.
    $taskName = Get-ConsoleTaskName
    $task = Get-ScheduledTask -TaskName $taskName -TaskPath '\' -ErrorAction SilentlyContinue
    if (!$task -or $task.State -notin @('Running','Queued')) { return }
    if (!(Test-ConsoleTaskOwner $task $SetupRoot)) { return }
    Stop-ScheduledTask -InputObject $task
    $deadline = (Get-Date).AddSeconds(12)
    while ((Get-ScheduledTask -TaskName $taskName -TaskPath '\').State -in @('Running','Queued')) {
        if ((Get-Date) -ge $deadline) { throw 'The idle console worker did not exit. Retry after it closes.' }
        Start-Sleep -Milliseconds 150
    }
}

function Get-InstallHealth([string]$Python, [switch]$RefreshStreaming) {
    $code = 'import os, sys; import aiohttp; from Crypto.Cipher import DES; ' +
        'sys.path.insert(0, os.getcwd()); from pathlib import Path; from pre_vnc import video_status as v; ' +
        'root = Path.cwd(); print(v.installation_issue(root) or ''healthy'')'
    if ($RefreshStreaming) {
        $code = $code.Replace('print(v.installation_issue(root) or ''healthy'')',
            'from pre_vnc import updater as u; issue = v.installation_issue(root); ' +
            'older = u.install_state(root).get(''streaming_digest'') != u.streaming_dependency_digest(root); ' +
            'print(issue or (''stream_runtime'' if older else ''healthy''))')
    }
    $probe = Invoke-SetupPythonProbe $Python $code
    if (!$probe) { return @{Python = $false; NeedsRepair = $true} }
    $issue = if ($probe -ne 'healthy') { $probe }
    $novnc = Test-NoVncFiles (Join-Path $SetupRoot 'vendor\noVNC')
    $fastDesktop = $issue -notin @('stream_off','stream_config')
    $task = if ($fastDesktop) { Get-ConsoleTaskState $SetupRoot }
    $taskRepair = $task -in @('Missing','Needs repair','Ready')
    return @{Python = $true; NoVnc = $novnc; FastDesktop = $fastDesktop; Issue = $issue; Task = $task;
        TaskRepair = $taskRepair; NeedsRepair = (!$novnc -or ($fastDesktop -and $issue) -or $taskRepair)}
}

function Repair-InstallHealth([string]$Python, $Health) {
    if (!$Health.Python) { throw 'The private Python environment could not load the application dependencies.' }
    if (!$Health.NoVnc) {
        Invoke-SetupCommand (Join-Path $SetupRoot 'scripts\install_novnc.ps1')
    }
    if ($Health.FastDesktop -and $Health.Issue) {
        if ($Health.Issue -eq 'stream_secrets' -and $Health.Task -in @('Running','Queued')) {
            Stop-UserUpdateAgentIfNeeded
            $Health.TaskRepair = $true
        }
        $transaction = Move-OldComponents @('vendor\sunshine','vendor\moonlight-web','vendor\display-helper')
        try {
            Invoke-SetupCommand (Join-Path $SetupRoot 'scripts\install_streaming.ps1') @() @{ProvisionOnly=$true;PreserveLocalState=$true}
            $probe = Invoke-SetupPythonProbe $Python ('import sys, os; sys.path.insert(0, os.getcwd()); ' +
                'from pathlib import Path; from pre_vnc.video_status import installation_issue; ' +
                'assert installation_issue(Path.cwd()) is None; print(''ready'')')
            if ($probe -ne 'ready') { throw 'Fast desktop files are still incomplete after provisioning.' }
        }
        catch { Restore-CleanComponents $transaction; throw }
        if (Test-Path -LiteralPath $transaction.Backup) {
            Remove-Item -LiteralPath (Split-Path -Parent $transaction.Backup) -Recurse -Force
        }
    }
    if ($Health.TaskRepair) {
        try {
            Invoke-SetupCommand (Join-Path $SetupRoot 'scripts\install_console_agent.ps1') @() @{PreserveLocalState=$true}
            $Health.Task = Get-ConsoleTaskState $SetupRoot
        }
        catch { $Health.Task = 'Unavailable' }
    }
    if ($Health.FastDesktop -and $Health.Task -notin @('Running','Queued')) {
        Write-Warning ('Console agent task: ' + $Health.Task + '. Check remote --diagnose in the Windows account that uses Remote Desktop.')
    }
    if ($Health.Issue -eq 'stream_config') {
        Write-Warning 'Fast desktop settings are invalid. VNC recovery remains available.'
    }
}

function Wait-UserUpdateBridgeExit([string]$Prefix, [int]$Seconds = 12) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    $announced = $false
    while ($true) {
        $owned = @(Get-CimInstance Win32_Process -OperationTimeoutSec 12 | Where-Object {
            $_.ExecutablePath -and $_.ExecutablePath.StartsWith($Prefix, [StringComparison]::OrdinalIgnoreCase) -and
            ($_.Name -in @('sunshine.exe','sunshine-cursor-excluded.exe','web-server.exe','streamer.exe','DisplayBridge.exe','cloudflared.exe','caddy.exe') -or
             $_.Name -match '^DisplayGuard(?:V\d+)?\.exe$' -or $_.CommandLine -match 'launch\.py.*--(worker|foreground)(?=["\s]|$)')
        })
        if (!$owned.Count) { return }
        if ((Get-Date) -ge $deadline) {
            $names = ($owned | ForEach-Object { "$($_.Name) ($($_.ProcessId))" }) -join ', '
            throw "Remote Desktop is still running ($names). Stop the bridge and retry Update after cleanup."
        }
        if (!$announced) {
            Write-Host 'Waiting for the bridge and display helpers to finish shutting down...'
            $announced = $true
        }
        Start-Sleep -Milliseconds 250
    }
}

function Invoke-RemoteDesktopUserUpdate {
    if ($PSVersionTable.PSEdition -eq 'Desktop') {
        # PowerShell 7 or a remote-shell wrapper can pass its module search path
        # to Windows PowerShell. Use built-in 5.1 modules, not those inherited
        # from a different edition. Load the file-hash command before use.
        $env:PSModulePath = Join-Path $PSHOME 'Modules'
        Import-Module (Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Utility\Microsoft.PowerShell.Utility.psd1') -Force
    }
    Assert-SetupPlatform
    $runtime = Join-Path $SetupRoot 'logs\runtime'
    foreach ($name in @('config', 'config\private.txt', 'config\update-state.json','config\streaming.json','config\turn.private.json',
                         'logs\runtime', 'logs\runtime\dependency-update.lock', '.venv', '.venv\Scripts\python.exe',
                         'vendor\installers','vendor\downloads','vendor\noVNC','vendor\tools\cloudflared.exe',
                         'vendor\sunshine','vendor\moonlight-web','vendor\display-helper')) {
        Assert-PlainSetupPath (Join-Path $SetupRoot $name)
    }
    [IO.Directory]::CreateDirectory($runtime) | Out-Null
    try {
        $lockFile = [IO.File]::Open((Join-Path $runtime 'dependency-update.lock'), [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
    }
    catch [IO.IOException] { throw 'Another dependency update is running. Wait for it to finish.' }
    Push-Location -LiteralPath $SetupRoot
    try {
        $venvDirectory = Join-Path $SetupRoot '.venv'
        $python = Join-Path $venvDirectory 'Scripts\python.exe'
        $healthyVenv = Test-SetupVenv $venvDirectory
        if ($HealthOnly -and $healthyVenv) {
            $health = Get-InstallHealth $python
            if ($health.Python) {
                Repair-InstallHealth $python $health
                return
            }
        }
        Assert-PackageIntegrity -RestoreProgramInheritance
        $prefix = $SetupRoot.TrimEnd('\') + '\'
        Wait-UserUpdateBridgeExit $prefix
        $preflightPython = if ($healthyVenv) { $python } else { Get-SetupBasePython -PerUser }
        Invoke-SetupCommand $preflightPython @('-c','from pathlib import Path; from pre_vnc.updater import assert_bridge_stopped; assert_bridge_stopped(Path.cwd())')
        if (!$healthyVenv) {
            Stop-UserUpdateAgentIfNeeded
            Write-Host 'Rebuilding the private Python 3.12 environment...'
            New-SetupVenv $venvDirectory $preflightPython
        }

        Write-Host 'Checking application dependencies (no administrator access required)...'
        Invoke-SetupCommand $python @('-m','pre_vnc.updater','--begin-install')
        if (!(Test-UserPythonPins $python)) {
            Stop-UserUpdateAgentIfNeeded
            Invoke-SetupCommand $python @('-m','pip','install','--no-input','--disable-pip-version-check','--force-reinstall','-r',(Join-Path $SetupRoot 'requirements.txt'))
        }
        Invoke-SetupCommand $python @('-m','pip','check','--disable-pip-version-check')
        $pins = (Get-Content -LiteralPath (Join-Path $SetupRoot 'config\setup.lock.json') -Raw | ConvertFrom-Json)
        Install-CaddyTool $pins.caddy (Join-Path $SetupRoot 'vendor\tools')
        $health = Get-InstallHealth $python -RefreshStreaming
        Repair-InstallHealth $python $health
        Repair-RegisteredRemoteCommand
        Invoke-SetupCommand $python @('-m','pre_vnc.updater','--record-install')
    }
    finally {
        Pop-Location
        $lockFile.Dispose()
    }
}

function Repair-RegisteredRemoteCommand {
    Invoke-SetupCommand (Join-Path $SetupRoot 'scripts\install_command.ps1') @() @{RepairRegistered=$true}
}

function Invoke-RemoteDesktopSetup {
    $PreserveExisting = $UpdateOnly -or (Test-ExistingInstallation)
    if (!$PreserveExisting -or $CheckOnly) {
        Push-Location -LiteralPath $SetupRoot
        try { Invoke-RemoteDesktopSetupCore }
        finally { Pop-Location }
        return
    }
    $runtime = Join-Path $SetupRoot 'logs\runtime'
    Assert-PlainSetupPath $runtime
    New-Item -ItemType Directory -Path $runtime -Force | Out-Null
    try {
        $updateLock = [IO.File]::Open((Join-Path $runtime 'dependency-update.lock'), [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
    }
    catch [IO.IOException] { throw 'Another dependency update is already in progress. Wait for that installer to finish.' }
    try {
        $MigrationPrepared = $false
        if ($MigrationSource) {
            Assert-SetupPlatform
            Prepare-DependencyUpdate
            [Net.ServicePointManager]::SecurityProtocol=[Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
            # Download to the new installer folder, not the old program tree.
            $python = & { $SetupRoot = $MigrationSource; Get-SetupBasePython }
            Invoke-SetupCommand $python @('-I',(Join-Path $MigrationSource 'scripts\migrate_install.py'),'--source',$MigrationSource,'--target',$SetupRoot)
            $MigrationPrepared = $true
            Write-Host 'Previous installation found. Replacing obsolete program files and keeping its local settings.'
        }
        # Python -m resolves relative to cwd. Do not write the installation
        # receipt or load the launcher modules from the newly extracted ZIP.
        Push-Location -LiteralPath $SetupRoot
        try { Invoke-RemoteDesktopSetupCore }
        finally { Pop-Location }
    }
    finally { $updateLock.Dispose() }
}

# Functions can be loaded into an isolated setup test without executing installation.
if ($MyInvocation.InvocationName -ne '.') {
    try {
        if ($ElevatedChild -and $InvokingUserSid -and $InvokingUserSid -ne [Security.Principal.WindowsIdentity]::GetCurrent().User.Value) {
            throw 'Setup was elevated as a different user. Nothing installed. Run setup under the Windows administrator account that will use remote over SSH.'
        }
        if ($WaitForPid -gt 0) {
            $parent = Get-Process -Id $WaitForPid -ErrorAction SilentlyContinue
            if ($parent -and !$parent.WaitForExit(30000)) { throw 'The menu has not exited. Close it, then retry Update.' }
        }
        # Also accept the legacy handoff from v0.5.5 and earlier. Those callers
        # used a separate console, but this branch never invokes RunAs or UAC.
        if ($CheckHealth) {
            Push-Location -LiteralPath $SetupRoot
            try {
                $venv = Join-Path $SetupRoot '.venv'
                if (!(Test-SetupVenv $venv) -or (Get-InstallHealth (Join-Path $venv 'Scripts\python.exe')).NeedsRepair) {
                    exit 3
                }
                exit 0
            }
            finally { Pop-Location }
        }
        if ($RepairCommand) {
            Repair-RegisteredRemoteCommand
            exit 0
        }
        if (($UpdateOnly -or $HealthOnly) -and !$CheckOnly) {
            Invoke-RemoteDesktopUserUpdate
            if ($UpdateOnly) { Write-Host 'Update complete. Preferences were kept.' }
            exit 0
        }
        if (!$CheckOnly -and !(Test-Administrator)) {
            $arguments = '-NoLogo -NoProfile -ExecutionPolicy Bypass -File "{0}" -ElevatedChild' -f $PSCommandPath
            $arguments += ' -InvokingUserSid ' + [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
            if ($PreVncOnly) { $arguments += ' -PreVncOnly' }
            if ($UpdateOnly) { $arguments += ' -UpdateOnly' }
            if ($InstallRoot) { $arguments += (' -InstallRoot "{0}"' -f $InstallRoot.Replace('"','')) }
            # This window is interactive: the recipient types their new password here.
            $process = Start-Process powershell.exe -Verb RunAs -ArgumentList $arguments -Wait -PassThru
            exit $process.ExitCode
        }
        $MigrationSource = $null
        if (!$CheckOnly -and !$UpdateOnly -and (Test-Path -LiteralPath (Join-Path $SetupRoot 'package-manifest.json'))) {
            $plan = Get-ProfileInstallPlan
            $PreviousInstall = $plan.Previous
            Initialize-ProfileHome $plan.Destination $plan.Legacy
            if ($plan.Overlay) { $MigrationSource = $SetupRoot }
            $SetupRoot=$plan.Destination
            Write-Host "Installation folder: $SetupRoot"
        }
        elseif (!$CheckOnly -and !$UpdateOnly -and (Test-DeveloperCheckout $SetupRoot)) {
            Initialize-CheckoutInstall
        }
        Invoke-RemoteDesktopSetup
        if ($ElevatedChild -and !$UpdateOnly -and !$env:SETUP_NO_PAUSE) { Read-Host 'Press Enter to close setup' | Out-Null }
    }
    catch {
        Write-Host "Setup failed: $($_.Exception.Message)" -ForegroundColor Red
        if ($ElevatedChild -and !$UpdateOnly -and !$env:SETUP_NO_PAUSE) { Read-Host 'Press Enter to close setup' | Out-Null }
        exit 1
    }
}
