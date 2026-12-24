using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Threading;

namespace ClassEcho {
internal static class AssistantR3Probe {
    static void Require(bool ok,string why){if(!ok)throw new InvalidOperationException(why);}
    static void Drain(){
        var frame=new DispatcherFrame();
        Dispatcher.CurrentDispatcher.BeginInvoke(DispatcherPriority.ApplicationIdle,new Action(()=>frame.Continue=false));
        Dispatcher.PushFrame(frame);
    }
    static void Until(Func<bool> done){
        var watch=Stopwatch.StartNew();
        while(!done()){
            Require(watch.ElapsedMilliseconds<4000,"dispatcher timeout");
            Drain();Thread.Yield();
        }
    }
    static void RemoteInputs(){
        long now=20000;
        int count=0;
        var pcm=Enumerable.Repeat((byte)20,9600).ToArray();
        using(var c=new AssistantCall(s=>{},s=>{throw new Exception("unreviewed");},()=>now,
                (bytes,t)=>{count++;return Task.FromResult("教师先核对");}){Shared=true})
        using(var pad=new AssistantCallPad(c,null,()=>now)){
            for(int n=0;n<50;n++){
                foreach(string device in new[]{"F13","F14"}){
                    for(int type=0;type<6;type++){
                        now+=80;var id=pad.Bind(pad.Challenge("room",1,device,true),"room",1,device,
                            (AssistantCallPad.Capabilities)15,true);
                        var down=pad.Receive(id,1,device,"call",1,AssistantCallPad.Edge.Down,0);
                        Require(c.Listening && !c.Begin("touch") && !c.Begin("shortcut"),"overlap");
                        Require(c.Import(pcm).Result==null,"near overlap");
                        Require(down==pad.Receive(id,1,device,"call",1,AssistantCallPad.Edge.Down,0),"bounce");
                        c.Feed(pcm,0,pcm.Length);now+=300;
                        c.End("touch");
                        pad.Receive(id,1,device=="F13"?"F14":"F13","call",2,AssistantCallPad.Edge.Up,0);
                        Require(c.Listening,"different source released");
                        if(type==0){now+=450;pad.Check();}
                        if(type==1)pad.Receive(id,1,device,"call",2,AssistantCallPad.Edge.Disconnected,0);
                        if(type==2)pad.Receive(id,1,device,"call",3,AssistantCallPad.Edge.Up,0);
                        if(type==3)pad.Receive(id,1,device,"other",2,AssistantCallPad.Edge.Up,0);
                        if(type==4)pad.Revoke();
                        if(type==5){now+=15000;pad.Check();}
                        pad.Receive(id,1,device,"call",2,AssistantCallPad.Edge.Up,0);
                        Require(!c.Active && count==n,"invalid up");
                    }
                }
                now+=80;
                Require(c.Import(new byte[8001]).Result==null && c.Import(new byte[480002]).Result==null,"pcm size");
                var imported=c.Import(pcm);
                Require(!c.Begin("shortcut"),"import lost source");
                Until(()=>imported.IsCompleted);
                Require(imported.Result=="教师先核对" && count==n+1,"phone import");
            }
        }
        Require(NearPhone.Normalize("Podium01.School.edu")=="podium01.school.edu" &&
             NearPhone.Normalize("bad..edu")=="" && NearPhone.Normalize("evil:99/path")=="" &&
             NearPhone.Normalize("192.168.0.1")=="","near DNS");
        var tap=new AssistantAudioTap(0,"room",false,true);
        System.Threading.Thread.Sleep(3);
        var audio=new byte[320];var owner=new object();
        tap.Block(audio,0,320,10);
        Require(tap.ReservePhone(owner) && !tap.ReservePhone(new object()),"phone exclusion");
        tap.Release();tap.EndPhone(new object());
        Require(tap.PhoneLive(owner) && tap.Block(audio,0,320,20) && !tap.Begin((a,b,c)=>{}),"private interval");
        tap.Lost=true;
        Require(!tap.PhoneLive(owner),"lost microphone");
        tap.EndPhone(owner);tap.Close();
        Require(PresenterDevices.AccessoryKey(124) && PresenterDevices.AccessoryKey(135) &&
            !PresenterDevices.AccessoryKey(123) && !PresenterDevices.AccessoryKey(136),"pedal codes");
        Require(NearPhone.Fresh(14999,749) && !NearPhone.Fresh(1000,750) && !NearPhone.Fresh(15001,10),"near cut");
        string root=Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
        Require(PresenterRemote.InstalledShow(root+@"\Google\Chrome\Application\chrome.exe","Chrome_WidgetWin_1") &&
            PresenterRemote.InstalledShow(root+@"\Adobe\Acrobat DC\Acrobat\Acrobat.exe","AcrobatSDIWindow") &&
            !PresenterRemote.InstalledShow(root+@"\Unverified\chrome.exe","Chrome_WidgetWin_1"),"auto show");
        Require(PresenterRemote.WpsShow(root+@"\Kingsoft\WPS Office\12.1.2\office6\wpp.exe","wppSlideShowWindow"),"wps");
        Require(!PresenterRemote.WpsShow(@"D:\Temp\office6\wpp.exe","wppSlideShowWindow"),"wps origin");
        foreach(var kind in new[]{"pdf","broadcast","browser"}){
            string path=root+@"\Room\demo.exe",plan=kind+"|"+path+"|VerifiedWindow";
            Require(PresenterRemote.ApprovedShow(path,"VerifiedWindow",plan) &&
                !PresenterRemote.ApprovedShow(path,"Editor",plan) &&
                !PresenterRemote.ApprovedShow(@"D:\demo.exe","VerifiedWindow",plan),"managed show");
        }
        Require(AssistantKeys.PageKey(33) && AssistantKeys.PageKey(34) && !AssistantKeys.PageKey(124),"reserved");
        Console.WriteLine("PASS remote: 2 x 6 x 50 input conflicts, 50 isolated PCM, 749/750ms and presentation rules");
    }
    static void Deadlines(){
        long now=1000;
        int recognized=0,decoded=0;
        string state="";
        byte[] pcm=Enumerable.Repeat((byte)20,8000).ToArray();
        TaskCompletionSource<string> gate=null;
        using(var call=new AssistantCall(s=>state=s,s=>recognized++,()=>Interlocked.Read(ref now),
            (audio,token)=>{
                Interlocked.Increment(ref decoded);
                return gate.Task;
            }){Shared=true}){
            for(int i=0;i<50;i++)for(int mode=0;mode<5;mode++){
                int before=decoded,prior=recognized;
                now+=50;
                gate=new TaskCompletionSource<string>(TaskCreationOptions.RunContinuationsAsynchronously);
                Require(call.Begin("pen"),"press");
                call.Feed(pcm,0,pcm.Length);now+=300;
                call.End("pen");
                if(mode==0)now+=9500; // release waited in the dispatcher queue
                else{
                    Until(()=>decoded>before);
                    if(mode==1)now+=9500; // decoder disregarded its token
                    if(mode==2)call.Cancel();
                    gate.SetResult("已完成");
                    Require(call.Settled.Wait(2000),"decoder failed to settle");
                    if(mode==3)now+=9500; // decoded in time, UI stalled
                    if(mode==4)now+=9499;
                }
                Until(()=>!call.Active);
                Drain();
                Require(decoded==before+(mode==0?0:1),"late or duplicate decode");
                Require(recognized==prior+(mode==4?1:0),"late result or failed recovery");
                if(mode!=2 && mode!=4)Require(state.Contains("超时"),"missing timeout feedback");
            }
        }
        Console.WriteLine("PASS 50 each: queued, decoding, canceled, delayed delivery, just-in-time recovery");
    }
    static void Tap(){
        while(AssistantAudioTap.Now==0)Thread.Sleep(1);
        var tap=new AssistantAudioTap(0,"fake",false,true);
        int end=0,copied=0;
        byte[] pcm=new byte[3200];
        Func<bool> block=()=>tap.Block(pcm,0,pcm.Length,end+=100);
        Action<byte[],int,int> feed=(buf,start,n)=>copied++;
        block();
        tap.Narrating(true);
        Require(block() && !tap.Begin(feed),"speaker and command overlap");
        tap.Narrating(false);
        Require(tap.Begin(feed),"interrupted press");
        for(int j=0;j<4;j++)Require(block() && copied==0,"speaker tail fed back into decoder");
        Thread.Sleep(100);
        Require(block() && copied==1,"interrupted call never resumed");
        tap.Release();
        // A delayed USB flush returns multiple pre-press 100 ms frames.
        Thread.Sleep(240);
        Require(tap.Begin(feed),"stalled microphone");
        Require(block() && block() && block() && copied==1,"backlog entered command");
        Require(block() && copied==2,"no fresh audio");
        tap.Release();
        // A failing callback from an old press cannot release its successor.
        Require(tap.Begin((data,offset,n)=>{
            tap.Release();
            Require(tap.Begin(feed),"second press");
            throw new IOException();
        }),"first press");
        Require(block() && block() && block() && block() && copied==3,"new press lost after late failure");
        tap.Release();tap.Close();
        Console.WriteLine("PASS narration, output tail, 240 ms backlog, delayed callback failure");
    }
    static void Passive(string path){
        // No endpoint, output device, clock sleep, cloud or wake model.
        var input=File.ReadAllBytes(path);
        Require(input.Length>=640 && input.Length<=384000,"PCM fixture");
        int onset=0;
        var tap=new AssistantAudioTap(0,"fixture",false,true);
        try{
            for(int i=1;i<=1800000;i++){
                if(onset+640>input.Length)onset=0;
                Require(!tap.Block(input,onset,640,i*20),"passive input unexpectedly activated");
                onset+=640;
            }
            Console.WriteLine("PASS 10h repeated PCM sample time, 1800000 passive blocks, no physical button or wake path");
        }finally{tap.Close();Array.Clear(input,0,input.Length);}
    }
    [STAThread] internal static int Main(string[] args){
        try{
            string name=Path.GetFileNameWithoutExtension(Process.GetCurrentProcess().MainModule.FileName);
            if(name=="mic" || name=="ffmpeg")return AssistantMicChecks.Main(args);
            NearChannelProbe.Run();RemoteInputs();Deadlines();Tap();
            if(args.Length==1)Passive(args[0]);
            AssistantCallChecks.Main(new string[0]);
            string legacy=Path.GetFullPath("ClassEcho.exe");
            return AssistantTapChecks.Main(File.Exists(legacy)?new[]{legacy}:new string[0]);
        }catch(Exception e){Console.Error.WriteLine(e);return 1;}
    }
}
}
