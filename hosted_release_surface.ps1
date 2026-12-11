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
    [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr context);
    [DllImport("user32.dll")] public static extern uint GetDpiForWindow(IntPtr window);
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
    [StructLayout(LayoutKind.Explicit, CharSet=CharSet.Unicode, Size=220)]
    private struct VideoMode {
        [FieldOffset(68)] public ushort Size;
        [FieldOffset(72)] public uint Fields;
        [FieldOffset(168)] public uint Bpp;
        [FieldOffset(172)] public uint Width;
        [FieldOffset(176)] public uint Height;
        [FieldOffset(184)] public uint Frequency;
    }
    [DllImport("user32.dll", CharSet=CharSet.Unicode, EntryPoint="EnumDisplaySettingsW")]
    private static extern bool EnumDisplaySettings(string device, int index, ref VideoMode mode);
    [DllImport("user32.dll", CharSet=CharSet.Unicode, EntryPoint="ChangeDisplaySettingsW")]
    private static extern int ChangeDisplaySettings(ref VideoMode mode, uint flags);
    private static VideoMode ReadCurrentMode() {
        var current = new VideoMode { Size = 220 };
        if (!EnumDisplaySettings(null, -1, ref current)) throw new InvalidOperationException();
        return current;
    }
    public static int[] ResizeMonitor() {
        var current = ReadCurrentMode();
        for (int i = 0; i < 180; i++) {
            var selected = new VideoMode { Size = 220 };
            if (!EnumDisplaySettings(null, i, ref selected)) break;
            if (selected.Width == current.Width && selected.Height == current.Height) continue;
            if (selected.Width < 800 || selected.Height < 600 || selected.Bpp != current.Bpp ||
                selected.Frequency != current.Frequency) continue;
            if (ChangeDisplaySettings(ref selected, 2) != 0 || ChangeDisplaySettings(ref selected, 0) != 0) continue;
            var actual = ReadCurrentMode();
            return new[] { (int)current.Width, (int)current.Height, (int)actual.Width, (int)actual.Height };
        }
        return new[] { (int)current.Width, (int)current.Height, (int)current.Width, (int)current.Height };
    }
    public static int[] PointerState() {
        var info = new CursorInfo { Size = Marshal.SizeOf(typeof(CursorInfo)) };
        return new[] { GetCursorInfo(ref info) ? info.Flags : -1,
            info.ScreenPosition.X, info.ScreenPosition.Y };
    }
}
'@
if (![CursorFixture]::SetProcessDpiAwarenessContext([IntPtr](-4))) {
    [void] [CursorFixture]::SetProcessDPIAware()
}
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
    if ($parts[1] -eq 'hide') {
        $form.Hide()
        @{sequence = [int]$parts[0]; hidden = -not $form.Visible} |
            ConvertTo-Json -Compress | Set-Content -LiteralPath $StatePath -Encoding ASCII
        return
    }
    if (!$form.Visible) { $form.Show() }
    if ($parts[1] -eq 'resolution') {
        $transition = [CursorFixture]::ResizeMonitor()
        @{ sequence = [int]$parts[0]; before = @($transition[0],$transition[1]); after = @($transition[2],$transition[3]) } |
            ConvertTo-Json -Compress | Set-Content -LiteralPath $StatePath -Encoding ASCII
        return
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
       actualDpi = [CursorFixture]::GetDpiForWindow($form.Handle);
       acceptedMove = $moved; showCalls = $script:cursorShowCalls; fixtureSession = (Get-Process -Id $PID).SessionId;
       consoleSession = [CursorFixture]::WTSGetActiveConsoleSessionId() } |
        ConvertTo-Json -Compress | Set-Content -LiteralPath $StatePath -Encoding ASCII
})
$timer.Start()
[Windows.Forms.Application]::Run($form)
