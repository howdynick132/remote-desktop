using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Windows.Forms;

static class HostedCursorSecondApp
{
    [DllImport("user32.dll")]
    static extern bool SetProcessDPIAware();

    [STAThread]
    static void Main(string[] arguments)
    {
        SetProcessDPIAware();
        Rectangle display = Screen.PrimaryScreen.Bounds;
        using (var form = new Form())
        {
            form.Text = "Second Windows cursor test app";
            form.FormBorderStyle = FormBorderStyle.FixedSingle;
            form.StartPosition = FormStartPosition.Manual;
            form.Bounds = new Rectangle(display.Left + 70, display.Top + 50, 530, 360);
            form.BackColor = Color.FromArgb(31, 153, 88);
            form.TopMost = true;
            form.Cursor = Cursors.IBeam;
            form.Shown += (sender, args) =>
            {
                form.Activate();
                form.Refresh();
                Application.DoEvents();
                var point = new Point(display.Left + 320, display.Top + 200);
                Cursor.Position = point;
                using (var bitmap = new Bitmap(1, 1))
                using (var graphics = Graphics.FromImage(bitmap))
                {
                    graphics.CopyFromScreen(point, Point.Empty, new Size(1, 1));
                    var color = bitmap.GetPixel(0, 0);
                    var state = string.Format(
                        "{{\"x\":320,\"y\":200,\"pid\":{0},\"native\":[{1},{2},{3}]}}",
                        Process.GetCurrentProcess().Id, color.R, color.G, color.B
                    );
                    File.WriteAllText(arguments[0], state);
                }
            };
            Application.Run(form);
        }
    }
}
