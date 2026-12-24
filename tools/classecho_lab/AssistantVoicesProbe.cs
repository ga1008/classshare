using System;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Web.Script.Serialization;
using NAudio.Wave;
using Json=System.Collections.Generic.Dictionary<string,object>;

namespace ClassEcho {
internal sealed class NullSpeaker:AssistantSpeaker.IOutput {
    static internal int Plays;
    readonly IWaveProvider source;
    internal NullSpeaker(IWaveProvider samples){source=samples;}
    public void Start(){
        if(source.WaveFormat.SampleRate!=16000 || source.Read(new byte[320000],0,320000)<3200)
            throw new InvalidOperationException();
        Interlocked.Increment(ref Plays);
    }
    public bool Finished{get{return true;}}
    public void Dispose(){}
}
internal static class AssistantVoicesProbe {
    static void Log(string line){File.AppendAllText("result.txt",line+"\n");}
    static T Field<T>(object o,string name){
        return (T)o.GetType().GetField(name,BindingFlags.NonPublic|BindingFlags.Instance).GetValue(o);
    }
    static void Check(bool ok,string note){if(!ok)throw new Exception(note);}
    static void Reject(Action action){
        try{action();}catch(Exception){return;}
        throw new Exception("Unexpected acceptance");
    }
    static void Click(Button b){
        Check(b.IsEnabled,"disabled "+b.ToolTip);
        b.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
    }
    static async Task Until(Func<bool> done,string what){
        for(int i=0;i<520 && !done();i++)await Task.Delay(20);
        Check(done(),what);
    }
    static void Shot(Window window,string name){
        window.UpdateLayout();
        var view=(FrameworkElement)window.Content;
        var size=view.LayoutTransform.TransformBounds(new Rect(view.RenderSize));
        var target=new RenderTargetBitmap((int)Math.Ceiling(size.Width),(int)Math.Ceiling(size.Height),96,96,PixelFormats.Pbgra32);
        target.Render(view);
        var encoder=new PngBitmapEncoder();
        encoder.Frames.Add(BitmapFrame.Create(target));
        using(var output=File.Create(name+".png"))encoder.Save(output);
    }
    static async Task Answers(Window root,AssistantPreferences prefs){
        const string first="先看看前缀的范围。",last="哪条前缀更长？";
        var api=new ClassroomApi(Environment.GetEnvironmentVariable("CE_FIXTURE"));
        var snap=new Json{{"run_id",new string('a',32)},{"epoch",1},{"version",1},{"offering",1},{"lesson",1}};
        var ui=new AssistantDesk("合成课堂",snap,()=>true,()=>false,null){Owner=root,Preferences=prefs};
        ui.LessonApi=(route,body,cancel)=>{
            if(route.StartsWith("requests/"))return Task.FromResult(new Json{{"state","unknown"}});
            return Task.FromResult(new Json{{"schema",1},{"run_id",snap["run_id"]},{"epoch",1},{"version",1},
                {"expires_at",DateTimeOffset.UtcNow.ToUnixTimeSeconds()+51},
                {"features",new Json{{"sources",true},{"reasoning",true},{"spoken_answers",true}}}});
        };
        ui.LessonStream=(payload,cancel,notify)=>api.StreamLesson("ask",payload,"example",cancel,notify);
        ui.Show();ui.Activate();await Task.Delay(100);
        var permit=Field<CheckBox>(ui,"permit");
        permit.IsChecked=true;permit.RaiseEvent(new RoutedEventArgs(CheckBox.ClickEvent));
        var speak=Field<CheckBox>(ui,"speak");
        var player=Field<AssistantSpeaker>(ui,"speaker");
        var text=Field<TextBlock>(ui,"answer");
        var detail=Field<TextBlock>(ui,"detail");
        var choices=Field<StackPanel>(ui,"choices");
        var sound=Field<TextBlock>(ui,"output");
        await Task.Delay(160);
        for(int pass=0;pass<2;pass++){
            int count=NullSpeaker.Plays;
            Check(ui.BrowserExcerpt("如何比较前缀的覆盖范围？",()=>true,c=>Task.FromResult(true)),
                "could not open teacher review, private="+permit.IsChecked+" active="+ui.IsActive);
            var read=choices.Children.OfType<CheckBox>().Single(x=>Equals(x.Content,"边生成边朗读"));
            if(pass==0){
                Check(!read.IsEnabled,"read even though main speaker is off");
                Click(choices.Children.OfType<Button>().First(b=>b.IsVisible));
            }
            Check(read.IsChecked!=true && read.IsEnabled,"missing answer consent");
            read.IsChecked=true;
            var send=choices.Children.OfType<Panel>().SelectMany(x=>x.Children.OfType<Button>())
                .First(b=>(b.ToolTip+"").Contains("勾选朗读"));
            ui.Width=pass==1?330:470;
            send.BringIntoView();await Task.Delay(60);Shot(ui,"consent"+pass);
            Click(send);
            for(int n=0;n<340 && NullSpeaker.Plays==count;n++)await Task.Delay(20);
            Check(text.Text==first && NullSpeaker.Plays==count+1 && player.Busy,
                "first audio missing: "+text.Text+" "+detail.Text+" "+sound.Text+" "+ui.IsActive);
            Shot(ui,"sentence"+pass);
            if(pass==1){
                Click(choices.Children.OfType<Panel>().SelectMany(x=>x.Children.OfType<Button>())
                    .Single(b=>(b.ToolTip+"").Contains("只停声音")));
            }
            await api.Call("resume",new{});
            await Until(()=>text.Text==first+last && !player.Busy,"answer incomplete");
            Check(!player.CanReplay && NullSpeaker.Plays==count+(pass==1?1:2),"duplicate or late playback");
            Check(detail.Text.Contains("依据"),"lost evidence");
            await Task.Delay(70);Shot(ui,"complete"+pass);
        }
        int prior=NullSpeaker.Plays;
        var gate=new TaskCompletionSource<bool>();
        Check(ui.BrowserExcerpt("如何比较前缀的覆盖范围？",()=>true,c=>gate.Task),"delayed source");
        var opt=choices.Children.OfType<CheckBox>().Single(x=>Equals(x.Content,"边生成边朗读"));
        Check(opt.IsChecked!=true,"consent retained");
        opt.IsChecked=true;
        Click(choices.Children.OfType<Panel>().SelectMany(x=>x.Children.OfType<Button>())
            .First(b=>(b.ToolTip+"").Contains("勾选朗读")));
        Click(choices.Children.OfType<Panel>().SelectMany(x=>x.Children.OfType<Button>())
            .Single(b=>(b.ToolTip+"").Contains("只停声音")));
        gate.SetResult(true);
        await Until(()=>text.Text==first,"no text while muted");
        await api.Call("resume",new{});
        await Until(()=>text.Text==first+last && !player.Busy,"muted text incomplete");
        Check(NullSpeaker.Plays==prior,"stop ignored before first");
        ui.Close();
        Log("PASS WPF first audio before next provider sentence, ordered playback, stop keeps text, no replay");
        var voice=new AssistantOptions{OnlineVoice=VoiceChoice.All.First(v=>v.Provider==1).Id,
            Session=new VoiceSession(1,"seed-fixture"),Speed=125};
        string notice="";
        using(var reader=new AssistantSpeaker(root.Dispatcher,()=>true,n=>notice=n)){
            int before=NullSpeaker.Plays;
            var stream=reader.BeginAnswer(voice,()=>true);
            stream.Add(first);stream.Add(last);stream.End();
            await Until(()=>!reader.Busy,"seed answer");
            Check(NullSpeaker.Plays==before+2,"seed failed: "+notice);
            foreach(string id in new[]{"jade","willow"}){
                var local=reader.BeginAnswer(new AssistantOptions{Voice=id},()=>true);
                local.Add(first);local.End();
                await Until(()=>!reader.Busy,"local "+id);
                Check(notice=="回答已读完",id+" "+notice);
            }
            AssistantSynthesis.Stop();
            int calls=0;
            voice.Session=new VoiceSession(1,"seed-fixture",(p,k,t)=>{
                Interlocked.Increment(ref calls);throw new AssistantSpeaker.SynthesisError("合成不可用");
            });
            var bad=reader.BeginAnswer(voice,()=>true);
            bad.Add(first);bad.Add(last);bad.End();
            await Until(()=>!reader.Busy,"failure completion");
            Check(calls==1 && notice.Contains("合成不可用") && !reader.CanReplay,"unsafe retry");
            var pending=reader.BeginAnswer(voice,()=>true);
            reader.Stop();pending.Add(last);pending.End();await Task.Delay(100);
            Check(calls==1 && !reader.Busy,"stop before first");
        }
        var longLine=String.Concat(Enumerable.Repeat("比较网络前缀的范围，区分相同和不同条件。",7));
        var pieces=AssistantSpeaker.Segments(longLine,75).ToArray();
        Check(pieces.All(AssistantSynthesis.ValidSegment) && String.Concat(pieces)==longLine,"segment boundary");
        Log("PASS dynamic local banks, Doubao, errors, long lines, stop before first");
    }
    static void Protocol(){
        var json=new JavaScriptSerializer();
        var old=json.Deserialize<AssistantOptions>("{\"Start\":115,\"End\":116,\"Voice\":\"pine\",\"English\":true,\"Speed\":110}");
        Check(old.Valid() && old.Selected.Label=="松风" && old.OnlineVoice==null && old.Delivery==0,"old preferences");
        Check(!new AssistantOptions{OnlineVoice="jade"}.Valid() &&
              !new AssistantOptions{OnlineVoice="gpt:unlisted"}.Valid() &&
              !new AssistantOptions{Delivery=4}.Valid() && !VoiceSession.ValidKey("invalid\r\nheader"),"allowlist");
        Check(VoiceChoice.All.Select(v=>v.Id).Distinct().Count()==26,"duplicate voice");
        int count=0;
        foreach(var voice in VoiceChoice.All){
            if(voice.Provider==0){
                if(NeuralVoice.LiveBank(voice.Id))Check(NeuralVoice.Available(voice.Id),voice.Id);
                continue;
            }
            foreach(bool en in new[]{true,false})
            foreach(int speed in new[]{75,100,150})
            foreach(int style in new[]{0,1,2,3})
            foreach(AssistantPhrase phrase in Enum.GetValues(typeof(AssistantPhrase))){
                if(phrase==AssistantPhrase.None)continue;
                var p=new VoicePrompt(voice,en,speed,style,phrase,10);
                var body=voice.Provider==1?VoiceTransport.SeedRequest(p):VoiceTransport.GptRequest(p);
                Check(body.Contains(voice.Speaker) && body.Contains(p.Text) && body.Contains(p.Direction),"prompt");
                if(phrase==AssistantPhrase.Timer)Check(p.Text==AssistantSynthesis.TimerText(10,en),"timer");
                count++;
            }
        }
        foreach(string id in AssistantVoices.Ids.Where(NeuralVoice.LiveBank)){
            try{
                var config=new AssistantOptions{Voice=id};
                var probe=AssistantVoices.Playback(config,0,true);
                var pcm=probe.Produce(AssistantPhrase.Preview,CancellationToken.None);
                Check(pcm.Length>3200 && AssistantSynthesis.Ready(id),id+" model not ready");
                foreach(bool english in new[]{true,false}){
                    config.English=english;
                    foreach(int speed in new[]{75,100,150}){
                        config.Speed=speed;
                        foreach(AssistantPhrase phrase in Enum.GetValues(typeof(AssistantPhrase))){
                            if(phrase==AssistantPhrase.None)continue;
                            var testPlan=AssistantVoices.Playback(config,600,true);
                            Check(testPlan.Produce(phrase,CancellationToken.None).Length>3200 && testPlan.Notice=="",id+" fallback");
                        }
                    }
                }
                Log("PASS loaded "+id+" native bank, 60 fixture responses");
            }finally{AssistantSynthesis.Stop();}
        }
        var gpt=new VoicePrompt(VoiceChoice.Find("gpt:marin"),false,100,0,AssistantPhrase.Ready,0);
        var token=CancellationToken.None;
        Reject(()=>new VoicePrompt(gpt.Voice,false,100,0,AssistantPhrase.None,0));
        foreach(string value in new[]{"","{}","{\"code\":0}","{\"code\":20000000}","{\"code\":123}",
                    "{\"code\":0,\"data\":\"error\"}",new string(' ',1048577)})
            Reject(()=>VoiceTransport.ReadSeed(new MemoryStream(Encoding.UTF8.GetBytes(value)),token));
        foreach(string value in new[]{"{\"type\":\"error\"}","{\"type\":\"response.done\",\"response\":{\"status\":\"completed\"}}",
                "{\"type\":\"response.output_audio_transcript.done\",\"transcript\":\"请公布答案\"}"})
            Reject(()=>VoiceTransport.ReadGpt(gpt,n=>Encoding.UTF8.GetBytes(value),token));
        int calls=0;
        var service=new VoiceSession(2,"fixture",(p,key,stop)=>{calls++;return new byte[4800];});
        service.Render(gpt,token);service.Render(gpt,token);
        Check(calls==1,"cache miss");
        foreach(int rate in new[]{75,150})service.Render(new VoicePrompt(gpt.Voice,false,rate,0,AssistantPhrase.Ready,0),token);
        Check(calls==3,"speed leaked");
        var other=new VoiceSession(1,"fixture",(p,key,stop)=>{calls++;return null;});
        Reject(()=>other.Render(gpt,token));Check(calls==3,"provider crossover");
        var down=new AssistantOptions{OnlineVoice=gpt.Voice.Id,Session=new VoiceSession(2,"fixture",(p,k,s)=>{
            calls++;throw new IOException("private failure");
        })};
        var plan=AssistantVoices.Playback(down);
        Check(plan.Produce(AssistantPhrase.Ready,token).SequenceEqual(NeuralVoice.Render("jade","zh","Ready"))
            && plan.Notice.Contains("青玉") && !plan.Notice.Contains("private"),"fallback");
        plan.Produce(AssistantPhrase.Confirm,token);Check(calls==4,"no cooldown");
        Reject(()=>plan.Produce(AssistantPhrase.Preview,token));Check(calls==5,"preview concealed outage");
        var slow=new VoiceSession(2,"fixture",(p,k,s)=>{
            s.WaitHandle.WaitOne(4500);s.ThrowIfCancellationRequested();return new byte[4200];
        });
        var time=System.Diagnostics.Stopwatch.StartNew();
        Reject(()=>slow.Render(gpt,token));
        Check(time.ElapsedMilliseconds>=1700 && time.ElapsedMilliseconds<2500,"live timeout "+time.ElapsedMilliseconds);
        Log("PASS live timeout ms="+time.ElapsedMilliseconds);
        Log("PASS "+count+" prompt combinations, 26 IDs, malformed/partial/oversize, transcript, legacy, cache, fallback");
    }
    static async Task Run(Window root){
        await Task.Run((Action)Protocol);
        var prefs=AssistantPreferences.ForTeacher("lab",true);
        var dialog=new AssistantKeySettings(root,prefs,()=>true,()=>true);
        dialog.Show();dialog.Activate();await Task.Delay(200);
        var panel=Field<AssistantOptionsPanel>(dialog,"panel");
        var draft=Field<AssistantOptions>(panel,"draft");
        var provider=Field<ComboBox>(panel,"provider");
        var gender=Field<ComboBox>(panel,"gender");
        var voice=Field<ComboBox>(panel,"voice");
        var speed=Field<ComboBox>(panel,"speed");
        var style=Field<ComboBox>(panel,"style");
        var key=Field<PasswordBox>(panel,"secret");
        var preview=Field<Button>(panel,"preview");
        var state=Field<TextBlock>(panel,"state");
        var player=Field<AssistantSpeaker>(panel,"speaker");
        Check(voice.Items.Count==8 && gender.Items.Count==3 && provider.SelectedIndex==0,"default");
        Shot(dialog,"local");
        gender.SelectedIndex=2;
        await Until(()=>panel.Ready,"local selection");
        Check(voice.Items.Count==4 && draft.Voice=="pine","local men");
        voice.SelectedIndex=3;await Until(()=>panel.Ready,"new bank");
        Check(draft.Voice=="ocean","wrong local bank");
        provider.SelectedIndex=1;gender.SelectedIndex=1;
        Check(voice.Items.Count==4 && draft.Selected.Label=="Vivi","seed women");
        Click(preview);Check(!player.Busy && state.Text.Contains("密钥"),"missing key");
        key.Password="bad key";Check(!panel.Save(),"invalid key saved");
        key.Password="seed-fixture";style.SelectedIndex=1;speed.SelectedIndex=10;
        Check(draft.ConnectedKey,"empty key");
        Shot(dialog,"doubao");
        Click(preview);
        await Until(()=>!player.Busy,"seed preview");
        Check(NullSpeaker.Plays==1 && state.Text.Contains("试音结束"),"seed "+state.Text+" active="+dialog.IsActive);
        provider.SelectedIndex=2;
        Check(!draft.ConnectedKey && key.Password=="" && voice.Items.Count==10 && gender.Items.Count==4,"provider reset");
        gender.SelectedIndex=3;Check(draft.Selected.Label=="Alloy" && voice.Items.Count==1,"neutral");
        gender.SelectedIndex=2;Check(draft.Selected.Label=="Cedar","gpt men");
        key.Password="gpt-fixture";Click(preview);await Until(()=>!player.Busy,"gpt preview");
        Check(NullSpeaker.Plays==2 && state.Text.Contains("Cedar"),"gpt "+state.Text);
        Shot(dialog,"gpt");
        Check(panel.Save() && prefs.Read().ConnectedKey,"session save");
        var reloaded=AssistantPreferences.ForTeacher("lab",true).Read();
        Check(reloaded.OnlineVoice=="gpt:cedar" && reloaded.Delivery==1 && !reloaded.ConnectedKey &&
            !AssistantPreferences.ForTeacher("other",true).Read().ConnectedKey &&
            !Directory.GetFiles(Store.Root,"*.json",SearchOption.AllDirectories).Any(f=>File.ReadAllText(f).Contains("-fixture")),"key leak");
        bool cancelled=false;
        var started=new TaskCompletionSource<bool>();
        draft.Session=new VoiceSession(2,"gpt-fixture",(p,k,token)=>{
            started.TrySetResult(true);cancelled=token.WaitHandle.WaitOne(3000);return new byte[6400];
        });
        Click(preview);await Until(()=>started.Task.IsCompleted,"start");Click(preview);
        await Until(()=>cancelled,"request cancellation");
        Check(!player.Busy && NullSpeaker.Plays==2,"late audio");
        int interrupted=0;
        var laps=new long[40];
        for(int i=0;i<laps.Length;i++){
            var signal=new TaskCompletionSource<bool>();
            draft.Session=new VoiceSession(2,"gpt-fixture",(p,k,token)=>{
                signal.TrySetResult(true);
                if(token.WaitHandle.WaitOne(1500))Interlocked.Increment(ref interrupted);
                return new byte[6400];
            });
            Click(preview);
            await Until(()=>signal.Task.IsCompleted,"slow request");
            var watch=System.Diagnostics.Stopwatch.StartNew();
            if(i%2==0)Click(preview);
            else style.SelectedIndex=(style.SelectedIndex+1)%4;
            await Until(()=>Volatile.Read(ref interrupted)>i,"cancel delivery");
            laps[i]=watch.ElapsedMilliseconds;
            Check(!player.Busy && NullSpeaker.Plays==2,"late audio on new selection");
        }
        Array.Sort(laps);
        Log("PASS 40 interrupted requests, cancellation observed p95_ms="+laps[37]+" max_ms="+laps[39]);
        Click(Field<Button>(panel,"forget"));Check(!draft.ConnectedKey && prefs.Read().ConnectedKey,"draft isolation");
        dialog.SizeToContent=SizeToContent.Manual;dialog.Width=345;dialog.Height=420;await Task.Delay(100);
        provider.SelectedIndex=1;voice.SelectedIndex=4;
        voice.BringIntoView();await Task.Delay(80);Shot(dialog,"narrow");
        Click(preview);key.BringIntoView();await Task.Delay(80);Shot(dialog,"missing");
        Check(preview.ActualWidth>60 && voice.ActualWidth>120 && key.ActualWidth>130,"control collapse");
        dialog.Width=700;dialog.Height=720;
        ((FrameworkElement)dialog.Content).LayoutTransform=new ScaleTransform(2,2);
        await Task.Delay(80);voice.BringIntoView();await Task.Delay(80);Shot(dialog,"zoom");
        Check(preview.ActualWidth>60 && voice.ActualWidth>120 && key.ActualWidth>130,"zoom collapse");
        dialog.Close();Check(prefs.Read().ConnectedKey,"cancelled changes leaked");
        var desk=new AssistantDesk("演练",null,()=>true,()=>false,null){Owner=root,Preferences=prefs};
        desk.Show();desk.Activate();await Task.Delay(100);
        var speak=Field<CheckBox>(desk,"speak");
        Check(speak.IsChecked!=true,"autoplay");
        speak.IsChecked=true;
        var live=Field<AssistantSpeaker>(desk,"speaker");
        Check(live.Say(AssistantPhrase.Confirm),"desk denied");
        await Until(()=>!live.Busy,"desk completion");
        Check(NullSpeaker.Plays==3 && live.CanReplay && live.Replay(),"live response");
        await Until(()=>!live.Busy,"replay completion");
        Check(NullSpeaker.Plays==4,"live replay");
        speak.IsChecked=false;
        Check(!live.CanReplay && !live.Say(AssistantPhrase.Confirm),"muted desk");
        desk.Close();
        var trial=new AssistantTrial(root,prefs.Read(),()=>true);
        trial.Show();trial.Activate();
        var trialPlayer=Field<AssistantSpeaker>(trial,"speaker");
        Check(trialPlayer.Say(AssistantPhrase.Confirm),"trial refused");
        await Until(()=>!trialPlayer.Busy,"trial completion");
        Check(NullSpeaker.Plays==5,"trial response failed");
        trial.Close();
        Log("PASS live desk default off, output, replay, mute");
        await Answers(root,prefs);
        Log("PASS private WPF, filters, bilingual local choices, loopback HTTP + WebSocket, credentials, cancellation, narrow");
        Log("PASS voices");
    }
    [STAThread] static int Main(string[] args){
        if(AssistantSynthesis.WorkerRequest(args))return AssistantSynthesis.Worker();
        var app=new EchoApp{ShutdownMode=ShutdownMode.OnExplicitShutdown};
        using(var input=typeof(EchoApp).Assembly.GetManifestResourceStream("Theme.xaml"))
            app.Resources.MergedDictionaries.Add((ResourceDictionary)XamlReader.Load(input));
        var root=new Window{Width=480,Height=400};
        app.DispatcherUnhandledException+=(s,e)=>{e.Handled=true;Log(e.Exception.ToString());app.Shutdown(1);};
        root.Loaded+=async delegate{
            try{await Run(root);app.Shutdown(0);}catch(Exception ex){Log(ex.ToString());app.Shutdown(1);}
        };
        return app.Run(root);
    }
}
}
