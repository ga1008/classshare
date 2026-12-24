using System;
using System.IO;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Collections.Generic;

namespace ClassEcho {
internal sealed partial class ClassroomStudio {
    internal async Task ProbeModes(){
        QuickStart();
        for(int i=0;i<200 && busy;i++)await Task.Delay(100);
        CaptureProbe.Check(!busy && title.Text=="快速实录","quick load");
        var switches=CaptureProbe.Elements<CheckBox>(page).Where(c=>new[]{"录音","录屏","实时转录"}.Contains(c.Content as string)).ToArray();
        CaptureProbe.Check(switches.Length==3,"switch count");
        for(int mask=0;mask<8;mask++){
            for(int i=0;i<3;i++){
                switches[i].IsChecked=(mask&(1<<i))!=0;
                switches[i].RaiseEvent(new RoutedEventArgs(CheckBox.ClickEvent));
            }
            CaptureProbe.Check(keepVoice==((mask&1)!=0) && keepDisplay==((mask&2)!=0) && transcribe==((mask&4)!=0),"switch "+mask);
        }
        CaptureProbe.Snap(this,"quick");
        Width=650;Height=470;await Task.Delay(300);
        CaptureProbe.Snap(this,"quick-small");
        foreach(var i in new[]{0,2}){
            switches[i].IsChecked=false;switches[i].RaiseEvent(new RoutedEventArgs(CheckBox.ClickEvent));
        }
        foreach(var b in CaptureProbe.Elements<PasswordBox>(page))
            if(b.IsVisible)b.Password="synthetic-ui-recording";
        CaptureProbe.Check(!CaptureProbe.Elements<PasswordBox>(page).Any(b=>b.IsVisible),"automatic encryption");
        var start=actions.Children.OfType<Button>().Last();
        CaptureProbe.Check(start.IsEnabled && !keepVoice && keepDisplay && !transcribe,"screen only available");
        start.RaiseEvent(new RoutedEventArgs(System.Windows.Controls.Button.ClickEvent));
        await CaptureProbe.Wait(()=>recording);
        await Task.Delay(5700);
        CaptureProbe.Check(AssistantTap==null && selectedMic==null && recording,"capture without microphone");
        CaptureProbe.Snap(this,"in-progress");
        actions.Children.OfType<Button>().Last().RaiseEvent(new RoutedEventArgs(System.Windows.Controls.Button.ClickEvent));
        await CaptureProbe.Wait(()=>!busy && !recording && Draft.Finished);
        CaptureProbe.Check(Draft.Screens.Single().Blocks>0 && Draft.Parts.All(p=>p.NoAudio),"screen-to-review");
        CaptureProbe.Snap(this,"review");Lock();
    }
}
internal static class CaptureProbe {
    internal static void Check(bool ok,string msg){if(!ok)throw new Exception(msg);}
    internal static IEnumerable<T> Elements<T>(DependencyObject obj) where T:class {
        if(obj is T)yield return obj as T;
        for(int i=0;i<VisualTreeHelper.GetChildrenCount(obj);i++)
            foreach(var child in Elements<T>(VisualTreeHelper.GetChild(obj,i)))yield return child;
    }
    internal static void Snap(Window w,string name){
        w.UpdateLayout();
        var bmp=new RenderTargetBitmap((int)w.ActualWidth,(int)w.ActualHeight,96,96,PixelFormats.Pbgra32);
        bmp.Render(w);var encoder=new PngBitmapEncoder();encoder.Frames.Add(BitmapFrame.Create(bmp));
        using(var file=File.Create(name+".png"))encoder.Save(file);
    }
    internal static async Task Wait(Func<bool> done){
        for(int i=0;i<1400;i++){if(done())return;await Task.Delay(100);}
        throw new TimeoutException();
    }
    static string P(string f){return Path.GetFullPath(f);}
    static async Task Files(){
        using(var shelf=new ClassroomMaterials{Allowed=()=>true,Private=true}){
            var manager=new MaterialWindow(shelf);
            manager.Show();
            shelf.Add(new[]{P("mix"),P("extra.md"),P("mix/topic.txt"),P("extra.md")});
            await Wait(()=>shelf.Has && !shelf.Busy);
            await Task.Delay(300);
            Snap(manager,"materials");manager.Width=450;manager.Height=420;
            await Task.Delay(300);Snap(manager,"materials-small");
            Console.WriteLine(shelf.Status);
            foreach(var e in shelf.Items)Console.WriteLine(Path.GetFileName(e.Path)+" "+e.Status);
            Check(shelf.Items.Count(i=>i.Path==P("mix/topic.txt"))==1 && shelf.Items.Count(i=>i.Path==P("extra.md"))==1,"dedup");
            Check(shelf.Index.Find("会议地点在哪里").Text.Contains("明德楼"),"exact source");
            Check(shelf.Index.Find("深层代号").Text.Contains("燕子"),"unlimited depth");
            Check(!shelf.Index.Find("秘密泄漏").Ok,"unsafe path");
            foreach(string name in new[]{"old.doc","slides.ppt","slides.pptx","word.docx","page.pdf","voice.wav","video.mp4","poster.bmp"}){
                var found=shelf.Index.Rows.FirstOrDefault(r=>r.Source.Contains(name));
                Console.WriteLine(name+" "+(found==null?"unread":found.Text));
                Check(found!=null,"extraction "+name);
            }
            Check(shelf.Index.Rows.Any(r=>r.Source.Contains("video.mp4") && r.Text.Contains("计算机网络")),"movie audio");
            shelf.Remove(P("mix"));
            Check(!shelf.Index.Find("深层代号").Ok,"stale result");
            await Wait(()=>!shelf.Busy);
            shelf.Add(new[]{P("replace.json")},P("extra.md"));
            await Wait(()=>shelf.IsRoot(P("replace.json")) && !shelf.Busy);
            Check(!shelf.Index.Find("会议地点在哪里").Ok && shelf.Index.Find("更换标题").Ok,"replace");
            shelf.Add(new[]{P("mix/甲")});
            await Wait(()=>shelf.IsRoot(P("mix/甲")) && !shelf.Busy);
            shelf.Remove(P("mix/甲/乙"));
            await Wait(()=>!shelf.Busy);
            shelf.Add(new[]{P("mix/甲/乙/丙/丁/戊/说明.py")});
            await Wait(()=>!shelf.Busy && shelf.Index.Find("深层代号").Ok);
            Check(!shelf.Items.Any(i=>i.Path.EndsWith("other.ts")),"excluded siblings");
            shelf.Add(new[]{P("mix")});await Wait(()=>shelf.Busy);
            shelf.Reset();await Task.Delay(500);
            Check(!shelf.Index.Any && !shelf.Has && shelf.Items.Count==0,"cancel");
            manager.Close();
        }
        Console.WriteLine("PASS materials");
    }
    static async Task CaptureModes(){
        const string pass="test-recording-secret";
        var raw=File.ReadAllBytes("fixture.pcm");
        // The microphone can start before the screen. Its first 100 ms remain
        // in the original. A quick resume must never bleed into the prior export.
        using(var v=ClassroomVault.Create(P("."),pass,"teacher",ClassroomVault.Key(),"同步",true,true)){
            v.Data.Running=true;
            var t=v.BeginScreen(100,true,false);
            v.Commit(raw,32000,0);t.AudioThrough=v.Data.LastMs;
            v.VideoBlock(t,new byte[188],188,1340);
            v.Commit(Enumerable.Repeat((byte)127,32000).ToArray(),32000,1000);
            using(var sound=new MemoryStream()){
                v.ScreenSound(t,sound,CancellationToken.None);
                byte[] result=sound.ToArray();
                Check(result.Length==1240*32,"screen time");
                Check(result.Take(900*32).SequenceEqual(raw.Skip(100*32).Take(900*32)),"pre-roll offset");
                Check(result.Skip(900*32).All(x=>x==0),"next recording leaked into clip");
            }
            Console.WriteLine("PASS pre-roll and pause boundary");
        }
        for(int mask=1;mask<8;mask++){
            bool audio=(mask&1)!=0,video=(mask&2)!=0,stt=(mask&4)!=0;
            string run=ClassroomVault.Key(),dir;
            using(var v=ClassroomVault.Create(P("."),pass,"teacher",run,"测试",true,true)){
                dir=v.Folder;v.KeepAudio=audio;
                for(int round=0;round<2;round++){
                    v.Data.Running=true;v.Save();
                    int start=v.Data.LastMs;
                    var take=video?v.BeginScreen(start,audio,!audio && !stt):null;
                    using(var stop=new CancellationTokenSource()){
                        var screen=video?Task.Run(()=>ClassroomScreen.Encode(v,take,
                            "-re -f lavfi -i testsrc2=size=480x270:rate=10",ms=>{if(ms>start+(round==0?6400:1600))stop.Cancel();},stop.Token)):null;
                        if(audio || stt){
                            using(var model=stt?new ClassroomRecognizer("small"):null)
                            using(var live=stt?new ClassroomLive(v,"small",model.Recognize):null){
                                await ClassroomAudio.Pump(v,new MemoryStream(raw),start,(ms,value)=>{},live);
                                if(live!=null)await live.Finish(30000);
                            }
                        }
                        if(screen!=null)await screen;
                    }
                    if(take!=null && audio)take.AudioThrough=v.Data.LastMs;
                    if(round==0){
                        v.Data.Running=false;
                        v.Note("pause",v.Data.LastMs,v.Data.LastMs);
                        v.Save();
                        v.ClearTransient();
                    }
                }
                if(mask!=2 && mask!=6){v.Data.Running=false;v.Save();} // simulate a power loss on two paths
            }
            using(var v=ClassroomVault.OpenInstant(dir,pass,"teacher",run)){
                if(mask==2 || mask==6)Check(!v.Data.Running && v.Data.Notes.Any(n=>n.kind=="interrupt"),"power recovery");
                v.Verify();Check(v.Data.Parts.Count>0 && v.Data.Parts.All(p=>p.NoAudio!=audio),"persistence "+mask);
                int cut=v.Data.Notes.Single(x=>x.kind=="pause").start_ms;
                Check(cut>0 && v.Data.LastMs>cut && v.Data.Parts.Any(x=>x.Start==cut),"resume timestamp");
                if(audio){
                    using(var replay=new MemoryStream()){
                        for(int i=0;i<v.Data.Parts.Count;i++){
                            var data=v.Audio(i);replay.Write(data,0,data.Length);
                        }
                        Check(replay.ToArray().SequenceEqual(raw.Concat(raw)),"PCM crossing pause");
                    }
                }
                v.Data.Finished=true;v.Save();v.Verify();
                Console.WriteLine("PASS pause, resume, finish and verify mask="+mask+" at "+cut);
                if(stt)Check(String.Concat(v.Data.Parts.Select(x=>x.Text)).Contains("计算机网络"),"real local model");
                if(!audio)Check(Directory.GetFiles(dir,"0*.ce").All(x=>new FileInfo(x).Length<90),"audio persisted");
                if(video){
                    var t=v.Data.Screens.First();
                    Check(v.Data.Screens.Count==2 && v.Data.Screens.All(x=>x.Blocks>=1),"no screen");
                    v.ReadScreen(v.Data.Screens.Last(),Stream.Null,CancellationToken.None);
                    await ClassroomScreen.Export(v,t,P("export-"+mask+".mp4"),CancellationToken.None);
                    using(var file=File.Open(Directory.GetFiles(dir,"screen-"+t.Id+"-*.cev").First(),FileMode.Open,FileAccess.ReadWrite)){
                        int b=file.ReadByte();file.Position=0;file.WriteByte((byte)(b^1));
                    }
                    try{v.ReadScreen(t,Stream.Null,CancellationToken.None);throw new Exception("corruption");}
                    catch(System.Security.Cryptography.CryptographicException){}
                }
            }
            Console.WriteLine("PASS selection "+mask);
        }
    }
    [STAThread] static int Main(string[] args){
        if(AssistantFolderReader.WorkerRequest(args))return AssistantFolderReader.Worker();
        var app=new Application{ShutdownMode=ShutdownMode.OnExplicitShutdown};
        using(var stream=typeof(CaptureProbe).Assembly.GetManifestResourceStream("Theme.xaml"))
            app.Resources.MergedDictionaries.Add((ResourceDictionary)XamlReader.Load(stream));
        using(var log=new StreamWriter("result.txt"){AutoFlush=true}){
            Console.SetOut(log);
            app.Dispatcher.BeginInvoke(new Action(async ()=>{
                try{
                    var c=new Dictionary<string,object>{{"name","验证教师"},{"owner_key","teacher"},{"token","mock"},{"public_device",true},{"instant",true}};
                    var rid=ClassroomVault.Key();
                    var window=new ClassroomStudio(null,c,rid,"临时课堂 · 课程研讨",rid);
                    window.Show();await window.ProbeModes();Console.WriteLine("PASS switch UI");
                    await Files();
                    await CaptureModes();Console.WriteLine("PASS complete");
                    app.Shutdown(0);
                }catch(Exception e){Console.WriteLine(e);app.Shutdown(1);}
            }));
            return app.Run();
        }
    }
}
}
