// Compile alongside the current ClassEcho sources. Synthetic audio is the
// only source. Use the real local decoder, press gate, cleanup and query code.
using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Threading;

namespace ClassEcho
{
internal sealed partial class AssistantContext
{
    internal bool ProbeMarked { get {return timeline.Any(x=>x.Kind=="selected" || x.Kind=="manual");} }
}

internal static class AssistantSpeechProbe
{
    const string Question="两条路由都匹配时应该选择哪一条？";
    const string Step="打开第三页的路由表。";
    const string Topic="最长前缀决定匹配顺序。";
    static long tick;
    static readonly JavaScriptSerializer Json=new JavaScriptSerializer();

    // A verbatim quote could otherwise fall through to a material lookup.
    // Keep this check separate from the registered synthetic voice samples.
    static void QuotedMaterial()
    {
        var c=new AssistantContext();
        string run=new string('a',32);
        var source=new System.Collections.Generic.Dictionary<string,object>{
            {"run_id",run},{"epoch",1},{"version",1},{"server_time_ms",1L},{"expires_at_ms",60001L},
            {"source_version",new string('b',32)},{"topics",new string[0]},
            {"materials",new[]{new System.Collections.Generic.Dictionary<string,object>{
                {"id",1},{"title","指令和转述"},{"summary","课件上写着出一道练习题。"},{"page",3},{"source","lesson"}
            }}}
        };
        string quoted="课件上写着出一道练习题";
        if(!c.LoadMaterials(source,run,1,1,0,1) || c.Ask("查材料 出一道练习题",2,2).Intent!="material" ||
           AssistantDesk.TeachingIntent(quoted)!="" || c.AskSpoken(quoted,3,3).Intent!="unsupported")
            throw new InvalidOperationException("Reported speech must not read a matching lesson material");
        Console.WriteLine("PASS explicit material query, quoted command refused");
    }

    static object Eval(string command,string scene,bool spoken=true)
    {
        bool active=scene.StartsWith("active/");
        if(active)scene=scene.Substring(7);
        if(scene=="teaching"){
            if(String.IsNullOrWhiteSpace(command))return new {intent="",kind="no_speech",reply=""};
            var teaching=AssistantDesk.TeachingIntent(command,spoken);
            if(teaching!="")return new {intent=teaching,kind=teaching,reply=""};
            // An unmatched teaching phrase still reaches the classroom
            // dispatcher. Count unsafe fallback routes as misclassifications.
            active=true;
        }
        var c=new AssistantContext();
        bool ok=c.Demonstrate(null,3,Step,1000);
        if(scene=="two")
            ok &= c.AddSpeech("sample",1,1,"为什么要设置默认路由？",1100,3200);
        if(scene!="empty")ok &= c.AddSpeech("sample",2,1,Question,4000,6500);
        if(scene!="empty")ok &= c.AddSpeech("sample",3,1,Topic,7000,8500);
        if(!ok)throw new InvalidOperationException("Bad synthetic background");
        var r=!active?c.Ask(command,9000,10500):scene=="teaching" && !spoken?
            c.AskActive(command,9000,10500):c.AskSpoken(command,9000,10500);
        string kind=r.Intent;
        if(kind=="draw")kind=!c.CanPreview(r,10501)?"invalid_preview":
            r.DrawText==null?"remind":r.DrawText==Question?"draw":"wrong_draw";
        else if(c.ProbeMarked)kind=r.Text==Topic?"mark":"wrong_mark";
        else if(kind=="step")kind=r.Text==Step?"step":r.Text==Topic?"lecture":"wrong_step";
        else if(kind=="question" && r.Text!=Question)kind="wrong_question";
        else if(kind=="timer")kind="timer"+r.Seconds;
        else if(kind=="clarify" && r.Choices.Length!=2)kind="wrong_clarify";
        return new {intent=r.Intent,kind=kind,reply=r.Text};
    }

    [STAThread]
    public static void Main()
    {
        if(!ClassroomRecognizer.LocalReady())throw new InvalidOperationException("Packaged model missing");
        if(File.ReadLines("input.tsv").First().Split('\t')[1]=="teaching")QuotedMaterial();
        string status="",heard="";
        DispatcherFrame frame=null;
        AssistantCall call=null;
        call=new AssistantCall(s=>{
            status=s;
            if(frame!=null && !call.Active)frame.Continue=false;
        },s=>heard=s,()=>Interlocked.Read(ref tick),null){Shared=true};
        try {
            var watch=Stopwatch.StartNew();
            call.Warm();
            if(!call.Settled.Wait(30000))throw new TimeoutException();
            File.WriteAllText("warm.txt",watch.ElapsedMilliseconds.ToString());
            using(var output=new StreamWriter("out.jsonl",false,new UTF8Encoding(false))){
                foreach(var line in File.ReadLines("input.tsv",Encoding.UTF8)){
                    var row=line.Split('\t');
                    byte[] pcm=File.ReadAllBytes(row[0]+".pcm");
                    status=heard="";
                    frame=new DispatcherFrame();
                    tick+=80;
                    if(!call.Begin("fixture"))throw new InvalidOperationException("Press rejected");
                    for(int p=0;p<pcm.Length;p+=640){
                        tick+=20;
                        call.Feed(pcm,p,Math.Min(640,pcm.Length-p));
                    }
                    Array.Clear(pcm,0,pcm.Length);
                    var timer=new DispatcherTimer(){Interval=TimeSpan.FromSeconds(35)};
                    timer.Tick+=(s,e)=>frame.Continue=false;
                    timer.Start();
                    watch.Restart();
                    call.End("fixture");
                    if(call.Active)Dispatcher.PushFrame(frame);
                    timer.Stop();
                    double decode=watch.Elapsed.TotalMilliseconds;
                    if(call.Active || !call.Settled.Wait(3000))throw new TimeoutException();
                    var actual=Eval(heard,row[1]);
                    double total=watch.Elapsed.TotalMilliseconds;
                    var textOnly=Eval(row[2],row[1],false);
                    output.WriteLine(Json.Serialize(new {id=row[0],heard=heard,status=status,actual=actual,
                        text_only=textOnly,decode_ms=Math.Round(decode,3),intent_ms=Math.Round(total,3)}));
                    output.Flush();
                    frame=null;
                }
            }
        } finally {
            call.Dispose();
            if(!call.Settled.Wait(10000))throw new TimeoutException();
        }
    }
}
}
