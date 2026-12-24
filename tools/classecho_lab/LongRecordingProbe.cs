using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Threading;
using System.Threading.Tasks;

namespace ClassEcho {
// Accelerated synthetic microphone. The clock is derived from PCM bytes, never wall time.
internal static class LongRecordingProbe {
    const string pass="temporary testing key";
    static void Need(bool ok,string label){if(!ok)throw new Exception(label);}
    sealed class Lesson : Stream {
        internal readonly byte[] speech=File.ReadAllBytes("fixture.pcm");
        internal long remain;
        internal Func<bool> pace;
        int next;
        internal Lesson(int ms){remain=ms*32L;}
        public override int Read(byte[] dest,int i,int count){
            count=(int)Math.Min(remain,Math.Min(count,2579));
            if(pace!=null)while(!pace())Thread.Sleep(10);
            int filled=0;
            while(filled<count) {
                int take=Math.Min(count-filled,speech.Length-next);
                Buffer.BlockCopy(speech,next,dest,i+filled,take);
                next=(next+take)%speech.Length;
                filled+=take;
            }
            remain-=count;
            return count;
        }
        public override Task<int> ReadAsync(byte[] b,int i,int n,CancellationToken ct){return Task.FromResult(Read(b,i,n));}
        public override bool CanRead{get{return true;}}
        public override bool CanWrite{get{return false;}}
        public override bool CanSeek{get{return false;}}
        public override long Length{get{throw new NotSupportedException();}}
        public override long Position{get{throw new NotSupportedException();}set{throw new NotSupportedException();}}
        public override void Flush(){}
        public override long Seek(long o,SeekOrigin s){throw new NotSupportedException();}
        public override void SetLength(long l){throw new NotSupportedException();}
        public override void Write(byte[] b,int i,int n){throw new NotSupportedException();}
    }
    static ClassroomVault New(){
        var v=ClassroomVault.Create(Environment.CurrentDirectory,pass,"qa",ClassroomVault.Key(),"模拟课",false);
        v.Data.Running=true;v.Save();return v;
    }
    static ClassroomRecognizer MockAsr(int port){
        var model=new ClassroomRecognizer("ali","sk-FIXTURE_FOR_TESTS");
        var flags=System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic;
        var endpoint=typeof(ClassroomRecognizer).GetField("endpoint",flags);
        var fixture=new Uri("http://127.0.0.1:"+port+"/compatible-mode/v1/chat/completions");
        endpoint.SetValue(model,fixture);
        Need(fixture.Equals(endpoint.GetValue(model)),"isolated mock");
        return model;
    }
    static async Task Long(bool useModel,int paced,int port,bool calls){
        int fast=Environment.GetEnvironmentVariable("CE_LAB_FAST_MINUTES")=="120"?120:90;
        int target=paced>0?paced*1000:fast*60000+123,head=0,progress=0,expected=0;
        Console.WriteLine("source=synthetic paced_seconds="+paced+" media_ms="+target);
        var watch=Stopwatch.StartNew();
        string dir;
        using(var clip=new Lesson(target))
        using(var vault=New())
        using(var commands=calls?new ClassroomRecognizer("small"):null)
        using(var model=port>0?MockAsr(port):useModel?new ClassroomRecognizer("small"):null){
            dir=vault.Folder;
            Func<byte[],CancellationToken,Task<string>> decode=(pcm,ct)=>Task.FromResult("模拟字幕");
            if(model!=null)decode=model.Recognize;
            if(calls){await commands.Recognize(new byte[2],CancellationToken.None);watch.Restart();}
            var tap=new AssistantAudioTap(0,"synthetic",port>0,true);
            int captions=0;
            tap.Transcript=(ev,from,until)=>{if(ev.Kind=="transcript")Interlocked.Increment(ref captions);};
            int round=0;
            int[] edges={300000,2700000,5340000};
            var input=new MemoryStream();
            var replies=new List<Task<string>>();
            using(var live=new ClassroomLive(vault,port>0?"ali":"small",decode,null,tap)){
                if(paced>0)clip.pace=()=>watch.ElapsedMilliseconds>=head;
                // Keep accelerated production within one pending caption for alignment.
                // Unthrottled sinks and stalled providers are exercised separately in Faults.
                else clip.pace=()=>{
                    var state=live.Snapshot();
                    if(state.Stopped || watch.Elapsed.TotalSeconds>850)throw new Exception("ASR "+state.Notice);
                    return state.Pending<=1;
                };
                await ClassroomAudio.Pump(vault,clip,0,(t,p)=>{
                    Need(t>=head,"clock regression");head=t;
                    if(calls && round<edges.Length && t>=edges[round]){
                        if(input==null)input=new MemoryStream();
                        if(input.Length==0 && t<edges[round]+90) {
                            Need(tap.Begin((buf,pos,n)=>input.Write(buf,pos,n)),"tap readiness");
                            edges[round]=t-90;
                        } else if(t>=edges[round]+5000){
                            tap.Release();
                            Need(input.Length>120000 && input.Length<170000,"command size");
                            if(round!=1)replies.Add(commands.Recognize(input.ToArray(),CancellationToken.None));
                            Console.WriteLine("PTT round="+round+" at="+t+" bytes="+input.Length+" canceled="+(round==1));
                            input.Dispose();input=null;round++;
                        }
                    }
                    int interval=60000;
                    if(t/interval>progress){
                        progress=t/interval;
                        var snap=live.Snapshot();
                        using(var proc=Process.GetCurrentProcess())
                            Console.WriteLine("minute="+(t/60000)+" ready="+snap.Recognized+
                                " wall="+watch.ElapsedMilliseconds+" memory="+proc.WorkingSet64+
                                " cpu_ms="+(long)proc.TotalProcessorTime.TotalMilliseconds+
                                " pending="+snap.Pending+" lag_ms="+Math.Max(0,t-snap.Through)+
                                " lost="+snap.Failed+" free="+vault.Free+
                                " dropped="+snap.Dropped+" refused="+snap.Refused+" peak="+snap.FeedPeak);
                        Console.Out.Flush();
                    }
                },live,tap);
                await live.Finish(6500);
                var s=live.Snapshot();
                if(model!=null){
                    for(int k=0;k<100 && captions<s.Recognized;k++)await Task.Delay(10);
                    Console.WriteLine("R1 tap captions="+captions+" recognized="+s.Recognized+" dropped="+s.Dropped+" refused="+s.Refused+" peak="+s.FeedPeak);
                    Need(captions==s.Recognized,"tap missing");
                }
                if(calls){
                    Need(round==3 && s.Protected>=3 && replies.Count==2,"missing interaction");
                    foreach(var reply in replies)Need(!String.IsNullOrWhiteSpace(await reply),"command decode");
                    Console.WriteLine("PTT nonempty=2 canceled=1 protected="+s.Protected);
                }
                if(input!=null)input.Dispose();
                tap.Close();
                Need(head==target && s.Pending==0 && s.Failed==0 && s.Recognized+s.Protected==vault.Data.Parts.Count,"lost caption");
                Need(s.Lines.Split('\n').Length<=3 && s.Through==target,"caption view");
            }
            vault.Data.Running=false;vault.Data.Finished=true;vault.Save();
        }
        using(var clip=new Lesson(target))
        using(var check=ClassroomVault.Open(dir,pass,"qa",false)){
            int at=0,index=0,voiced=0;
            foreach(var part in check.Data.Parts){
                Need(part.Start==at && part.End>part.Start && part.End-at<=8000,"broken timeline");
                byte[] pcm=check.Audio(index++);
                Need(pcm.Length==32*(part.End-at),"pcm length");
                for(int j=0;j<pcm.Length;j++){
                    if(pcm[j]!=clip.speech[expected])throw new Exception("PCM mismatch");
                    expected++;if(expected==clip.speech.Length)expected=0;
                }
                at=part.End;
                if(part.Command){
                    Need(calls && part.Excluded && !part.Reviewed && part.Text==null,"unprotected PTT");
                    continue;
                }
                Need(!part.Reviewed && part.Text!=null,"unexpected auto review");
                if(port>0)using(var sha=SHA256.Create()){
                    var digest=BitConverter.ToString(sha.ComputeHash(pcm)).Replace("-","").ToLowerInvariant();
                    Need(part.Text==digest,"mock ASR chunk misalignment");
                }
                if(!String.IsNullOrWhiteSpace(part.Text))voiced++;
            }
            Need(at==target && voiced>index*0.95,"length/voice");
            Console.WriteLine("PASS continuous_ms="+at+" chunks="+index+" words_present="+voiced+" bytes="+at*32L+" wall_ms="+watch.ElapsedMilliseconds);
        }
    }
    sealed class SlowSink : IClassroomLiveSink {
        internal readonly ManualResetEventSlim release=new ManualResetEventSlim(false);
        internal readonly ManualResetEventSlim retired=new ManualResetEventSlim(false);
        internal int calls;
        public bool TryOffer(ClassroomLiveEvent e){
            Interlocked.Increment(ref calls);
            release.Wait(10000);retired.Set();throw new IOException();
        }
    }
    sealed class OrderedSink : IClassroomLiveSink {
        internal readonly ManualResetEventSlim entered=new ManualResetEventSlim();
        internal readonly ManualResetEventSlim release=new ManualResetEventSlim();
        internal readonly List<ClassroomLiveEvent> seen=new List<ClassroomLiveEvent>();
        public bool TryOffer(ClassroomLiveEvent e){
            seen.Add(e);
            if(e.Seq==1){entered.Set();release.Wait(4000);}
            return e.Seq!=23;
        }
    }
    static async Task OrderedDelivery(){
        var target=new OrderedSink();
        var stream=new ClassroomFeed(target);
        var draft=new LessonDraft();
        Action<int> add=seq=>stream.Publish(new ClassroomLiveEvent(draft,seq-1,new LessonPart(),"transcript","small"));
        try{
            add(1);
            Need(target.entered.Wait(1000),"caption reader not ready");
            for(int seq=2;seq<=22;seq++)add(seq);
            Need(stream.Dropped==5 && stream.Peak==16,"incorrect drop accounting");
            target.release.Set();await stream.Flush();
            add(23);add(24);add(25);await stream.Flush();
            Need(target.seen.Count==20 && target.seen.Take(17).All(x=>x.DroppedBefore==0) &&
                 target.seen[17].DroppedBefore==5 && target.seen[18].DroppedBefore==6 &&
                 target.seen[19].DroppedBefore==0 && stream.Refused==1,"gap moved before earlier captions");
        }finally{
            target.release.Set();stream.Close();
        }
        Console.WriteLine("PASS bounded queue, ordered gap, rejected subscriber, recovery");
    }
    static async Task Faults(){
        await OrderedDelivery();
        using(var v=New()){
            int paid=0,offline=0;
            var sink=new SlowSink();
            using(var live=new ClassroomLive(v,"ali",(b,t)=>{paid++;throw new IOException();},
                   (b,t)=>{offline++;return Task.FromResult("本地");},sink)){
                await ClassroomAudio.Pump(v,new Lesson(240123),0,(t,p)=>{},live);
                await live.Finish(2000);
                var s=live.Snapshot();
                Need(s.Mode=="本地" && paid==1 && offline==v.Data.Parts.Count && s.Pending==0,"failover replay");
                Need(sink.calls==1 && !sink.retired.IsSet,"blocked on sink");
            }
            sink.release.Set();Need(sink.retired.Wait(500),"blocked worker release");
            Need(v.Data.Parts.All(p=>p.Text=="本地"),"unhandled gap");
        }
        using(var v=New()){
            int calls=0;
            using(var live=new ClassroomLive(v,"ali",async (b,t)=>{
                Interlocked.Increment(ref calls);await Task.Delay(15000,t);return "stale";
            })){
                await ClassroomAudio.Pump(v,new Lesson(210123),0,(t,p)=>{},live);
                await live.Finish(120);
                Need(calls==1 && v.Data.LastMs==210123 && live.Snapshot().Stopped,"bounded cancellation");
            }
            v.Data.Running=false;v.Data.Finished=true;v.Save();
            var d=v.Data;
            Need(d.Parts.All(p=>p.Text==null),"late write");
            d.Parts[0].Text="edited";d.Parts[1].Excluded=true;d.Parts[2].Reviewed=true;
            int billed=0;
            await ClassroomAudio.Complete(v,(b,t)=>{billed++;return Task.FromResult("repaired");},i=>{},CancellationToken.None);
            Need(billed==d.Parts.Count-3 && d.Parts[0].Text=="edited" && d.Parts[1].Text==null && d.Parts[2].Text==null,"repair contract");
            d.Pending=ClassroomVault.Key();
            try{
                await ClassroomAudio.Complete(v,(b,t)=>Task.FromResult("forbidden"),i=>{},CancellationToken.None);
                throw new Exception("pending changed");
            } catch(InvalidOperationException){}
        }
        string path;
        using(var v=New()){
            path=v.Folder;
            var block=new byte[32000];
            for(int i=0;i<7;i++){
                if(i==1)v.Mark(1300);
                v.Commit(block,block.Length,i*1000);v.Checkpoint();
            }
        }
        using(var recovered=ClassroomVault.Open(path,pass,"qa",false)){
            Need(!recovered.Data.Running && recovered.Data.LastMs==7000 &&
                recovered.Data.Notes.Any(n=>n.kind=="mark" && n.start_ms==1300),"recover multiple audio blocks and mark");
            recovered.Verify();
        }
        using(var v=New()){
            path=v.Folder;
            for(int i=0;i<4;i++)v.Commit(new byte[32000],32000,i*1000);
        }
        File.Move(Path.Combine(path,"00001.ce"),Path.Combine(path,"isolated.bak"));
        var index=File.ReadAllBytes(Path.Combine(path,"index.ce"));
        try {using(var broken=ClassroomVault.Open(path,pass,"qa",false)){throw new Exception("missing middle accepted");}}
        catch(InvalidDataException){}
        Need(index.SequenceEqual(File.ReadAllBytes(Path.Combine(path,"index.ce"))),"changed broken checkpoint");
        using(var v=New()){
            try{
                await ClassroomAudio.Pump(v,new Lesson(10000),ClassroomVault.MaxMs-127,(t,p)=>{});
                throw new Exception("limit");
            }catch(IOException){}
            Need(v.Data.LastMs==ClassroomVault.MaxMs,"trim final at hard cap");
        }
        Console.WriteLine("PASS fallback/cancel, slow sink, safe repair, marks, multi-orphan, missing middle, duration cap");
    }
    static async Task Run(string[] args){
        await Faults();
        await Long(args.Contains("model"),Int32.Parse(args[0]),args.Contains("loopback")?UInt16.Parse(args[2]):0,args.Contains("calls"));
    }
    public static int Main(string[] args){
        try {Run(args).GetAwaiter().GetResult();return 0;}
        catch(Exception e){Console.Error.WriteLine(e);return 1;}
    }
}
}
