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
    [StructLayout(LayoutKind.Sequential)]
    private struct Point {
        public int X;
        public int Y;
    }
    [StructLayout(LayoutKind.Sequential)]
    private struct CursorInfo {
        public int Size;
        public int Flags;
        public IntPtr Cursor;
        public Point ScreenPosition;
    }
    [DllImport("user32.dll")]
    private static extern bool GetCursorInfo(ref CursorInfo info);
    [DllImport("user32.dll")] public static extern int ShowCursor(bool show);
    [DllImport("user32.dll")] public static extern IntPtr SetCursor(IntPtr cursor);
    [StructLayout(LayoutKind.Sequential)]
    private struct MouseInput {
        public int X;
        public int Y;
        public uint MouseData;
        public uint Flags;
        public uint Time;
        public UIntPtr ExtraInfo;
    }
    [StructLayout(LayoutKind.Sequential)]
    private struct Input {
        public uint Type;
        public MouseInput Mouse;
    }
    [DllImport("user32.dll")]
    private static extern uint SendInput(uint count, ref Input input, int size);
    public static bool MoveMouse() {
        var input = new Input { Mouse = new MouseInput { X = 1, Flags = 0x2001 } };
        return SendInput(1, ref input, Marshal.SizeOf(typeof(Input))) == 1;
    }
    public static int[] PointerState() {
        var info = new CursorInfo { Size = Marshal.SizeOf(typeof(CursorInfo)) };
        return new[] { GetCursorInfo(ref info) ? info.Flags : -1,
            info.ScreenPosition.X, info.ScreenPosition.Y };
    }
}
'@
[void] [CursorFixture]::SetProcessDPIAware()
$form = [Windows.Forms.Form]::new()
$form.Text = 'Synthetic cursor capture fixture'
$form.FormBorderStyle = 'None'
$form.StartPosition = 'Manual'
$form.TopMost = $true
$form.BackColor = [Drawing.Color]::FromArgb(34, 185, 74)
$script:cursorShowCalls = 0
$form.Add_FormClosed({
    for ($i=0; $i -lt $script:cursorShowCalls; $i++) { [void] [CursorFixture]::ShowCursor($false) }
})
$vertical = [Windows.Forms.Label]::new()
$vertical.SetBounds(385, 140, 6, 30)
$vertical.BackColor = [Drawing.Color]::Magenta
$vertical.Visible = $false
$form.Controls.Add($vertical)
$horizontal = [Windows.Forms.Label]::new()
$horizontal.SetBounds(373, 152, 30, 6)
$horizontal.BackColor = [Drawing.Color]::Magenta
$horizontal.Visible = $false
$form.Controls.Add($horizontal)
$timer = [Windows.Forms.Timer]::new()
$timer.Interval = 50
$script:lastRequest = ''
$timer.Add_Tick({
    if (!(Test-Path -LiteralPath $ControlPath)) { return }
    $request = Get-Content -LiteralPath $ControlPath -Raw -ErrorAction SilentlyContinue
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
    $vertical.Visible = $horizontal.Visible = $parts[2] -eq 'app-drawn'
    $form.Cursor = switch ($parts[2]) {
        'cross' { [Windows.Forms.Cursors]::Cross }
        'text' { [Windows.Forms.Cursors]::IBeam }
        'resize' { [Windows.Forms.Cursors]::SizeWE }
        'busy' { [Windows.Forms.Cursors]::WaitCursor }
        default { [Windows.Forms.Cursors]::Arrow }
    }
    $form.BackColor = [Drawing.Color]::FromArgb(34 + (([int]$parts[0] % 2) * 16), 185, 74)
    $form.Activate()
    $form.Refresh()
    $x = $bounds.Left + 300 + ([int]$parts[0] % 10) * 4
    $y = $bounds.Top + 200
    [Windows.Forms.Cursor]::Position = [Drawing.Point]::new($x - 1, $y)
    $moved = [CursorFixture]::MoveMouse()
    [Windows.Forms.Cursor]::Position = [Drawing.Point]::new($x, $y)
    [Windows.Forms.Cursor]::Current = $form.Cursor
    [void] [CursorFixture]::SetCursor($form.Cursor.Handle)
    $pointer = [CursorFixture]::PointerState()
    while (($pointer[0] -band 1) -eq 0 -and $script:cursorShowCalls -lt 8) {
        [void] [CursorFixture]::ShowCursor($true)
        $script:cursorShowCalls++
        $pointer = [CursorFixture]::PointerState()
    }
    for ($i=0; $i -lt 10; $i++) {
        [Windows.Forms.Application]::DoEvents()
        $pointer = [CursorFixture]::PointerState()
        if ($pointer[0] -ge 0 -and ($pointer[0] -band 1) -eq 1 -and $pointer[1] -eq $x -and $pointer[2] -eq $y) { break }
        Start-Sleep -Milliseconds 20
    }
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
       left = $form.Bounds.Left - $bounds.Left; top = $form.Bounds.Top - $bounds.Top;
       width = $form.Bounds.Width; height = $form.Bounds.Height;
       screenWidth = $bounds.Width; screenHeight = $bounds.Height;
       native = $native; nativePointerVisible = ($pointer[0] -ge 0 -and ($pointer[0] -band 1) -eq 1 -and $pointer[1] -eq $x -and $pointer[2] -eq $y);
       pointerFlags = $pointer[0]; pointerCoords = @($pointer[1], $pointer[2]); expectedCoords = @($x,$y);
       acceptedMove = $moved; showCalls = $script:cursorShowCalls; fixtureSession = (Get-Process -Id $PID).SessionId;
       consoleSession = [CursorFixture]::WTSGetActiveConsoleSessionId() } |
        ConvertTo-Json -Compress | Set-Content -LiteralPath $StatePath -Encoding ASCII
})
$timer.Start()
[Windows.Forms.Application]::Run($form)
