using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using Json=System.Collections.Generic.Dictionary<string,object>;

namespace ClassEcho {
internal sealed partial class ClassroomWindow {
    internal async Task LeaseProbe(ClassroomStudio current){
        // The owner remains unloaded. No polling, device login or production network.
        studio=current;run=ClassroomVault.Key();recordingLease=5400;
        session=new Json{{"role","teacher"},{"expires",6000},{"public_device",true}};
        studio.StartDirect();
        await AdaptiveProbe.Wait(()=>studio.IsCapturing && studio.AssistantTap!=null && studio.AssistantTap.Ready);
        foreach(int time in new[]{30,300,5340}){
            Clock(new Json{{"server_time",time}});
            snapshot=new Json{{"status","live"},{"is_host",true},{"host_valid",true},{"lease_until",5400}};
            AdaptiveProbe.Check(RecordAllowed(run),"R07 revalidated at t="+time);
            Work(()=>{throw new ClassroomError(time==5340?403:0,"fixture");},true);
            CheckRecordingLease();
            AdaptiveProbe.Check(!RecordAllowed(run) && !DrawAllowed() && studio.IsCapturing &&
                RecordingConnection().Contains("待核验"),"R07 isolated failure holds recording, commands off at t="+time);
        }
        Clock(new Json{{"server_time",5400}});CheckRecordingLease();
        AdaptiveProbe.Check(studio.Locking && !studio.IsCapturing,"R07 expired lease stops input");
        await AdaptiveProbe.Wait(()=>!studio.IsVisible);
        studio=null;session=null;run=null;Close();
    }
}
internal sealed partial class ClassroomStudio {
    internal async Task DirectProbe(){
        var clock=Stopwatch.StartNew();
        AdaptiveProbe.Check(!File.Exists("opens"),"R01 no recording before click");
        StartDirect();StartDirect();
        await AdaptiveProbe.Wait(()=>recording && title.Text=="正在录制");
        AdaptiveProbe.Check(keepVoice && !transcribe && !keepDisplay && File.ReadAllText("opens")=="A" &&
            Draft.Running && AssistantTap!=null && AssistantTap.Ready && recovery!=null && !temporaryKey,
            "R01 one click, public fixed disk, automatic key, no USB/model/extra consent screen, first frame ms="+clock.ElapsedMilliseconds);
        var folder=vault.Folder;
        var original=recovery;
        AdaptiveProbe.Check(!Directory.GetFiles(Path.GetDirectoryName(folder),"*.tmp").Any() &&
            !System.Text.Encoding.ASCII.GetString(File.ReadAllBytes(Path.Combine(folder,"unlock.v1"))).Contains(original),
            "R05 own write test removed, protected key");
        AdaptiveProbe.Snap(this,"direct");
        Width=490;MinWidth=460;Width=490;Height=460;await Task.Delay(250);AdaptiveProbe.Snap(this,"small");
        AdaptiveProbe.Click(actions,"停止采集并保存余段");
        await AdaptiveProbe.Wait(()=>!busy && !recording && Draft.LastMs>0);
        int saved=Draft.LastMs;
        AdaptiveProbe.Check(Draft.Parts.All(p=>!p.NoAudio) && !Draft.Running && !transcribe && !keepDisplay,"R01 pause");
        await Task.Delay(210);
        AdaptiveProbe.Click(actions,"按所选项目开始课堂实录");
        await AdaptiveProbe.Wait(()=>recording && title.Text=="正在录制");
        await Task.Delay(550);
        File.WriteAllText("unplug","");
        await AdaptiveProbe.Wait(()=>!recording && !busy && hint.Text.Contains("已写至"));
        AdaptiveProbe.Check(Draft.LastMs>saved && Draft.Notes.Any(n=>n.kind=="pause") &&
            Draft.Notes.Any(n=>n.kind=="interrupt") && !Draft.Running && File.ReadAllText("opens")=="AA",
            "R03 recording mic unplug preserves current segment, explicit resume, no third open");
        AdaptiveProbe.Snap(this,"unplug");
        File.Delete("unplug");
        int end=Draft.LastMs;vault.Verify();Lock();
        using(var other=AdaptiveProbe.Key('b'))
            AdaptiveProbe.Check(other.Recall(folder)==null,"R05 different login rejected");
        using(var key=AdaptiveProbe.Key('a')){
            var code=key.Recall(folder);
            AdaptiveProbe.Check(code==original,"R05 same teacher unlock after new login");
            using(var restored=ClassroomVault.Open(folder,code,owner,true)){
                restored.Verify();
                AdaptiveProbe.Check(restored.Data.LastMs==end &&
                    Enumerable.Range(0,restored.Data.Parts.Count).All(i=>restored.Audio(i).All(b=>b==12)),
                    "R05 decrypted replay and pause boundaries");
            }
        }
        using(var copy=ClassroomVault.Open(folder,original,owner,false)){
            copy.Verify();AdaptiveProbe.Check(copy.Data.LastMs==end,"R05 recovery code on teacher edition");
        }
    }
    internal async Task ConfigureProbe(){
        QuickStart();await AdaptiveProbe.Wait(()=>!busy);
        AdaptiveProbe.Check(!recording && !keepDisplay && !transcribe && keepVoice,"R01 settings no implicit capture");
        AdaptiveProbe.Snap(this,"settings");
        File.WriteAllText("absent","");
        AdaptiveProbe.Click(actions,"重新查找麦克风");await AdaptiveProbe.Wait(()=>!busy);
        AdaptiveProbe.Check(hint.Text.Contains("未找到麦克风") && !recording,"R01 no mic, screen remains optional");
        File.Delete("absent");
        File.WriteAllText("multiple","");
        AdaptiveProbe.Click(actions,"重新查找麦克风");await AdaptiveProbe.Wait(()=>!busy);
        var mic=AdaptiveProbe.Find<ComboBox>(page,"输入设备");
        AdaptiveProbe.Check(mic.SelectedIndex==0 && File.ReadAllText("opens")=="AA","R01 stable explicit mic only, enumeration silent");
        File.Delete("multiple");
        Lock();
    }
    internal async Task BusyProbe(){
        File.WriteAllText("busy","");
        StartDirect();await AdaptiveProbe.Wait(()=>!busy && !recording && hint.Text.Contains("麦克风未返回音频"));
        AdaptiveProbe.Check(Draft.Parts.Count==0 && !Draft.Running,"R03 unavailable mic never claims saved audio");
        AdaptiveProbe.Snap(this,"busy");Lock();File.Delete("busy");
    }
}
internal sealed partial class AssistantDesk {
    internal async Task NearProbe(){
        var source=new AssistantAudioTap(0,"room",false,true){Near="near-room"};
        SourceChanged(source);
        await AdaptiveProbe.Wait(()=>!releasing);
        var data=Enumerable.Repeat((byte)77,3200).ToArray();
        await Task.Delay(20);source.Block(data,0,3200,100);
        AdaptiveProbe.Check(AdaptiveProbe.NearOpens==0 && BeginVoice("hold"),"R03 near mic starts only on active press");
        await AdaptiveProbe.Wait(()=>call.Ready);
        AdaptiveProbe.Check(!call.Shared && call.Peak==0 && source.Block(data,0,3200,200) && call.Peak==0,
            "R03 different inputs, simulated spill masked and never used as command");
        AdaptiveProbe.Unplug=true;
        await AdaptiveProbe.Wait(()=>!call.Active);
        AdaptiveProbe.Check(AdaptiveProbe.NearOpens==1 && source.Block(data,0,3200,300) && source.Ready,
            "R03 near disconnect cancels call and protects room tail");
        var web=new AssistantAudioTap(0,"room",true,true);
        SourceChanged(web);web.Block(data,0,3200,100);
        AdaptiveProbe.Check(!BeginVoice("hold") && !voice.IsEnabled && !speak.IsEnabled && !web.ReserveNear(),
            "R03 online capture disables new calls and playback");
        Retire();
    }
}
internal static class AdaptiveProbe {
    internal static volatile bool Unplug,Full;
    internal static int NearOpens,Delay;
    internal static void Check(bool value,string name){
        if(!value)throw new Exception(name);
        Console.WriteLine("PASS "+name);
    }
    internal static async Task Wait(Func<bool> ready){
        for(int i=0;i<400;i++){if(ready())return;await Task.Delay(50);}
        throw new TimeoutException();
    }
    internal static T Find<T>(DependencyObject obj,string name) where T:FrameworkElement{
        var current=obj as T;
        if(current!=null && (Equals(current.ToolTip,name) || System.Windows.Automation.AutomationProperties.GetName(current)==name))return current;
        for(int i=0;i<VisualTreeHelper.GetChildrenCount(obj);i++){
            var found=Find<T>(VisualTreeHelper.GetChild(obj,i),name);
            if(found!=null)return found;
        }
        return null;
    }
    internal static void Click(Panel actions,string tip){
        var b=Find<Button>(actions,tip);
        if(b==null || !b.IsEnabled)throw new Exception("Button "+tip);
        b.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
    }
    internal static void Snap(Window w,string name){
        w.UpdateLayout();
        var bmp=new RenderTargetBitmap((int)w.ActualWidth,(int)w.ActualHeight,96,96,PixelFormats.Pbgra32);
        bmp.Render(w);var encoder=new PngBitmapEncoder();encoder.Frames.Add(BitmapFrame.Create(bmp));
        using(var file=File.Create(name+".png"))encoder.Save(file);
    }
    internal static RecordingKeys Key(char c){
        var keys=new RecordingKeys();
        var payload=new Json{{"role","teacher"},{"local_unlock_v1",new string(c,64)}};
        keys.Bind(payload);
        if(payload.ContainsKey("local_unlock_v1"))throw new Exception("session retained key");
        return keys;
    }
    static void Routes(){
        var guid=Guid.NewGuid().ToString("B");
        var mic=new Capture.ClassroomMic{Selector=@"@device_cm_{test}\wave_"+guid,Stable=true,Label="room"};
        using(var room=new RoomSession(null)){
            var inventory=new RoomInventory(0);
            typeof(RoomSession).GetProperty("Inventory",BindingFlags.Instance|BindingFlags.NonPublic).SetValue(room,inventory);
            var a=RoomPort.Input(0,mic,null);
            var b=RoomPort.Input(0,null,"teacher · 112233445566");
            inventory.Ports.Add(a);inventory.Ports.Add(b);
            a.Endpoint=b.Endpoint="{0.0.1.00000000}."+guid;
            a.TestRoute=room.Route(a);b.TestRoute=room.Route(b);
            a.Passed=b.Passed=true;
            Check(a.Matches(a.Endpoint) && room.Apply(a,b,null,false) && DualInput.Resolve(room,mic)==null,
                "R03 matched wave GUID, same endpoint rejected");
            b.Endpoint=null;Check(DualInput.Resolve(room,mic)==null,"R03 unknown endpoint rejected");
            b.Endpoint="near";
            Check(DualInput.Resolve(room,mic)==b.Command,"R03 two checked routes accepted");
            room.Notify();room.Refresh(true);
            Check(DualInput.Resolve(room,mic)==null,"R03 generation invalidation");
        }
    }
    static async Task Pressure(){
        Check(AdaptiveCapture.BaseLevel(2,3L<<30,true)==4 && AdaptiveCapture.BaseLevel(4,8L<<30,true)==0 &&
              AdaptiveCapture.BaseLevel(8,16L<<30,false)==0,"R04 profile selection");
        using(var b=new AdaptiveCapture(false)){
            await Task.Delay(500);
            int initial=b.Stage;
            for(int i=0;i<2;i++)b.Sample(1L<<29,90,2,100,0);
            Check(b.Stage==initial,"R04 two stressed samples do not flap");
            b.Sample(1L<<29,90,2,100,0);
            Check(b.Stage==initial+1,"R04 sustained overload sheds one level");
            b.Depth(3);Check(b.Stage==4 && AdaptiveCapture.Level==4,"R04 immediate 3/4 queue protection");
            b.Depth(0);b.Sample(2L<<30,1,0,0,0);
            for(int i=0;i<11;i++)b.Sample(2L<<30,1,0,0,0);
            Check(!b.Rested,"R04 stable 55 s simulated");
            b.Sample(2L<<30,1,0,0,0);
            Check(b.Rested && b.Stage==4,"R04 stable 60 s requires manual restore");
            b.Restore();Check(b.Stage==initial,"R04 manual restore");
        }
        Check(AdaptiveCapture.Level==0,"R04 no active sampler after disposal");
        int failed=0;
        using(var stop=new ManualResetEventSlim()){
            var queue=new AssistantPcm((buf,i,n)=>stop.Wait(10000),()=>Interlocked.Increment(ref failed));
            var watch=Stopwatch.StartNew();
            var bytes=new byte[3200];
            for(int i=0;i<64;i++)queue.Offer(bytes,0,bytes.Length);
            Check(failed==1 && queue.Failed && watch.ElapsedMilliseconds<200,"R02 stalled subscriber bounded, failure only once");
            queue.Stop();stop.Set();await queue.Complete();
        }
        Check(!ClassroomWindow.RecordingExpired(30,301) && !ClassroomWindow.RecordingExpired(300,301) &&
            ClassroomWindow.RecordingExpired(301,301),"R07 simulated lease at 30, 300 and expiry");
        Environment.SetEnvironmentVariable("CLASSECHO_ADAPTIVE_CAPTURE","0");
        Environment.SetEnvironmentVariable("CLASSECHO_DUAL_INPUT","0");
        Check(!AdaptiveCapture.Enabled && !DualInput.Enabled,"R04 independent switches");
        Environment.SetEnvironmentVariable("CLASSECHO_ADAPTIVE_CAPTURE",null);
        Environment.SetEnvironmentVariable("CLASSECHO_DUAL_INPUT",null);
    }
    static async Task Failure(bool full){
        string path,pass="fixture-recording-password";
        using(var v=ClassroomVault.Create(Environment.CurrentDirectory,pass,"teacher",ClassroomVault.Key(),"test",true)){
            path=v.Folder;v.Data.Running=true;v.Save();
            Full=full;Delay=full?0:3200;
            using(var budget=new AdaptiveCapture(false)){
                v.Budget=budget;
                var pcm=Enumerable.Repeat((byte)17,ClassroomVault.BlockBytes*8).ToArray();
                bool failed=false;
                try{await ClassroomAudio.Pump(v,new MemoryStream(pcm),0,(ms,value)=>budget.Beat());}
                catch(IOException){failed=true;}
                finally{Full=false;Delay=0;v.Budget=null;}
                Check(failed && (full?v.Data.LastMs==12000:budget.Stage==4 && v.Data.LastMs==72000),
                    "R05 "+(full?"disk full keeps prior block":"slow writer stops and saves queued tail")+" last_ms="+v.Data.LastMs);
            }
        }
        using(var v=ClassroomVault.Open(path,pass,"teacher",true)){
            v.Verify();
            Check(v.Data.LastMs==(full?12000:72000) && !v.Data.Running && v.Data.Notes.Any(n=>n.kind=="interrupt"),
                "R05 authenticated recovery with interruption");
        }
    }
    static async Task Backlog(bool voice){
        using(var v=ClassroomVault.Create(Environment.CurrentDirectory,"fixture-recording-password","teacher",ClassroomVault.Key(),"test",true))
        using(var budget=new AdaptiveCapture(true)){
            v.Budget=budget;v.KeepAudio=voice;v.Data.Running=true;v.Save();budget.Protect();
            var release=new TaskCompletionSource<string>();
            using(var live=new ClassroomLive(v,"small",(b,t)=>release.Task)){
                bool paused=false;
                var pcm=Enumerable.Repeat((byte)17,32000*8*16).ToArray();
                try{await ClassroomAudio.Pump(v,new MemoryStream(pcm),0,(ms,value)=>budget.Beat(),live);}
                catch(IOException ex){if(!ex.Message.Contains("转录积压"))throw;paused=true;}
                finally{release.TrySetResult("first");}
                await live.Finish(1000);
                if(voice)Check(!paused && v.Data.LastMs==128000 && live.Snapshot().Stopped &&
                    live.Snapshot().Pending>=3,"R04 stalled ASR: full audio retained, captions deferred");
                else Check(paused && v.Data.Parts.Count<=13 && v.Data.Parts.All(p=>p.NoAudio),
                    "R04 transcript-only: bounded pause, no retained audio");
            }
            v.Budget=null;v.ClearTransient();v.Data.Running=false;v.Data.Finished=true;v.Save();
            int calls=0;
            await ClassroomAudio.Complete(v,(b,t)=>{calls++;return Task.FromResult("repair");},i=>{},CancellationToken.None);
            Check(voice?calls>0 && v.Data.Parts.All(p=>p.Text!=null):calls==0,"R04 repair only with consented audio="+voice);
        }
    }
    static void OldLogin(){
        string root=Environment.CurrentDirectory;
        string folder=Directory.CreateDirectory(Path.Combine(root,"key-test")).FullName;
        string code=RecordingKeys.NewCode();
        using(var qr=new RecordingKeys()){
            Check(!qr.Remember(folder,code) && qr.Recall(folder)==code && Directory.GetFiles(folder).Length==0,
                "R05 legacy QR session only, no plaintext fallback");
        }
        using(var next=new RecordingKeys())Check(next.Recall(folder)==null,"R05 QR not inherited");
        using(var password=RecordingKeys.ForLogin("teacher","fixture-only")){
            Check(password.Remember(folder,code) && password.Recall(folder)==code,"R05 old service password-only unlock");
        }
        using(var wrong=RecordingKeys.ForLogin("someone-else","fixture-only"))
            Check(wrong.Recall(folder)==null,"R05 same Windows login and password, different teacher denied");
        using(var upgraded=RecordingKeys.ForLogin("teacher","fixture-only")){
            upgraded.Bind(new Json{{"role","teacher"},{"local_unlock_v1",new string('b',64)}});
            Check(upgraded.Recall(folder)==code,"R05 service upgrade still reads password-bound key");
        }
        string bad=Path.Combine(root,"read-only-fixture");
        File.WriteAllText(bad,"do not overwrite");
        var nextDisk=RecordingStorage.Choose(new[]{bad,root},3,CancellationToken.None);
        Check(nextDisk!=null && nextDisk.Root==root && File.ReadAllText(bad)=="do not overwrite" &&
            !Directory.GetFiles(root,".ce-*.tmp").Any(),"R05 unusable first path skips to writable candidate before recording");
    }
    static async Task Run(){
        var auth=new Json{{"owner_key","teacher"},{"name","测试教师"},{"public_device",true},{"token","mock"}};
        var run=ClassroomVault.Key();
        using(var keys=Key('a')){
            Func<ClassroomStudio> setup=()=>{
                var s=new ClassroomStudio(null,auth,run,"计算机网络原理 · 教学示范班 · 第 30 次"){Keys=keys};
                s.Show();return s;
            };
            await setup().DirectProbe();
            await setup().ConfigureProbe();
            await setup().BusyProbe();
            await new ClassroomWindow(new ClassroomApi("http://127.0.0.1:1")).LeaseProbe(setup());
        }
        var desk=new AssistantDesk("教学示范",null,()=>true,()=>false,null);
        desk.Show();await desk.NearProbe();
        Routes();
        await Pressure();
        await Task.Run((Action)OldLogin);
        await Task.Run(()=>Backlog(true));
        await Task.Run(()=>Backlog(false));
        await Task.Run(()=>Failure(true));
        await Task.Run(()=>Failure(false));
        Console.WriteLine("PASS complete");
    }
    [STAThread] public static int Main(){
        var app=new Application{ShutdownMode=ShutdownMode.OnExplicitShutdown};
        using(var stream=typeof(AdaptiveProbe).Assembly.GetManifestResourceStream("Theme.xaml"))
            app.Resources.MergedDictionaries.Add((ResourceDictionary)XamlReader.Load(stream));
        using(var log=new StreamWriter("result.txt"){AutoFlush=true}){
            Console.SetOut(log);
            app.Dispatcher.BeginInvoke(new Action(async ()=>{
                try{await Run();app.Shutdown(0);}catch(Exception e){Console.WriteLine(e);app.Shutdown(1);}
            }));
            return app.Run();
        }
    }
}
}
