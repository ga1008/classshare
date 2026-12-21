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
    [STAThread] internal static int Main(string[] args){
        try{
            string name=Path.GetFileNameWithoutExtension(Process.GetCurrentProcess().MainModule.FileName);
            if(name=="mic" || name=="ffmpeg")return AssistantMicChecks.Main(args);
            Deadlines();Tap();
            AssistantCallChecks.Main(new string[0]);
            string legacy=Path.GetFullPath("ClassEcho.exe");
            return AssistantTapChecks.Main(File.Exists(legacy)?new[]{legacy}:new string[0]);
        }catch(Exception e){Console.Error.WriteLine(e);return 1;}
    }
}
}
