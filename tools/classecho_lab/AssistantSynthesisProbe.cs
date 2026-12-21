using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;

namespace ClassEcho {
// In-memory synthesis only. Nothing below constructs a playback device.
internal static class AssistantSynthesisProbe {
    static readonly string root=AppDomain.CurrentDomain.BaseDirectory;
    static readonly string trace=Path.Combine(root,"probe.txt");
    static void Log(string line){File.AppendAllText(trace,line+Environment.NewLine);}
    static void Check(bool ok,string what){if(!ok)throw new Exception(what);}
    static void Reject(Action action){
        try{action();}catch(ArgumentException){return;}
        catch(InvalidOperationException){return;}
        throw new Exception("Unexpected access to synthesis");
    }
    static void Rate(){
        var signal=new byte[32000];
        for(int i=0;i<16000;i++){
            short value=(short)(14500*Math.Sin(2*Math.PI*220*i/16000));
            signal[i*2]=(byte)value;signal[i*2+1]=(byte)(value>>8);
        }
        foreach(int speed in new[]{75,80,95,100,105,120,135,150}){
            var output=AssistantSynthesis.Tempo(signal,speed);
            Check(Math.Abs(output.Length/2-1600000.0/speed)<1,"rate mismatch");
            int count=0;
            for(int p=2;p<output.Length;p+=2)
                if(BitConverter.ToInt16(output,p-2)<0 && BitConverter.ToInt16(output,p)>=0)count++;
            double hz=count*32000.0/output.Length;
            Check(Math.Abs(hz-220)<3,"pitch shifted "+hz);
        }
        Log("WSOLA 75..150% 220Hz: pitch within 3Hz, duration within one sample");
    }
    static void Constraints(){
        foreach(bool en in new[]{false,true}){
            var words=Enumerable.Range(1,600).Select(x=>AssistantSynthesis.TimerText(x,en)).ToArray();
            Check(words.Distinct().Count()==600,"number collision");
            Check(words[0].StartsWith(en?"one second.":"计时一秒"),"one");
            Check(words[100].StartsWith(en?"one hundred one seconds":"计时一百零一秒"),"101");
            Check(words[109].StartsWith(en?"one hundred ten seconds":"计时一百一十秒"),"110");
            Check(words[599].StartsWith(en?"six hundred seconds":"计时六百秒"),"600");
        }
        foreach(string text in new[]{"课堂私密信息","计时 0 秒。","计时 601 秒。","计时 01 秒。","计时 10 秒。\n"})
            Reject(()=>AssistantSynthesis.Render("jade","zh","Timer",text,100));
        Reject(()=>AssistantSynthesis.Render("jade","zh","Preview","计时 10 秒。",100));
        Reject(()=>AssistantSynthesis.Render("jade","en","Timer","计时 10 秒。",100));
        Reject(()=>AssistantSynthesis.Render("jade","zh","Timer","计时 10 秒。",151));
        Reject(()=>AssistantSynthesis.Render("../","zh","Timer",null,100));
        Reject(()=>AssistantSynthesis.Render("jade","zh","Timer","计时 10 秒。",100));
        Check(!File.Exists("child.pid"),"worker started before explicit warm");
    }
    static Process Warm(string voice){
        var timer=Stopwatch.StartNew();
        AssistantSynthesis.Warm(voice);
        Check(SpinWait.SpinUntil(()=>AssistantSynthesis.Ready(voice),14000),"warm failed");
        Log("warm "+voice+" ms="+timer.ElapsedMilliseconds);
        return Process.GetProcessById(Int32.Parse(File.ReadAllText("child.pid")));
    }
    static void Stop(Process child){
        var timer=Stopwatch.StartNew();
        AssistantSynthesis.Stop();
        Check(!AssistantSynthesis.Ready("jade") && !AssistantSynthesis.Ready("pine"),"lingering permission");
        Check(child.WaitForExit(3000),"child remained after stop");
        Log("stopped ms="+timer.ElapsedMilliseconds);
    }
    static byte[] Fixed(string voice,string lang){
        byte[] original=AssistantSynthesis.Render(voice,lang,"Timer",null,100);
        Check(original.Length>5000,"fixed missing");
        foreach(int rate in new[]{75,150}){
            var output=AssistantSynthesis.Render(voice,lang,"Timer",null,rate);
            Check(Math.Abs(output.Length-original.Length*100.0/rate)<2,"fixed tempo");
        }
        return original;
    }
    static void Native(string voice,string lang){
        byte[] fixedPcm=Fixed(voice,lang);
        var timer=Stopwatch.StartNew();
        string literal=lang=="zh"?"计时 10 秒。":"10 seconds. Starting now.";
        byte[] pcm=AssistantSynthesis.Render(voice,lang,"Timer",literal,100);
        int peak=0;
        for(int i=0;i<pcm.Length;i+=2)peak=Math.Max(peak,Math.Abs((int)BitConverter.ToInt16(pcm,i)));
        Check(pcm.Length>12000 && pcm.Length<9*32000 && peak>800 && !pcm.SequenceEqual(fixedPcm),"dynamic PCM");
        Log("dynamic "+voice+" "+lang+" ms="+timer.ElapsedMilliseconds+" pcm_ms="+pcm.Length/32+" peak="+peak);
    }
    static void Cases(bool idle){
        Rate();Constraints();
        Fixed("jade","zh");Fixed("pine","en");
        Check(!File.Exists("child.pid"),"fixed path started engine");
        using(var child=Warm("jade")){
            Native("jade","zh");Native("jade","en");
            child.Refresh();
            Log("peak working set MiB="+child.PeakWorkingSet64/1048576);
            if(idle){
                Check(child.WaitForExit(65000),"idle expiry");
                Check(!AssistantSynthesis.Ready("jade"),"idle state");
                Log("idle expiry OK");
            }else Stop(child);
        }
        using(var child=Warm("pine")){
            Native("pine","zh");Native("pine","en");
            var inflight=Task.Run(delegate{
                try{AssistantSynthesis.Render("pine","en","Timer","599 seconds. Starting now.",100);}
                catch(Exception){return true;}
                return false;
            });
            Thread.Sleep(70);
            for(int i=0;i<20;i++)Reject(()=>AssistantSynthesis.Render("pine","zh","Timer","计时 10 秒。",100));
            Stop(child);
            Check(inflight.Wait(3000) && inflight.Result,"stale reply after stop");
            Fixed("pine","en");
        }
        // Delay the child in a scratch executable only. The host has to
        // recover with a pre-rendered timer before the two-second limit.
        Environment.SetEnvironmentVariable("CLASSECHO_TEST_STALL","1");
        using(var child=Warm("jade")){
            var watch=Stopwatch.StartNew();
            var response=AssistantVoices.Snapshot(new AssistantOptions(),10)(AssistantPhrase.Timer);
            long ms=watch.ElapsedMilliseconds;
            Check(ms<2000 && response.SequenceEqual(Fixed("jade","zh")),"fallback deadline or content "+ms);
            Check(child.WaitForExit(3000),"timed-out worker remained");
            Log("blocked worker fallback ms="+ms);
        }
        Environment.SetEnvironmentVariable("CLASSECHO_TEST_STALL",null);
        AssistantSynthesis.Stop();
        Log("PASS local timers; speed, privacy, two languages, two voice pairs, stop and fallback");
    }
    static int Worker(){
        File.WriteAllText(Path.Combine(root,"child.pid"),Process.GetCurrentProcess().Id.ToString());
        if(Environment.GetEnvironmentVariable("CLASSECHO_TEST_STALL")=="1"){
            using(var output=new BinaryWriter(Console.OpenStandardOutput())){
                output.Write(16000);output.Flush();Thread.Sleep(10000);
            }
            return 1;
        }
        return AssistantSynthesis.Worker();
    }
    [STAThread]
    static int Main(string[] args){
        if(AssistantSynthesis.WorkerRequest(args))return Worker();
        try{
            if(args.Contains("--limited")){
                using(var process=Process.GetCurrentProcess()){
                    long cpus=process.ProcessorAffinity.ToInt64();
                    process.ProcessorAffinity=new IntPtr(cpus & -cpus);
                }
                var watch=Stopwatch.StartNew();
                AssistantSynthesis.Warm("jade");
                var response=AssistantVoices.Snapshot(new AssistantOptions(),10)(AssistantPhrase.Timer);
                long ms=watch.ElapsedMilliseconds;
                Check(ms<2000 && response.SequenceEqual(Fixed("jade","zh")),"limited memory fallback");
                Thread.Sleep(400);
                Check(!File.Exists("child.pid"),"started native engine on low memory");
                Log("PASS one CPU, simulated 1535 MiB free, no worker, fixed response ms="+ms);
                return 0;
            }
            if(args.Contains("--exit-with-worker")){
                // Exercise kill-on-job-close without the normal Stop path.
                using(var child=Warm("jade"))return 0;
            }
            Cases(args.Contains("--idle"));
            return 0;
        }catch(Exception e){Log(e.ToString());AssistantSynthesis.Stop();Thread.Sleep(500);return 1;}
    }
}
}
