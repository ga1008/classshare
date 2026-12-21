// Runs only on a newly created ClassEchoTest private desktop. The throwaway
// build maps the slide class, executable and foreground to this form. Actual
// Win32 enumeration, DWM visibility, size/identity checks and PrintWindow run.
using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows.Forms;

namespace ClassEcho
{
internal static class AssistantVisionWindowProbe {
    [DllImport("kernel32")] static extern uint GetCurrentThreadId();
    [DllImport("user32")] static extern IntPtr GetThreadDesktop(uint id);
    [DllImport("user32",CharSet=CharSet.Unicode)]
    static extern bool GetUserObjectInformation(IntPtr obj,int index,StringBuilder text,int size,out int needed);

    static readonly CancellationToken none=CancellationToken.None;
    static readonly ManualResetEventSlim ready=new ManualResetEventSlim();
    static readonly ManualResetEventSlim printing=new ManualResetEventSlim();
    static readonly ManualResetEventSlim resume=new ManualResetEventSlim();
    static IntPtr selected;
    internal static IntPtr Focus;
    static volatile bool allowed,stall,rename;
    static int prints;
    static SlideForm slide;
    internal static bool Slide(IntPtr handle){return handle==selected;}
    internal static bool Source(string path){return allowed && String.Equals(path,Application.ExecutablePath,StringComparison.OrdinalIgnoreCase);}
    static void Check(bool ok,string what){if(!ok)throw new Exception(what);}
    static void Denied(Action action,string expected){
        try{action();}catch(InvalidOperationException e){Check(e.Message.Contains(expected),e.Message);return;}
        throw new Exception("accepted "+expected);
    }
    internal static void BeforePrint(){
        Interlocked.Increment(ref prints);
        if(stall){
            printing.Set();
            resume.Wait(TimeSpan.FromSeconds(8));
        }
        if(rename)slide.Invoke((Action)delegate{slide.Text="ClassEcho Fixture B";});
    }
    sealed class SlideForm : Form {
        protected override void OnPaint(PaintEventArgs e){
            e.Graphics.Clear(Color.Blue);
            e.Graphics.FillRectangle(Brushes.Yellow,50,60,190,100);
        }
    }
    static void Forms(){
        using(slide=new SlideForm{Text="ClassEcho Fixture A",ClientSize=new Size(960,540)})
        using(var other=new Form{Text="Other synthetic app",BackColor=Color.Red,ClientSize=new Size(900,480)}){
            slide.Shown+=delegate{
                selected=Focus=slide.Handle;
                slide.Refresh();
                other.Show(slide);
                ready.Set();
            };
            Application.Run(slide);
        }
    }
    static void Test(){
        var desk=new StringBuilder(128);
        int n;
        Check(GetUserObjectInformation(GetThreadDesktop(GetCurrentThreadId()),2,desk,desk.Capacity*2,out n)
              && desk.ToString().StartsWith("ClassEchoTest",StringComparison.Ordinal),"private desktop required");
        var ui=new Thread(Forms){IsBackground=true};
        ui.SetApartmentState(ApartmentState.STA);
        ui.Start();
        Check(ready.Wait(TimeSpan.FromSeconds(6)),"synthetic slide unavailable");
        try{
            Check(AssistantVision.Windows().Length==0,"untrusted executable accepted");
            allowed=true;
            var windows=AssistantVision.Windows();
            Check(windows.Length==1,"expected only synthetic slide: "+windows.Length);
            var choice=windows[0];
            Check(choice.Current() && choice.ToString().Contains("Fixture A"),"choice identity");
            Focus=IntPtr.Zero;
            Check(!choice.Current(),"lost foreground accepted");
            Denied(delegate{AssistantVision.CaptureAsync(choice,none).GetAwaiter().GetResult();},"重新选择");
            Focus=selected;
            Check(prints==0,"unexpected background capture");
            var image=AssistantVision.CaptureAsync(choice,none).GetAwaiter().GetResult();
            Check(image.IsFrozen && image.PixelWidth==960 && image.PixelHeight==540,"capture size");
            var pixels=new byte[960*540*4];
            image.CopyPixels(pixels,960*4,0);
            int yellow=4*(90*960+65);
            Check(pixels[0]==255 && pixels[2]==0 && pixels[yellow]==0 && pixels[yellow+2]==255,
                  "window pixels: "+BitConverter.ToString(pixels,0,4)+" / "+BitConverter.ToString(pixels,yellow,4)+", prints="+prints);

            stall=true;
            var watch=Stopwatch.StartNew();
            var blocked=AssistantVision.CaptureAsync(choice,none);
            Check(printing.Wait(TimeSpan.FromSeconds(2)),"print did not start");
            for(int i=0;i<30;i++)
                Denied(delegate{AssistantVision.CaptureAsync(choice,none).GetAwaiter().GetResult();},"上次");
            Denied(delegate{blocked.GetAwaiter().GetResult();},"超时");
            Check(watch.ElapsedMilliseconds<4000 && prints==2,"blocked native capture leaked or queued");
            Denied(delegate{AssistantVision.CaptureAsync(choice,none).GetAwaiter().GetResult();},"上次");
            // Local files have an independent gate even while the HWND is hung.
            Denied(delegate{AssistantVision.LoadAsync("relative.png",none).GetAwaiter().GetResult();},"本机");
            stall=false;
            resume.Set();
            Check(SpinWait.SpinUntil(delegate{
                try{return AssistantVision.CaptureAsync(choice,none).GetAwaiter().GetResult()!=null;}
                catch(InvalidOperationException e){if(!e.Message.Contains("上次"))throw;return false;}
            },2000),"busy gate did not recover");
            rename=true;
            Denied(delegate{AssistantVision.CaptureAsync(choice,none).GetAwaiter().GetResult();},"重新选择");
            Check(!choice.Current(),"title changed mid-capture");
            var fresh=AssistantVision.Windows()[0];
            slide.Invoke((Action)delegate{slide.ClientSize=new Size(1024,576);});
            Check(!fresh.Current(),"resized window accepted");
            var last=AssistantVision.Windows()[0];
            slide.Invoke((Action)delegate{slide.Close();});
            Check(ui.Join(3000) && !last.Current(),"closed window accepted");
        }finally{
            resume.Set();
            if(ui.IsAlive && slide!=null && !slide.IsDisposed)slide.BeginInvoke((Action)delegate{slide.Close();});
            ui.Join(3000);
        }
    }
    [STAThread]
    static int Main(){
        try{
            Test();
            File.WriteAllText("result.txt","Private desktop synthetic PrintWindow OK: identity, selection, loss, timeout, 30 busy denials, recovery");
            return 0;
        }catch(Exception e){
            File.WriteAllText("result.txt",e.ToString());return 1;
        }
    }
}
}
