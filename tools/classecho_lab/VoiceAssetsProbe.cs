using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Threading;
using System.Threading.Tasks;

namespace ClassEcho {
internal static class VoiceAssetsProbe {
    static void Check(bool ok,string why){if(!ok)throw new InvalidOperationException(why);}
    static void Local(){
        string tokens=Path.Combine("voice","kokoro-int8-multi-lang-v1_0","tokens.txt");
        var original=File.ReadAllBytes(tokens);
        try{
            File.WriteAllBytes(tokens,new byte[2]);
            bool rejected=false;
            try{NeuralVoice.ModelRoot();}catch(InvalidDataException){rejected=true;}
            Check(rejected,"bad model accepted");
        }finally{File.WriteAllBytes(tokens,original);}
        Check(Path.IsPathRooted(NeuralVoice.ModelRoot()),"model");
        Check(!NeuralVoice.Available("../jade") && !NeuralVoice.Available("cloud") &&
              !NeuralVoice.Available("river"),"unknown or preinstalled voice");
        Check(!NeuralVoice.DownloadAsync("../cloud",CancellationToken.None).Result,"unknown ID");
        Check(!NeuralVoice.DownloadAsync("cloud",new CancellationToken(true)).Result,"pre-cancel");
        var watch=Stopwatch.StartNew();
        var attempts=Enumerable.Range(0,8).Select(i=>NeuralVoice.DownloadAsync(i%2==0?"cloud":"river",CancellationToken.None)).ToArray();
        Check(Task.WhenAll(attempts).Result.All(v=>v),"concurrent offline installs");
        Console.WriteLine("PASS concurrent local cache installs ms="+watch.ElapsedMilliseconds);
        var digests=new HashSet<string>();
        var times=new List<double>();
        string[] phrases={"Preview","Wait","Repeat","Confirm","ChooseQuestion","Ready","Marked","Timer","TimeUp","Delivered"};
        using(var sha=SHA256.Create()){
            foreach(string voice in new[]{"jade","pine","cloud","river"}){
                Check(NeuralVoice.Available(voice),"unavailable "+voice);
                foreach(string lang in new[]{"zh","en"})foreach(string phrase in phrases){
                    watch.Restart();
                    var bytes=NeuralVoice.Render(voice,lang,phrase);
                    times.Add(watch.Elapsed.TotalMilliseconds);
                    Check(bytes.Length>6400 && bytes.Length<=160000 && (bytes.Length&1)==0 && bytes.Any(x=>x!=0),"PCM");
                    Check(digests.Add(BitConverter.ToString(sha.ComputeHash(bytes)))==(phrase!="Preview" || lang!="en"),"reused audio");
                    Array.Clear(bytes,0,bytes.Length);
                    Check(NeuralVoice.Render(voice,lang,phrase).Any(x=>x!=0),"mutable cached voice");
                }
            }
        }
        bool blocked=false;
        try{NeuralVoice.Render("jade","zh","free text");}catch(InvalidOperationException){blocked=true;}
        Check(blocked,"unexpected non-prompt");
        bool cancelled=false;
        try{NeuralVoice.Render("jade","zh","Timer",new CancellationToken(true));}
        catch(OperationCanceledException){cancelled=true;}
        Check(cancelled,"stopped render");
        times.Sort();
        Console.WriteLine("PASS 4 voices x 2 languages x 10 prompts, distinct="+digests.Count+
            " read_p95_ms="+times[75].ToString("F3")+" max_ms="+times.Last().ToString("F3"));
        var target=NeuralVoice.VoicesPath("cloud");
        File.WriteAllBytes(target,new byte[4]);
        Check(!NeuralVoice.Available("cloud") && NeuralVoice.DownloadAsync("cloud",CancellationToken.None).Result,"repair");
    }
    static int Main(string[] args){
        try{
            if(args[0]=="local"){Local();return 0;}
            using(var stop=new CancellationTokenSource()){
                if(args[0]=="cancel")stop.CancelAfter(350);
                bool expected=args[0]=="valid";
                Check(NeuralVoice.DownloadAsync("cloud",stop.Token).Result==expected &&
                      NeuralVoice.Available("cloud")==expected,"download validation: "+args[0]);
            }
            Console.WriteLine("PASS loopback "+args[0]);
            return 0;
        }catch(Exception e){Console.Error.WriteLine(e);return 1;}
    }
}
}
