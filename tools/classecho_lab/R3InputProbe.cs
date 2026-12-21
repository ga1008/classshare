using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading.Tasks;
using System.Windows.Interop;
using NAudio.Wave;

// Only this test executable includes these substitutes. No Windows Raw Input
// registration, global foreground query, Office launch or audio endpoint opens.
namespace NAudio.Wave {
    sealed class WaveFormat {internal WaveFormat(int hz,int bits,int channels){}}
    sealed class WaveInEvent : IDisposable {
        internal static WaveInEvent Active;
        internal static int Opens,Reads;
        internal static string[] Names;
        internal static Action Reading,Opening;
        internal static int DeviceCount {get{return Names.Length;}}
        internal static string At(int index){Reads++;if(Reading!=null)Reading();return Names[index];}
        internal static WaveInEvent GetCapabilities(int index){throw new InvalidOperationException();}
        internal string ProductName {get{return "USB Mic";}}
        internal int DeviceNumber,BufferMilliseconds,NumberOfBuffers;
        internal WaveFormat WaveFormat;
        internal byte[] Buffer;
        internal int BytesRecorded {get{return Buffer.Length;}}
        internal Exception Exception {get;set;}
        internal event Action<object,WaveInEvent> DataAvailable,RecordingStopped;
        internal void StartRecording(){Active=this;Opens++;if(Opening!=null)Opening();}
        internal void StopRecording(){RecordingStopped(this,this);}
        internal void Emit(byte[] pcm){Buffer=pcm;DataAvailable(this,this);}
        public void Dispose(){Active=null;}
    }
}

namespace ClassEcho {
internal static class PresenterDevices {
    [DllImport("user32",EntryPoint="GetActiveWindow")]
    internal static extern IntPtr GetForegroundWindow();
}
internal static class PresenterMedia {
    internal sealed class Channel {
        internal static bool Registered,Slides,Connected;
        internal static Channel Pair(IntPtr kb,string product,IntPtr media){return new Channel();}
        internal bool Present(){return Connected;}
        internal bool Listen(IntPtr hwnd,bool slides){Slides=slides;return Registered=true;}
        internal void Stop(IntPtr hwnd){Registered=false;}
        internal void Report(IntPtr w,IntPtr raw,IntPtr fg,Action<ushort> consume){throw new InvalidOperationException();}
    }
}

internal static class R3InputProbe {
    const BindingFlags Flags=BindingFlags.NonPublic|BindingFlags.Instance;
    static void Check(bool ok,string why){if(!ok)throw new InvalidOperationException(why);}
    static void Microphones(){
        string a=AssistantCallInput.Label("USB Mic","A"),b=AssistantCallInput.Label("USB Mic","B");
        Check(a!=b,"identical names collapsed");
        for(int i=0;i<50;i++)for(int mode=0;mode<9;mode++){
            int before=WaveInEvent.Opens,frames=0;
            var closed=new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
            WaveInEvent.Reading=WaveInEvent.Opening=null;
            WaveInEvent.Reads=0;
            WaveInEvent.Names=new[]{a,b};
            switch(mode){
            case 0:closed.SetResult(true);break;
            case 1:WaveInEvent.Reading=()=>{if(WaveInEvent.Reads==3)closed.SetResult(true);};break;
            case 2:WaveInEvent.Names=new[]{a,a};break;
            case 3:WaveInEvent.Opening=()=>WaveInEvent.Names=new[]{b,a};break;
            case 4:WaveInEvent.Opening=()=>WaveInEvent.Names=new[]{a,a};break;
            }
            var task=AssistantCallInput.Listen(a,closed.Task,(pcm,n)=>frames++);
            if(mode>=5){
                var mic=WaveInEvent.Active;
                Check(mic!=null && mic.DeviceNumber==0,"selected microphone");
                byte[] pcm={1,2,3,4};
                mic.Emit(pcm);
                Check(frames==1 && pcm.All(x=>x==0),"input buffer retention");
                if(mode==5)mic.StopRecording();
                if(mode==6)mic.Exception=new IOException();
                if(mode==7)WaveInEvent.Names=new[]{b,a};
                closed.SetResult(true);
            }
            bool failed=false;
            try{Check(task.Wait(1500),"stuck input driver");}
            catch(AggregateException e){
                if(!(e.InnerException is InvalidOperationException))throw;
                failed=true;
            }
            Check(failed==(mode>=2 && mode<=7),"device state "+mode);
            Check(WaveInEvent.Opens==before+(mode>=3?1:0) && WaveInEvent.Active==null,"late or extra open");
        }
        Console.WriteLine("PASS 9 x 50 synthetic mic scenarios incl. delayed lookup, reorder, duplicates, loss and recovery");
    }

    [StructLayout(LayoutKind.Sequential,CharSet=CharSet.Unicode)]
    struct WindowClass {
        internal uint Style;
        internal WindowProc Proc;
        internal int ClassBytes,WindowBytes;
        internal IntPtr Instance,Icon,Cursor,Background;
        internal string Menu,Name;
    }
    delegate IntPtr WindowProc(IntPtr hwnd,uint msg,IntPtr w,IntPtr l);
    static readonly WindowProc handler=DefWindowProc;
    [DllImport("user32",CharSet=CharSet.Unicode)] static extern IntPtr DefWindowProc(IntPtr hwnd,uint msg,IntPtr w,IntPtr l);
    [DllImport("user32",CharSet=CharSet.Unicode)] static extern ushort RegisterClass(ref WindowClass wc);
    [DllImport("user32",CharSet=CharSet.Unicode)] static extern IntPtr CreateWindowEx(uint ext,string cls,string title,uint style,int x,int y,int width,int height,IntPtr parent,IntPtr menu,IntPtr instance,IntPtr param);
    [DllImport("user32")] static extern bool DestroyWindow(IntPtr hwnd);
    [DllImport("user32")] static extern IntPtr SetActiveWindow(IntPtr hwnd);
    [DllImport("user32")] static extern IntPtr SetFocus(IntPtr hwnd);
    [DllImport("user32")] static extern IntPtr SetCapture(IntPtr hwnd);
    [DllImport("user32")] static extern bool ReleaseCapture();
    [DllImport("user32")] static extern bool EnableWindow(IntPtr hwnd,bool enabled);
    [DllImport("user32")] static extern IntPtr GetThreadDesktop(uint tid);
    [DllImport("kernel32")] static extern uint GetCurrentThreadId();
    [DllImport("user32",CharSet=CharSet.Unicode)] static extern bool GetUserObjectInformation(IntPtr obj,uint index,StringBuilder value,int size,out int needed);
    static void Activate(IntPtr hwnd){
        SetActiveWindow(hwnd);SetFocus(hwnd);
        Check(PresenterDevices.GetForegroundWindow()==hwnd,"private desktop activation");
    }
    static void Message(PresenterRemote remote,IntPtr hwnd,int msg,int w,int l){
        var args=new object[]{hwnd,msg,new IntPtr(w),new IntPtr(l),false};
        typeof(PresenterRemote).GetMethod("Hook",Flags).Invoke(remote,args);
        Check(!(bool)args[4],"normal Windows action consumed");
    }
    static void Exercise(IntPtr host,IntPtr editor,IntPtr slide){
        int clicks=0,cancels=0,lost=0;
        PresenterMedia.Channel.Connected=true;
        Activate(slide);
        Func<PresenterRemote> open=()=>PresenterRemote.Open(host,new IntPtr(1),"fake",new IntPtr(2),
            0xe9,()=>clicks++,()=>cancels++,()=>lost++);
        var report=typeof(PresenterRemote).GetMethod("Report",Flags);
        var gap=typeof(PresenterRemote).GetField("lastPoll",Flags);
        using(var remote=open()){
            Check(!remote.SafeForeground && !PresenterMedia.Channel.Registered,"class alone trusted");
            // Allow only the lab's own process in this private child, after
            // testing native rejection. Do not replace any native window APIs.
            var images=(string[])typeof(PresenterRemote).GetField("officeImages",BindingFlags.Static|BindingFlags.NonPublic).GetValue(null);
            images[0]=Process.GetCurrentProcess().MainModule.FileName;
            remote.Poll();
            Check(remote.SafeForeground && PresenterMedia.Channel.Slides,"approved slide");
            SetCapture(slide);
            try{Check(!remote.SafeForeground,"drag capture");}finally{ReleaseCapture();}
            EnableWindow(host,false);
            Check(!remote.SafeForeground,"modal assistant");
            EnableWindow(host,true);
            Activate(host);remote.Poll();
            Check(remote.SafeForeground && !PresenterMedia.Channel.Slides,"assistant");
            var watch=Stopwatch.StartNew();
            long t=0;
            Action<ushort> edge=key=>report.Invoke(remote,new object[]{key,t+=100});
            for(int i=0;i<300;i++){
                Activate(slide);remote.Poll();
                Check(remote.SafeForeground,"slide rearm");
                t+=1000;edge(0xe9);edge(0);
                Check(clicks==i+1,"valid click");
                t+=1000;edge(0xe9);
                int before=cancels;
                switch(i%6){
                case 0:Activate(editor);remote.Poll();break;
                case 1:Message(remote,host,0x1c,1,0);break;
                case 2:Message(remote,host,0x211,0,0);break;
                case 3:Message(remote,host,0x231,0,0);break;
                case 4:Message(remote,host,0x218,4,0);break;
                case 5:gap.SetValue(remote,(long)gap.GetValue(remote)-751);break;
                }
                Check(!remote.SafeForeground,"stale foreground retained");
                edge(0);
                Check(clicks==i+1 && cancels==before+1 && !PresenterMedia.Channel.Registered,"old up completed");
            }
            Console.WriteLine("PASS private HWND screenClass native rejection + fixture image, editor, capture, modal, 300 clicks + 6 x 50 interruptions, elapsed_ms="+watch.ElapsedMilliseconds);
        }
        for(int i=0;i<50;i++){
            Activate(slide);
            using(var remote=open()){
                Check(remote.SafeForeground,"replug");
                Message(remote,host,0xfe,2,i%2+1);
                Check(lost==i+1 && !remote.SafeForeground && !PresenterMedia.Channel.Registered,"lost device");
                remote.Poll();
                Check(!remote.SafeForeground,"reused handle resurrected old binding");
            }
        }
        Console.WriteLine("PASS 50 synthetic endpoint and keyboard removals, no automatic rebind");
    }
    static void Windows(){
        int needed;
        var name=new StringBuilder(128);
        Check(GetUserObjectInformation(GetThreadDesktop(GetCurrentThreadId()),2,name,256,out needed) &&
              name.ToString().StartsWith("ClassEchoTest",StringComparison.Ordinal),"private desktop required");
        var wc=new WindowClass{Name="screenClass",Proc=handler,Instance=Marshal.GetHINSTANCE(typeof(R3InputProbe).Module)};
        Check(RegisterClass(ref wc)!=0,"class");
        using(var host=new HwndSource(new HwndSourceParameters("fixture-host"){WindowStyle=0x10000000}))
        using(var editor=new HwndSource(new HwndSourceParameters("fixture-editor"){WindowStyle=0x10000000})){
            var slide=CreateWindowEx(0,wc.Name,"fixture",0x90000000,0,0,120,80,IntPtr.Zero,IntPtr.Zero,wc.Instance,IntPtr.Zero);
            Check(slide!=IntPtr.Zero,"window");
            try{Exercise(host.Handle,editor.Handle,slide);}finally{DestroyWindow(slide);}
        }
    }
    [STAThread] static int Main(){
        using(var log=new StreamWriter("input-results.txt")){
            Console.SetOut(log);
            try{Microphones();Windows();return 0;}
            catch(Exception e){Console.WriteLine(e);return 1;}
        }
    }
}
}
