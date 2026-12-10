param([string]$ControlPath, [string]$StatePath)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class CursorFixture {
    [DllImport("user32.dll")]
    public static extern bool LockWorkStation();
    [DllImport("user32.dll")]
    public static extern bool SetProcessDPIAware();
    [DllImport("kernel32.dll")]
    public static extern uint WTSGetActiveConsoleSessionId();
}
'@
[void] [CursorFixture]::SetProcessDPIAware()
$form = [Windows.Forms.Form]::new()
$form.Text = 'Synthetic cursor capture fixture'
$form.FormBorderStyle = 'None'
$form.StartPosition = 'Manual'
$form.TopMost = $true
$form.BackColor = [Drawing.Color]::FromArgb(43, 104, 185)
$timer = [Windows.Forms.Timer]::new()
$timer.Interval = 50
$script:lastRequest = ''
$timer.Add_Tick({
    if (!(Test-Path -LiteralPath $ControlPath)) { return }
    $request = Get-Content -LiteralPath $ControlPath -Raw
    if (!$request -or $script:lastRequest -eq $request) { return }
    $script:lastRequest = $request
    $parts = $request -split ','
    $bounds = [Windows.Forms.Screen]::PrimaryScreen.Bounds
    if ($bounds.Width -lt 600 -or $bounds.Height -lt 400) {
        throw 'Windows runner has no suitable interactive screen.'
    }
    if ($parts[1] -eq 'lock') {
        @{ sequence = [int]$parts[0]; locked = [CursorFixture]::LockWorkStation() } |
            ConvertTo-Json -Compress | Set-Content -LiteralPath $StatePath -Encoding ASCII
        return
    }
    if ($parts[1] -eq 'fullscreen') {
        $form.Bounds = $bounds
    } else {
        $form.Bounds = [Drawing.Rectangle]::new($bounds.Left + 80, $bounds.Top + 60, 500, 350)
    }
    $form.Cursor = switch ($parts[2]) {
        'cross' { [Windows.Forms.Cursors]::Cross }
        'text' { [Windows.Forms.Cursors]::IBeam }
        'resize' { [Windows.Forms.Cursors]::SizeWE }
        'busy' { [Windows.Forms.Cursors]::WaitCursor }
        default { [Windows.Forms.Cursors]::Arrow }
    }
    $form.Activate()
    $form.Refresh()
    $x = $bounds.Left + 300 + ([int]$parts[0] % 10) * 4
    $y = $bounds.Top + 200
    [Windows.Forms.Cursor]::Position = [Drawing.Point]::new($x, $y)
    $bitmap = [Drawing.Bitmap]::new(1, 1)
    $graphics = [Drawing.Graphics]::FromImage($bitmap)
    try {
        $graphics.CopyFromScreen($x, $y, 0, 0, [Drawing.Size]::new(1, 1))
        $color = $bitmap.GetPixel(0,0)
        $native = @($color.R, $color.G, $color.B)
    } catch {
        $native = @()
    } finally {
        $graphics.Dispose()
        $bitmap.Dispose()
    }
    @{ sequence = [int]$parts[0]; x = $x - $bounds.Left; y = $y - $bounds.Top;
       native = $native; fixturePid = $PID; fixtureSession = (Get-Process -Id $PID).SessionId;
       consoleSession = [CursorFixture]::WTSGetActiveConsoleSessionId() } |
        ConvertTo-Json -Compress | Set-Content -LiteralPath $StatePath -Encoding ASCII
})
$timer.Start()
[Windows.Forms.Application]::Run($form)
