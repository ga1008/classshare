using System;
using System.Diagnostics;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Threading;
using ClassEcho;
using NAudio.Wave;

internal static class AssistantSpeakerProbe {
    static readonly Dispatcher ui=Dispatcher.CurrentDispatcher;
    static int starts,drained,failures;
    static volatile bool noExit;
    static string status;
    static bool permitted;
    static readonly Stopwatch clock=Stopwatch.StartNew();
    static long silenced;
    static void Require(bool valid,string message){if(!valid)throw new Exception(message);}
    sealed class Silent : AssistantSpeaker.IOutput {
        readonly IWaveProvider source;
        bool started;
        internal Silent(IWaveProvider source){this.source=source;}
        public void Start(){
            Require(!ui.CheckAccess(),"Blocking output on UI");
            Require(source.WaveFormat.SampleRate==16000 && source.WaveFormat.BitsPerSample==16 &&
                    source.WaveFormat.Channels==1,"PCM encoding");
            var data=new byte[200];
            Require(source.Read(data,0,data.Length)==data.Length,"Missing PCM");
            started=true;
            Interlocked.Increment(ref starts);
        }
        public bool Finished {get{return !noExit;}}
        public void Dispose(){
            if(!started)return;
            silenced=clock.ElapsedMilliseconds;
            Interlocked.Increment(ref drained);
        }
    }
    static void Status(string value){
        Require(ui.CheckAccess(),"Off-dispatcher notification");
        status=value;
        if(value.StartsWith("未播报"))failures++;
    }
    static bool Allowed(){
        Require(ui.CheckAccess(),"Off-dispatcher authorization");
        return permitted;
    }
    static async Task Until(Func<bool> check){
        long last=clock.ElapsedMilliseconds+4000;
        while(!check()){
            Require(clock.ElapsedMilliseconds<last,"Timed out: "+status);
            await Task.Delay(5);
        }
    }
    static async Task Test(){
        var phrases=Enum.GetValues(typeof(AssistantPhrase)).Cast<AssistantPhrase>().Skip(1).ToArray();
        int count=0,peak=0;
        foreach(var phrase in phrases){
            var pcm=await Task.Run(()=>AssistantSpeaker.Render(phrase));
            Require(pcm.Length>6400 && pcm.Length<=160000 && pcm.Length%2==0 && pcm.Any(v=>v!=0),"Invalid render");
            count++;peak=Math.Max(peak,pcm.Length);
        }
        Console.WriteLine("PASS SAPI memory synthesis phrases="+count+" maxPCMBytes="+peak);
        int renderCount=0;
        bool slow=false,broken=false;
        using(var blocked=new ManualResetEventSlim(false))
        using(var voice=new AssistantSpeaker(ui,Allowed,Status,k=>{
            Interlocked.Increment(ref renderCount);
            if(slow)blocked.Wait(5000);
            if(broken)throw new InvalidOperationException();
            return new byte[32000];
        },src=>new Silent(src))){
            Require(!voice.Say(AssistantPhrase.Ready) && !voice.CanReplay && !voice.Busy,"Default denial");
            permitted=true;
            Require(!voice.Say((AssistantPhrase)123) && !voice.Say(AssistantPhrase.None),"Invalid phrase");
            Require(voice.Say(AssistantPhrase.Preview) && voice.Busy,"Preview start");
            await Until(()=>!voice.Busy);
            Require(!voice.CanReplay && starts==1 && status=="","Preview replayed");
            slow=true;
            voice.Say(AssistantPhrase.Ready);
            await Until(()=>renderCount==2);
            permitted=false;slow=false;blocked.Set();
            await Until(()=>!voice.Busy);
            Require(!voice.CanReplay && starts==1,"Revoked before playback");
            permitted=true;slow=true;blocked.Reset();
            voice.Say(AssistantPhrase.Wait);
            await Until(()=>renderCount==3);
            voice.Stop(true);
            slow=false;blocked.Set();
            voice.Say(AssistantPhrase.Confirm);
            await Until(()=>!voice.Busy);
            Require(starts==2 && voice.CanReplay,"Cancelled speech leaked");
            Require(voice.Replay(),"Replay refused");
            await Until(()=>!voice.Busy);
            Require(starts==3 && failures==0,"Replay not unique");
            broken=true;
            voice.Say(AssistantPhrase.Timer);
            await Until(()=>!voice.Busy);
            Require(starts==3 && failures==1,"Failure not reported");
            broken=false;slow=true;blocked.Reset();
            voice.Say(AssistantPhrase.Timer);
            await Until(()=>!voice.Busy);
            Require(failures==2 && status.Contains("超时"),"Missing timeout");
            slow=false;blocked.Set();
            noExit=true;
            long[] delays=new long[100];
            for(int i=0;i<delays.Length;i++){
                int previous=starts;
                Require(voice.Say(AssistantPhrase.Wait),"Missing cancel sample");
                await Until(()=>starts>previous && status=="播报中");
                long at=clock.ElapsedMilliseconds;
                voice.Stop();
                Require(status=="" && !voice.Busy && !voice.CanReplay,"Stop state");
                await Until(()=>drained==starts);
                delays[i]=silenced-at;
            }
            Array.Sort(delays);
            Require(delays[0]>=0 && delays[94]<=200,"P95 missed");
            Console.WriteLine("PASS 100 mock interruptions p95_ms="+delays[94]+" max_ms="+delays.Last());
            Require(voice.Say(AssistantPhrase.TimeUp),"Final sample");
            await Until(()=>status=="播报中");
            voice.Dispose();
            await Until(()=>drained==starts);
            Require(!voice.Say(AssistantPhrase.Delivered) && !voice.CanReplay && !voice.Busy,"Retired output");
            Console.WriteLine("PASS permission, revocation, replay, cancellation, timeout, failure, disposal. No speaker opened.");
        }
    }
    [STAThread] static int Main(){
        int code=1;
        ui.BeginInvoke(new Action(async ()=>{
            try{await Test();code=0;}catch(Exception ex){Console.Error.WriteLine(ex);}
            ui.InvokeShutdown();
        }));
        Dispatcher.Run();
        return code;
    }
}
