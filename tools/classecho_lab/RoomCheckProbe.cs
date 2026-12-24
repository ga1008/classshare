using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Automation.Peers;
using System.Windows.Automation.Provider;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Media.Imaging;

namespace ClassEcho {
internal static class RoomCheckProbe {
    static T Field<T>(object owner,string name){
        return (T)owner.GetType().GetField(name,BindingFlags.Instance|BindingFlags.NonPublic).GetValue(owner);
    }
    static void Check(bool ok,string name){if(!ok)throw new Exception(name);Console.WriteLine("PASS "+name);}
    static void Click(Button b){
        if(!b.IsEnabled)throw new InvalidOperationException("Disabled "+b.ToolTip);
        b.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
    }
    static void KeyEvent(Button target,Key key,RoutedEvent kind){
        var args=new KeyEventArgs(Keyboard.PrimaryDevice,PresentationSource.FromVisual(target),Environment.TickCount,key);
        args.RoutedEvent=kind;target.RaiseEvent(args);
        if(!args.Handled)throw new Exception("Unhandled "+key);
    }
    static bool PrivateText(AutomationPeer peer){
        if(peer==null)return false;
        if((peer.GetName()??"").Contains("PRIVATE") || (peer.GetHelpText()??"").Contains("PRIVATE"))return true;
        var edit=peer.GetPattern(PatternInterface.Value) as IValueProvider;
        if(edit!=null && (edit.Value??"").Contains("PRIVATE"))return true;
        var children=peer.GetChildren();
        return children!=null && children.Any(PrivateText);
    }
    static void Snap(Window w,string name){
        w.UpdateLayout();var root=(FrameworkElement)w.Content;
        var shot=new RenderTargetBitmap((int)w.ActualWidth,(int)w.ActualHeight,96,96,PixelFormats.Pbgra32);
        shot.Render(w);var enc=new PngBitmapEncoder();
        enc.Frames.Add(BitmapFrame.Create(shot));
        using(var f=File.Create(name+".png"))enc.Save(f);
    }
    static async Task Until(Func<bool> ready){
        for(int i=0;i<500;i++){if(ready())return;await Task.Delay(50);}
        throw new TimeoutException();
    }
    static string Quality(int ambient,int speech,bool gap){
        var b=new byte[128000];
        for(int i=0;i<b.Length;i+=2)BitConverter.GetBytes((short)(i<32000?ambient:speech)).CopyTo(b,i);
        var sample=new RoomAudio.Sample(x=>{});
        sample.Add(b,32000,0);sample.Add(b.Skip(32000).ToArray(),96000,gap?900:100);
        string answer=sample.Quality();sample.Dispose();
        if(sample.Data.Any(x=>x!=0))throw new Exception("PCM not wiped");
        return answer;
    }
    static async Task Run(){
        Check(Quality(15,2500,false)=="" && Quality(15,2500,true).Contains("中断") &&
            Quality(0,100,false).Contains("太轻") && Quality(3000,3500,false).Contains("背景") &&
            Quality(20,32767,false).Contains("过载"),"E03 gap, quiet, noisy, clipping and sample purge");
        Check(RoomAudio.Phrase("给大家十秒。") && !RoomAudio.Phrase("给大家十五秒"),"E03 exact local phrase");
        var watch=Stopwatch.StartNew();
        string use="";
        using(var room=new RoomSession(null)){
            room.Start();
            var w=new RoomCheckWindow(room,()=>true,()=>use,()=>"平台  未检测",()=>false,()=>{});
            w.Show();await Until(()=>room.Inventory!=null);
            var m=Field<ComboBox>(w,"devices");
            var mode=Field<ComboBox>(w,"mode");
            var action=Field<Button>(w,"action");
            var status=Field<TextBlock>(w,"status");
            var result=Field<TextBlock>(w,"result");
            await Task.Delay(100);
            Snap(w,"choose");
            Check(!File.Exists("opened") && m.Items.Count==2 && m.SelectedIndex<0 && !action.IsEnabled &&
                m.Items[0].ToString()!=m.Items[1].ToString() && !m.Items[0].ToString().Contains("@device"),
                "E01 zero passive streams, E02 no automatic merge");
            m.SelectedIndex=1;var picked=(RoomPort)m.SelectedItem;
            Click(action);await Task.Delay(1650);Snap(w,"listen");
            await Until(()=>!room.Testing);
            Console.WriteLine("decoder "+picked.Result);
            Check(picked.Result=="短句正确" && room.RecordKey==null,"E03 local decoder, consent separate from application");
            Click(action);watch.Stop();
            Check(room.Ready && room.RecordKey==picked.Key && File.ReadAllText("opened")=="B","E02 applied selected input");
            Console.WriteLine("synthetic chosen_ms="+watch.ElapsedMilliseconds);
            Snap(w,"applied");
            File.WriteAllText("reverse","");
            var now=await Capture.ClassroomMics(CancellationToken.None);
            var recording=room.Selection(now,null);
            Check(recording!=null && recording.Selector==picked.Recorder.Selector && recording==now.Items[0],
                "E02 re-enumerated after reversed ports");
            var one=Capture.ParseClassroomMics("\"USB microphone\" (audio)\nAlternative name \"@device_a\"");
            Check(room.Selection(one,null)==null,"E02 lost selection never maps to remaining mic");
            var peak=await Task.Run(()=>ClassroomAudio.TestMic(recording.Selector,CancellationToken.None));
            Check(peak>450 && File.ReadAllText("opened")=="BB","E02 strong marker through recording pipeline");
            m.SelectedIndex=0;Click(action);await Task.Delay(300);Click(Field<Button>(w,"leave"));
            await Until(()=>!room.Testing);
            Check(room.RecordKey==picked.Key && !room.Testing,"E01 cancel keeps prior choice");
            File.WriteAllText("busy","");Click(action);await Until(()=>!room.Testing);
            Check(status.Text.Contains("占用") && room.RecordKey==picked.Key,"E03 busy, no success and no overwrite");
            Snap(w,"busy");
            File.WriteAllText("denied","");
            Click(action);await Until(()=>!room.Testing);
            Check(status.Text.Contains("拒绝") && room.RecordKey==picked.Key,"E03 injected permission denial");
            File.Delete("denied");
            File.WriteAllText("muted","");
            mode.SelectedIndex=2;Click(action);await Until(()=>!room.Testing);
            Check(status.Text.Contains("静音") && room.ConfirmedOutput==null,"E04 simulated mute prevents confirmation");
            File.Delete("muted");
            mode.SelectedIndex=2;Click(action);await Until(()=>!room.Testing);
            Check(room.ConfirmedOutput==null,"E04 wait for teacher");
            Click(action);Check(room.Output=="speaker","E04 explicit direction confirmation");
            room.Refresh(true);
            Check(!room.Ready && room.Output==null && !room.Fresh(picked),"E04 revoke on change before rescan");
            await Until(()=>room.Inventory!=null);
            Check(room.Output==null && !room.Apply(picked,null,null,false),"E04 no automatic replay or stale apply");
            var savedPorts=room.Inventory.Ports.ToArray();
            room.Inventory.Ports.Clear();
            mode.SelectedIndex=0;
            Check(!action.IsEnabled && m.Items.Count==0 && result.Text.Contains("没有可选"),"E03 no sound device");
            Snap(w,"none");
            room.Inventory.Ports.AddRange(savedPorts);
            var commands=new[]{"USB · 123456789ABC","USB · CBD123456789"};
            Check(room.Selection(commands,null)==null,"E02 two WinMM inputs require a choice");
            room.CommandKey=RoomPort.Input(room.Generation,null,commands[1]).Key;
            Check(room.Selection(commands.Reverse().ToArray(),null)==commands[1] &&
                room.Selection(new[]{commands[0]},null)==null,"E02 retained command port or explicit reselection");
            mode.SelectedIndex=2;mode.SelectedIndex=0;
            use="实录正在收音";await Task.Delay(750);
            Check(!action.IsEnabled && !mode.IsEnabled && result.Text==use,"E03 no competing recorder");
            Snap(w,"recording");use="";await Task.Delay(750);
            w.Width=325;w.Height=396;mode.SelectedIndex=0;
            var p=room.Inventory.Of("DirectShow")[0];p.Label=new string('麦',150);
            m.SelectedIndex=-1;m.SelectedIndex=0;await Task.Delay(150);Snap(w,"narrow");
            Check(action.IsVisible && action.ActualWidth>=100 && !String.IsNullOrEmpty(AutomationProperties.GetName(action)),
                "E06 accessible primary at 325x396");
            var report=room.Inventory.Summary("未检测");
            Check(!report.Contains("@device") && !report.Contains(p.Key) && !report.Contains("USB") &&
                !report.Contains("给大家"),"E01 redacted report");
            w.Close();
        }
        using(var again=new RoomSession(null)){
            Check(again.RecordKey==null && again.ConfirmedOutput==null && !again.Ready,"E01 public session expired");
        }
        using(var personal=new RoomSession("test-only")){
            personal.Start();await Until(()=>personal.Inventory!=null);
            var mic=personal.Inventory.Of("DirectShow")[0];
            mic.TestRoute=personal.Route(mic);mic.Passed=true;
            Check(personal.Apply(mic,null,null,true),"E01 save private choice");
            using(var reopened=new RoomSession("test-only")){
                Check(reopened.RecordKey==mic.Key && !reopened.Ready && reopened.Output==null,
                    "E01 private saved choice grants no permission");
            }
            string saved=File.ReadAllText(Directory.GetFiles(Path.Combine(Store.Root,"assistant"),"room-*").Single());
            Check(!saved.Contains("@device") && !saved.Contains("USB") && !saved.Contains("test-only"),
                "E01 no raw identity in local settings");
        }
        Check(RoomCheck.Set(false) && !RoomCheck.Enabled,"E07 local switch off");
        await Privacy();
        Check(RoomCheck.Set(true) && RoomCheck.Enabled,"E07 restore switch");
        var desk=new AssistantDesk("演练",null,()=>true,()=>false,null);
        desk.Show();await Task.Delay(300);
        Click(Field<Button>(desk,"shrink"));await Task.Delay(200);Snap(desk,"strip");
        Check(Field<bool>(desk,"strip") && !Field<TextBlock>(desk,"answer").IsVisible &&
            !Field<AssistantCall>(desk,"call").Active && desk.Topmost,"E06 compact no implicit activity");
        var tap=new AssistantAudioTap(0,"fixture",false,false);
        desk.SourceChanged(tap);
        Field<CheckBox>(desk,"voice").IsChecked=true;
        var call=Field<AssistantCall>(desk,"call");
        await call.Settled;
        var key=Field<Button>(desk,"hold");
        var blank=new byte[640];
        tap.Block(blank,0,640,20);
        KeyEvent(key,Key.Space,Keyboard.PreviewKeyDownEvent);
        tap.Block(blank,0,640,40);tap.Block(blank,0,640,60);
        await Task.Delay(180);
        Check(call.Ready && Field<Button>(desk,"abort").IsVisible,"E06 Space uses shared capture with visible cancel");
        Snap(desk,"strip-live");
        KeyEvent(key,Key.Escape,Keyboard.PreviewKeyDownEvent);
        KeyEvent(key,Key.Space,Keyboard.PreviewKeyUpEvent);
        Check(!call.Active && !Field<AssistantSpeaker>(desk,"speaker").Busy,"E06 Escape disarms pending release");
        Click(Field<Button>(desk,"expand"));await Task.Delay(120);
        Check(!desk.Topmost && !Field<bool>(desk,"compact") && Field<TextBlock>(desk,"answer").IsVisible,
            "E06 expanded");
        desk.Close();tap.Close();
    }
    static async Task Privacy(){
        Check(!RoomPrivacy.Allowed(false,false,true,false,true) && !RoomPrivacy.Allowed(true,true,true,false,true) &&
            !RoomPrivacy.Allowed(true,false,false,false,true) && !RoomPrivacy.Allowed(true,false,true,true,true) &&
            !RoomPrivacy.Allowed(true,false,true,false,false),"E05 rejected affinity, sharing, locked/remote, clone, move");
        var desk=new AssistantDesk("私密课次",new System.Collections.Generic.Dictionary<string,object>(),()=>true,()=>false,null);
        desk.Show();await Task.Delay(150);
        var grant=Field<CheckBox>(desk,"permit");
        Action allow=()=>{grant.IsChecked=true;grant.RaiseEvent(new RoutedEventArgs(CheckBox.ClickEvent));};
        var text=Field<TextBox>(desk,"text");
        var answer=Field<TextBlock>(desk,"answer");
        allow();Check(text.IsVisible,"E05 explicit permit");
        text.Text=answer.Text="PRIVATE";
        var tree=UIElementAutomationPeer.CreatePeerForElement(desk);
        desk.UpdateLayout();
        Check(PrivateText(tree),"E05 private marker present in positive control");
        RoomPrivacy.BeforeShare();
        desk.UpdateLayout();
        Check(!PrivateText(tree),"E05 private marker removed from WPF accessibility tree");
        Check(!text.IsVisible && text.Text=="" && answer.Text!="PRIVATE" && grant.IsChecked==false,
            "E05 synchronous purge before share, independent of rollback");
        RoomPrivacy.EndPreview();Snap(desk,"conceal");
        RoomPrivacy.LabAffinity=false;allow();
        Check(!text.IsVisible && grant.IsChecked!=true,"E05 affinity loss prevents reopen");
        var card=new DrawStudentCard();
        Check(!card.Protect(()=>false,()=>{}),"E05 student blocked before question");card.Retire();
        RoomPrivacy.LabAffinity=true;allow();
        text.Text=answer.Text="PRIVATE";
        RoomPrivacy.LabInteractive=false;await Task.Delay(950);
        Check(text.Text=="" && answer.Text!="PRIVATE" && !text.IsVisible,"E05 desktop switch clears edit and old preview");
        RoomPrivacy.LabInteractive=true;desk.Close();
    }
    [STAThread] static int Main(){
        var app=new Application{ShutdownMode=ShutdownMode.OnExplicitShutdown};
        using(var stream=typeof(RoomCheckProbe).Assembly.GetManifestResourceStream("Theme.xaml"))
            app.Resources.MergedDictionaries.Add((ResourceDictionary)XamlReader.Load(stream));
        using(var log=new StreamWriter("result.txt"){AutoFlush=true}){
            Console.SetOut(log);
            app.DispatcherUnhandledException+=(s,e)=>{Console.WriteLine(e.Exception);e.Handled=true;app.Shutdown(2);};
            app.Dispatcher.BeginInvoke(new Action(async ()=>{
                try{await Run();Console.WriteLine("PASS complete");app.Shutdown(0);}
                catch(Exception e){Console.WriteLine(e);app.Shutdown(1);}
            }));
            return app.Run();
        }
    }
}
}
