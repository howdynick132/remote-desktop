// Modeless, temporary input/video target used only by the live QA scripts.
using System;
using System.Drawing;
using System.Windows.Forms;
using System.Runtime.InteropServices;

class TestPattern : Form {
    [DllImport("user32.dll")] static extern bool SetWindowPos(IntPtr window,IntPtr after,int x,int y,int width,int height,uint flags);
    [DllImport("user32.dll")] static extern bool SetProcessDPIAware();
    [StructLayout(LayoutKind.Sequential)] struct NativePoint {public int x,y;}
    [StructLayout(LayoutKind.Sequential)] struct MinMax {public NativePoint reserved,maxSize,maxPosition,minTrack,maxTrack;}
    protected override void WndProc(ref Message message) {
        base.WndProc(ref message);
        if(message.Msg==0x24) {
            var limits=(MinMax)Marshal.PtrToStructure(message.LParam,typeof(MinMax));
            limits.maxTrack=new NativePoint{x=8192,y=8192};
            Marshal.StructureToPtr(limits,message.LParam,false);
        }
    }
    int tick, keyCount;
    bool gameCursor;
    Rectangle savedBounds;
    readonly Timer timer = new Timer();
    TestPattern() {
        Text="PreVNC live QA - temporary video and input pattern";
        StartPosition=FormStartPosition.Manual;
        Location=new Point(200,150); ClientSize=new Size(1000,600);
        DoubleBuffered=true; KeyPreview=true;
        KeyDown+=(sender,e)=>{
            if(e.KeyCode==Keys.F9) SetGameCursor(!gameCursor);
            if(e.KeyCode==Keys.F10) {
                SetGameCursor(true);
                // Simulate a game requesting a saved 1440p fullscreen surface,
                // not an ordinary 1080p app merely covering the monitor.
                Bounds=new Rectangle(0,0,2560,1440);
                SetWindowPos(Handle,IntPtr.Zero,0,0,2560,1440,4|32|64);
                Console.WriteLine("REQUEST 1440 "+ClientSize.Width+"x"+ClientSize.Height);Console.Out.Flush();
                e.SuppressKeyPress=true;
            }
            if(e.KeyCode==Keys.Escape) SetGameCursor(false);
            if(e.KeyCode==Keys.F8) {
                keyCount++; Console.WriteLine("KEY F8"); Console.Out.Flush(); Invalidate();
            }
        };
        Deactivate+=(sender,e)=>SetGameCursor(false);
        FormClosing+=(sender,e)=>SetGameCursor(false);
        MouseMove+=(sender,e)=>{if(!gameCursor)Cursor=e.X<400?Cursors.SizeWE:Cursors.Default;};
        timer.Interval=16; timer.Tick+=(sender,e)=>{tick++;Invalidate();}; timer.Start();
    }
    void SetGameCursor(bool enabled) {
        if(gameCursor==enabled)return;
        gameCursor=enabled;
        if(enabled){savedBounds=Bounds;FormBorderStyle=FormBorderStyle.None;Bounds=Screen.PrimaryScreen.Bounds;System.Windows.Forms.Cursor.Clip=RectangleToScreen(ClientRectangle);System.Windows.Forms.Cursor.Hide();}
        else{System.Windows.Forms.Cursor.Clip=Rectangle.Empty;System.Windows.Forms.Cursor.Show();FormBorderStyle=FormBorderStyle.Sizable;Bounds=savedBounds;}
        Console.WriteLine(enabled?"CAPTURE ON":"CAPTURE OFF");Console.Out.Flush();
    }
    protected override void OnPaint(PaintEventArgs e) {
        e.Graphics.Clear(Color.FromArgb(18,26,38));
        using(var font=new Font("Segoe UI",24))
            e.Graphics.DrawString("Live hardware video / remote input test",font,Brushes.White,30,25);
        using(var font=new Font("Segoe UI",15)) {
            e.Graphics.DrawString("1920x1080 stream - 60 fps target - host Hz unchanged",font,Brushes.LightGray,30,85);
            e.Graphics.DrawString("Frame "+tick+" | F8 received "+keyCount+" times",font,Brushes.White,30,135);
        }
        e.Graphics.FillRectangle(keyCount%2==0?Brushes.Blue:Brushes.Lime,30,190,140,100);
        e.Graphics.FillRectangle(Brushes.Orange,30+(tick*8)%850,350,80,80);
        e.Graphics.DrawRectangle(Pens.White,1,1,ClientSize.Width-3,ClientSize.Height-3);
        e.Graphics.FillRectangle(Brushes.Red,0,0,60,60);
        e.Graphics.FillRectangle(Brushes.Lime,ClientSize.Width-60,0,60,60);
        e.Graphics.FillRectangle(Brushes.Blue,0,ClientSize.Height-60,60,60);
        e.Graphics.FillRectangle(Brushes.White,ClientSize.Width-60,ClientSize.Height-60,60,60);
    }
    [STAThread] static void Main() {SetProcessDPIAware();Application.EnableVisualStyles();Application.Run(new TestPattern());}
}
