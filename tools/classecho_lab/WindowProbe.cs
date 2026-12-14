// Isolated desktop only. The only HWND exported is our own synthetic lesson window.
using System;
using System.Drawing;
using System.IO;
using System.Windows.Forms;
using System.Diagnostics;
using System.Drawing.Imaging;
using System.Runtime.InteropServices;
using System.Threading;

class WindowProbe
{
    [DllImport("user32.dll")]
    static extern bool PrintWindow(IntPtr hwnd, IntPtr dc, uint flags);

    [STAThread]
    static int Main()
    {
        try {
            using (var lesson = new Form())
            using (var secret = new Form())
            using (var frame = new Bitmap(640,360,PixelFormat.Format24bppRgb))
            using (var graphics = Graphics.FromImage(frame))
            using (var output = new FileStream("frames.bgr", FileMode.CreateNew, FileAccess.Write, FileShare.Read))
            {
                foreach (Form f in new[] { lesson, secret }) {
                    f.FormBorderStyle = FormBorderStyle.None;
                    f.StartPosition = FormStartPosition.Manual;
                    f.Bounds = new Rectangle(100,100,640,360);
                }
                lesson.BackColor = Color.Teal;
                secret.BackColor = Color.Magenta;
                lesson.Show();
                secret.Show();
                secret.BringToFront();
                var pixels = new byte[640*360*3];
                var clock = Stopwatch.StartNew();
                for (int n = 0; n < 48; ++n) {
                    // QPC is shared by Windows processes, including Python's perf_counter.
                    var stamp = (double)Stopwatch.GetTimestamp() / Stopwatch.Frequency;
                    // Simulated session lock: revoke the source, no last-frame replay.
                    bool allowed = n < 36;
                    lesson.BackColor = n < 18 ? Color.Teal : Color.Navy;
                    Application.DoEvents();
                    graphics.Clear(Color.Black);
                    if (allowed) {
                        var dc = graphics.GetHdc();
                        try {
                            if (!PrintWindow(lesson.Handle, dc, 1)) throw new Exception("No target window");
                        } finally { graphics.ReleaseHdc(dc); }
                    }
                    var bitmap = frame.LockBits(new Rectangle(0,0,640,360), ImageLockMode.ReadOnly, frame.PixelFormat);
                    try { Marshal.Copy(bitmap.Scan0, pixels, 0, pixels.Length); }
                    finally { frame.UnlockBits(bitmap); }
                    output.Write(BitConverter.GetBytes(stamp),0,8);
                    output.Write(pixels,0,pixels.Length);
                    output.Flush();
                    Thread.Sleep(Math.Max(0,(int)((n+1)*1000/12-clock.ElapsedMilliseconds)));
                }
                return 0;
            }
        } catch(Exception ex) {
            File.WriteAllText("error.log",ex.ToString());
            return 1;
        }
    }
}
