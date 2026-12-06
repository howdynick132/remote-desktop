[CmdletBinding()]
param([switch]$CheckOnly,[switch]$Offline)
$ErrorActionPreference='Stop'
function Test-GamepadDriver {
    $driver=Get-CimInstance Win32_SystemDriver -Filter "Name='ViGEmBus'" -ErrorAction SilentlyContinue
    $device=Get-CimInstance Win32_PnPEntity -Filter "Service='ViGEmBus'" -ErrorAction SilentlyContinue
    return [bool]($driver -and $driver.Started -and ($device | Where-Object {$_.ConfigManagerErrorCode -eq 0}))
}
function Install-GamepadDriver {
    if(Test-GamepadDriver){Write-Output 'Controller driver is ready.';return}
    if($CheckOnly){throw 'Controller driver is not ready. Run setup.cmd with administrator approval.'}
    if(!([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)){
        throw 'Controller support needs administrator approval. Run setup.cmd or this script in an administrator PowerShell.'
    }
    $root=Split-Path $PSScriptRoot -Parent
    $spec=(Get-Content -LiteralPath (Join-Path $root 'config\setup.lock.json') -Raw|ConvertFrom-Json).vigembus
    $cache=Join-Path $root 'vendor\installers'
    New-Item -ItemType Directory -Path $cache -Force|Out-Null
    $installer=Join-Path $cache $spec.file
    if(!(Test-Path -LiteralPath $installer)){
        if($Offline){throw 'Offline controller driver installer is missing.'}
        [Net.ServicePointManager]::SecurityProtocol=[Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest -UseBasicParsing -Uri $spec.url -OutFile $installer
    }
    if((Get-FileHash -LiteralPath $installer -Algorithm SHA256).Hash -ne $spec.sha256){throw 'Controller installer digest mismatch. Nothing was executed.'}
    $signature=Get-AuthenticodeSignature -LiteralPath $installer
    if($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notlike ('*CN='+$spec.publisher+',*')){
        throw 'Controller installer publisher signature verification failed. Nothing was executed.'
    }
    # Pinned final upstream release: no updater, no forced restart. Never remove
    # another controller driver, change security policy, or close a game.
    $process=Start-Process -FilePath $installer -ArgumentList '/exenoui /qn /norestart' -Wait -PassThru -WindowStyle Hidden
    if($process.ExitCode -notin @(0,3010)){throw "Controller driver installation failed (exit $($process.ExitCode))."}
    if($process.ExitCode -eq 3010){throw 'Controller driver installed but Windows requires a restart. Restart when convenient; no restart was initiated.'}
    for($attempt=0;$attempt -lt 15;$attempt++){
        if(Test-GamepadDriver){Write-Output 'Controller driver installed and ready. No restart was initiated.';return}
        Start-Sleep -Seconds 1
    }
    throw 'Controller driver is not ready after installation. Restart when convenient then rerun setup. No restart was initiated.'
}
if($MyInvocation.InvocationName -ne '.'){
    try{Install-GamepadDriver;$global:LASTEXITCODE=0}catch{Write-Error $_;exit 1}
}
