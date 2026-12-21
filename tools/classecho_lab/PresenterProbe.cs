using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Interop;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using Map=System.Collections.Generic.Dictionary<System.IntPtr,string>;

namespace ClassEcho {
// Never inject keys. Exercise the native enumerator once, then feed only
// synthetic endpoints and press boundaries directly to the test window.
internal static class PresenterProbe
{
    static readonly IntPtr Pen=new IntPtr(901),Keyboard=new IntPtr(902);
    static readonly IntPtr Media=new IntPtr(903),OtherMedia=new IntPtr(904);
    const ushort Louder=0xe9,Quieter=0xea;
    static readonly Map Pair=new Map{{Pen,"F001:0001"},{Keyboard,"F001:0001"}};
    const BindingFlags Instance=BindingFlags.NonPublic|BindingFlags.Instance;

    static void Require(bool condition,string reason){
        if(!condition)throw new Exception(reason);
    }
    static T Field<T>(PresenterDialog view,string name){
        return (T)typeof(PresenterDialog).GetField(name,Instance).GetValue(view);
    }
    static IEnumerable<T> Controls<T>(DependencyObject root) where T:DependencyObject {
        if(root is T)yield return (T)root;
        for(int i=0;i<VisualTreeHelper.GetChildrenCount(root);i++)
            foreach(var child in Controls<T>(VisualTreeHelper.GetChild(root,i)))yield return child;
    }
    static void Save(Window window,string name){
        window.UpdateLayout();
        var area=(FrameworkElement)window.Content;
        int width=(int)Math.Ceiling(area.ActualWidth),height=(int)Math.Ceiling(area.ActualHeight);
        Require(width>100 && height>20,"Invalid layout "+name);
        foreach(var b in Controls<Button>(area).Where(x=>x.IsVisible)){
            if(window is AssistantDesk && !AutomationProperties.GetName(b).Contains("翻页笔"))continue;
            Require(b.Focusable && !String.IsNullOrEmpty(AutomationProperties.GetName(b)),"Missing accessible button "+name);
            var bounds=b.TransformToAncestor(area).TransformBounds(new Rect(b.RenderSize));
            Require(bounds.Left>=-1 && bounds.Right<=width+1,"Horizontal clipping "+name);
            Require(ToolTipService.GetInitialShowDelay(b)==500,"Tooltip timing "+name);
        }
        if(window is PresenterDialog)
            foreach(var scroll in Controls<ScrollViewer>(area))
                Require(scroll.ScrollableWidth<1,"Horizontal scroll "+name);
        var bmp=new RenderTargetBitmap((int)Math.Ceiling(window.ActualWidth),(int)Math.Ceiling(window.ActualHeight),
                                       96,96,PixelFormats.Pbgra32);
        bmp.Render(window);
        var encoder=new PngBitmapEncoder();
        encoder.Frames.Add(BitmapFrame.Create(bmp));
        using(var output=File.Create("presenter-"+name+".png"))encoder.Save(output);
    }
    static void Press(PresenterDialog dlg,ushort key,bool up,long time) {
        Require(dlg.Trial.Apply(Field<Map>(dlg,"devices"),Pen,key,up,time),"Unexpected rejection");
        typeof(PresenterDialog).GetMethod("Paint",Instance).Invoke(dlg,null);
    }
    static bool Listening(){
        var field=typeof(PresenterDevices).GetField("owner",BindingFlags.NonPublic|BindingFlags.Static);
        return (IntPtr)field.GetValue(null)!=IntPtr.Zero;
    }
    static void Click(Button b){
        Require(b.IsVisible && b.IsEnabled,"Unavailable control");
        b.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
    }
    static void StateTests(){
        Require(PresenterDevices.Product(@"\\?\hid#vid_aa01&pid_0abc&MI_00#x")=="AA01:0ABC","Wrong USB identity");
        foreach(string path in new[]{null,"",@"\\?\ACPI#keyboard",@"\\?\HID#VID_1234&PID_BADE0#x"})
            Require(PresenterDevices.Product(path)==null,"Unexpected USB identity");
        for(int key=0;key<256;key++){
            int expected=key==0x21||key==0x25||key==0x26?-1:key==0x22||key==0x27||key==0x28?1:0;
            Require(PresenterDevices.Direction((ushort)key)==expected,"Unexpected page key");
        }
        var t=new PresenterTrial();
        Require(!t.Apply(null,Pen,0x21,false,0) && !t.Apply(Pair,Pen,0x41,false,0) &&
                !t.Apply(Pair,Pen,0x21,true,0),"Accepted invalid input");
        Require(t.Apply(Pair,Pen,0x21,false,1),"Initial press");
        Require(!t.Apply(Pair,Pen,0x21,false,1800) && !t.Apply(Pair,Keyboard,0x21,true,1900) &&
                !t.Apply(Pair,Pen,0x22,true,1900),"Repeat, mixed device or mismatched release accepted");
        Require(t.Apply(Pair,Pen,0x21,true,2001) && t.Previous && !t.Verified && t.Longest==2000,"Hold timing");
        Require(!t.Apply(Pair,Keyboard,0x22,false,2010),"Same-model device mixed with test");
        t.Apply(Pair,Pen,0x22,false,2100);
        t.Pause();
        Require(!t.Apply(Pair,Pen,0x22,true,2200) && !t.Verified && !t.Down,"Release after pause");
        t.Apply(Pair,Pen,0x22,false,2300);
        Require(!t.Apply(Pair,Pen,0x22,true,20000) && !t.Verified && !t.Down,"Stuck press");
        Require(!t.Present(new Map{{Pen,"F001:0099"}}),"Recycled input handle");
        for(int i=0;i<50;i++){
            long down=30000+i*200;
            Require(t.Apply(Pair,Pen,0x25,false,down) && t.Apply(Pair,Pen,0x25,true,down+120),
                    "Repeated pulses from one source");
            Require(!t.Verified && t.Previous && t.Longest==2000,"Pulses merged into a long press");
        }
        Require(t.Apply(Pair,Pen,0x28,false,50000) && t.Apply(Pair,Pen,0x28,true,50120) &&
                t.Verified && t.Next && t.Longest==2000,"Direction keys");
    }
    static async Task AssistantIntegration(Application app){
        var desk=new AssistantDesk("演练",null,()=>true,()=>false,null){
            Width=320,Height=440,WindowStartupLocation=WindowStartupLocation.CenterScreen
        };
        desk.Show();
        await Task.Delay(130);
        Save(desk,"assistant");
        var button=Controls<Button>(desk).Single(b=>b.IsVisible && AutomationProperties.GetName(b).StartsWith("翻页笔 · "));
        Click(button);
        await Task.Delay(100);
        var view=app.Windows.OfType<PresenterDialog>().Single();
        Require(view.Owner==desk && view.IsVisible,"Assistant device entry");
        PresenterStatus.Open(desk);
        Require(app.Windows.OfType<PresenterDialog>().Single()==view,"Duplicate detector");
        view.Close();
        typeof(AssistantDesk).GetMethod("Compact",Instance).Invoke(desk,new object[]{true});
        await Task.Delay(110);
        Require(button.IsVisible && !Listening(),"Compact indicator");
        Save(desk,"assistant-mini");
        Click(button);
        await Task.Delay(100);
        desk.Retire();
        Require(!Listening() && !app.Windows.OfType<PresenterDialog>().Any(),"Registration outlived owner");
    }
    static void Tap(PresenterDialog view,ushort usage,long ms,int duration=110){
        view.MediaReport(Media,usage,ms);
        view.MediaReport(Media,0,ms+duration);
    }
    static void VerifiedPen(PresenterDialog view) {
        view.Reset();
        view.Replace(new Map{{Pen,"F001:0001"}});
        Press(view,0x21,false,1);
        Press(view,0x21,true,121);
        Press(view,0x22,false,301);
        Press(view,0x22,true,421);
        Require(view.Trial.Verified && !view.Binding.Running && view.Binding.Key==0,"Clean binding test");
    }
    static void PrepareKey(PresenterDialog view,ushort key) {
        view.BeginBinding(Media);
        Require(view.Binding.Learning && view.Binding.Pending==0,"Learning gate");
        Tap(view,key,1000);
        Require(view.Binding.Pending==0 && view.Binding.Key==0,"One tap bound a key");
        Tap(view,key,1900);
        Require(view.Binding.Pending==key && view.Binding.Key==0 && !view.Binding.Running,
                "Two taps must wait for confirmation");
    }
    static void BindingEdges(){
        var binding=new PresenterBinding();
        binding.Begin(Media);
        binding.Report(Media,Louder,1);
        binding.Report(Media,Louder,30);
        binding.Report(Media,0,31);
        Require(binding.First==Louder && binding.Pending==0,"Repeated media report");
        binding.Report(Media,Louder,531);
        binding.Report(Media,0,1181);
        Require(binding.Pending==Louder && binding.Key==0,"30/650 ms inclusivity or 500 ms gap");
        binding.Confirm();
        binding.Begin(Media);
        binding.Report(Media,Quieter,2000);
        binding.Report(Media,0,2100);
        binding.Report(Media,Louder,2700);
        binding.Report(Media,0,2800);
        Require(binding.Pending==0 && binding.First==0,"Mismatched keys");
        binding.Cancel();
        Require(binding.Key==Louder && !binding.Running,"Cancelled reassignment replaced a choice");
        binding.Report(Media,Louder,3000);
        binding.Report(Media,0,3100);
        binding.Report(Media,Louder,18100);
        binding.Report(Media,0,18200);
        Require(!binding.Running,"Late release restarted simulation");
    }
    static async Task BindingTests(PresenterDialog view){
        // Simulate a private paired consumer interface. No SendInput, WM_INPUT
        // injection, media keys, network calls or actual audio commands.
        BindingEdges();
        view.Reset();
        view.BeginBinding(Media);
        Require(!view.Binding.Learning,"No page validation");
        view.Replace(Pair);
        Press(view,0x21,false,1);Press(view,0x21,true,99);
        Press(view,0x22,false,201);Press(view,0x22,true,299);
        view.BeginBinding(Media);
        Require(!view.Binding.Learning && view.Binding.Key==0,"Ambiguous duplicate receiver");
        VerifiedPen(view);
        view.BeginBinding(Media);
        view.MediaReport(Media,Louder,50);
        await Task.Delay(930);
        Require(!view.Binding.Pressed && !String.IsNullOrEmpty(view.Binding.Notice),"Missing release not rejected");
        view.MediaReport(Media,0,1050);
        Require(view.Binding.First==0 && view.Binding.Pending==0,"Late release accepted");
        view.CancelBinding();
        view.BeginBinding(Media);
        Save(view,"bind-learning");
        view.MediaReport(OtherMedia,Louder,100);
        view.MediaReport(OtherMedia,0,220);
        Tap(view,Louder,1000);
        Require(view.Binding.Pending==0,"Merged different media endpoints");
        Tap(view,Louder,1500);
        Require(view.Binding.Pending==0 && view.Binding.Key==0,"Repeated pulse accepted");
        view.CancelBinding();
        Require(!view.Binding.Learning && view.Binding.Pending==0,"Cancelled draft retained");
        foreach(int invalid in new[]{29,651}){
            view.BeginBinding(Media);
            Tap(view,Louder,1000,invalid);
            Tap(view,Louder,2400,invalid);
            Require(view.Binding.Pending==0 && view.Binding.Key==0,"Invalid duration accepted");
            view.CancelBinding();
        }
        view.BeginBinding(Media);
        Tap(view,0xffff,1000);
        Tap(view,0xffff,1900);
        Require(view.Binding.Pending==0 && view.Binding.Key==0,"Unknown report bound");
        view.CancelBinding();
        PrepareKey(view,Quieter);
        Save(view,"bind-pending");
        typeof(PresenterDialog).GetMethod("Pause",Instance).Invoke(view,null);
        Require(!view.Binding.Learning && view.Binding.Pending==0 && view.Binding.Key==0,"Draft survived blur");
        VerifiedPen(view);
        PrepareKey(view,Louder);
        view.ConfirmBinding();
        Require(view.Binding.Key==Louder && view.Binding.Pending==0 && !view.Binding.Running,"Confirmation started a call");
        Save(view,"bind-confirmed");
        Tap(view,Quieter,3000);
        Require(!view.Binding.Running,"Wrong key started simulation");
        Tap(view,Louder,4000);
        Require(view.Binding.Running,"Simulation failed to start");
        Save(view,"bind-running");
        Tap(view,Louder,5000);
        Require(!view.Binding.Running,"Second tap failed to stop");
        Tap(view,Louder,6000);
        Require(view.Binding.Running,"Simulation failed to restart");
        typeof(PresenterDialog).GetMethod("Pause",Instance).Invoke(view,null);
        Require(!view.Binding.Running && view.Binding.Key==Louder,"Blur did not preserve only the confirmed key");
        VerifiedPen(view);
        PrepareKey(view,Quieter);
        view.ConfirmBinding();
        Require(view.Binding.Key==Quieter,"Volume down not bound");
        var timer=Field<System.Windows.Threading.DispatcherTimer>(view,"previewWatch");
        Require(timer.Interval==TimeSpan.FromSeconds(15),"Unexpected simulation limit");
        var elapsed=System.Diagnostics.Stopwatch.StartNew();
        Tap(view,Quieter,3000);
        Require(view.Binding.Running && timer.IsEnabled,"Volume down failed to start");
        while(elapsed.ElapsedMilliseconds<18000 && timer.IsEnabled)await Task.Delay(80);
        Require(elapsed.ElapsedMilliseconds>=14900,"Simulation expired early");
        Require(!timer.IsEnabled && !view.Binding.Running && view.Binding.Key==Quieter,"Simulation timeout "+
                timer.IsEnabled+"/"+view.Binding.Running+"/"+view.Binding.Key+"/"+view.Trial.Verified);
        timer.Interval=TimeSpan.FromSeconds(15);
        Save(view,"bind-timeout");
        view.Unbind();
        Require(view.Binding.Key==0 && !view.Binding.Running,"Unbind retained a key");
        Tap(view,Quieter,20000);
        Require(!view.Binding.Running,"Unbound key still active");
        Save(view,"bind-cleared");
        PrepareKey(view,Louder);
        view.ConfirmBinding();
        Tap(view,Louder,3000);
        view.Replace(new Map{{Keyboard,"F001:0001"}});
        Require(!view.Binding.Running && view.Binding.Key==0 && !timer.IsEnabled &&
                PresenterStatus.Label=="已断开","Detached binding stayed alive");
        VerifiedPen(view);
        PrepareKey(view,Louder);
        view.ConfirmBinding();
        view.Reset();
        Require(view.Binding.Key==0 && !view.Binding.Learning,"Retest kept a confirmed binding");
    }
    static T Control<T>(AssistantDesk desk,string name){
        return (T)typeof(AssistantDesk).GetField(name,Instance).GetValue(desk);
    }
    static async Task RemoteTrial(){
        if(!File.Exists("fixture.pcm"))return;
        var desk=new AssistantDesk("演练",null,()=>true,()=>false,null){Width=320,Height=490};
        desk.Show();desk.Activate();
        await Task.Delay(160);
        var source=new AssistantAudioTap(0,"模拟输入",false,true);
        desk.SourceChanged(source);
        Control<CheckBox>(desk,"voice").IsChecked=true;
        var call=Control<AssistantCall>(desk,"call");
        await call.Settled;
        var use=Control<CheckBox>(desk,"usePen");
        var hold=Control<Button>(desk,"hold");
        hold.Focus();
        await Task.Delay(120);
        Require(use.IsEnabled && !call.Active && use.IsChecked!=true,"Premature hardware enable");
        use.IsChecked=true;
        await Task.Delay(200);
        var remote=Control<PresenterRemote>(desk,"pen");
        Require(remote!=null,"Failed to open configured remote");
        remote.Poll();
        if(!remote.SafeForeground){
            typeof(AssistantDesk).GetMethod("PenClick",Instance).Invoke(desk,null);
            Require(!call.Active,"Inactive desktop accepted real call");
            typeof(PresenterRemote).GetField("modelFocus",Instance).SetValue(remote,true);
            remote.Poll();
        }
        Require(remote.SafeForeground,"Missing simulated foreground");
        // Supply the same parsed report sequence as the descriptor probe.
        // Only the dedicated test desktop and its dummy audio tap are used.
        Action<ushort,long> edge=(usage,ms)=>typeof(PresenterRemote).GetMethod("Report",Instance)
            .Invoke(remote,new object[]{usage,ms});
        Action<long> press=t=>{edge(Louder,t);edge(0,t+100);};
        byte[] pad=new byte[640],pcm=File.ReadAllBytes("fixture.pcm");
        source.Block(pad,0,640,20);
        press(1000);
        Require(call.Owns("presenter") && call.Listening,"First tap failed");
        source.Block(pad,0,640,40);
        Require(source.Block(pcm,0,pcm.Length,40+pcm.Length/32),"Voice sample was not protected");
        press(1200);
        Require(call.Listening,"Bounce submitted command");
        await Task.Delay(320);
        Require(call.Listening && call.Ready,"No microphone ready state");
        Save(desk,"voice-listening");
        press(2300);
        Require(!call.Listening,"Second tap failed");
        for(int round=0;round<100 && call.Active;round++)await Task.Delay(100);
        Require(!call.Active && Control<TextBlock>(desk,"detail").Text.StartsWith("听到"),"Missing ASR result");
        Save(desk,"voice-result");
        await Task.Delay(100);
        source.Block(pad,0,640,80+pcm.Length/32);
        press(3200);
        Require(call.Listening,"Second speech refused");
        edge(Quieter,4010);edge(0,4110);
        Require(!call.Active,"Foreign key submitted command");
        await Task.Delay(110);
        source.Block(pad,0,640,100+pcm.Length/32);
        press(5000);
        Require(call.Listening,"After wrong key");
        PresenterStatus.Open(desk);
        await Task.Delay(140);
        Require(!call.Active && use.IsChecked!=true && Control<PresenterRemote>(desk,"pen")==null,
                "Detector did not release armed call");
        Application.Current.Windows.OfType<PresenterDialog>().Single().Close();
        desk.Retire();source.Close();
        await call.Settled;
        File.WriteAllText("presenter-voice.txt","PASS paired HID, simulated foreground and reports, real ASR, speaker off, debounce, wrong key, reopen detector");
    }
    static async Task<string> ConnectedPath(Application app,Button badge,Map devices){
        // Resolve a real pair on this PC, then exercise the production buttons
        // with direct, in-process edges only. No OS keys or volume changes.
        foreach(var item in devices){
            var endpoint=PresenterMedia.Find(item.Key,item.Value);
            if(endpoint==IntPtr.Zero)continue;
            Click(badge);
            await Task.Delay(120);
            var view=app.Windows.OfType<PresenterDialog>().Single();
            foreach(ushort page in new ushort[]{0x21,0x22}){
                foreach(bool up in new[]{false,true})
                    Require(view.Trial.Apply(devices,item.Key,page,up,up?110:0),"Verified keyboard endpoint");
            }
            typeof(PresenterDialog).GetMethod("Paint",Instance).Invoke(view,null);
            Click(Field<Button>(view,"bind"));
            await Task.Delay(150);
            Require(view.Binding.Learning && view.Binding.Media==endpoint,"Lost media after arrival");
            Action<PresenterDialog,ushort,long> press=(d,key,t)=>{
                d.MediaReport(endpoint,key,t);d.MediaReport(endpoint,0,t+100);
            };
            press(view,Quieter,1000);
            Save(view,"paired-first");
            press(view,Quieter,2000);
            Require(view.Binding.Pending==Quieter && PresenterStatus.Label=="已验键","Premature badge");
            Click(Field<Button>(view,"confirm"));
            Require(PresenterStatus.Label=="已绑定","Uncommitted choice");
            Click(Field<Button>(view,"change"));
            press(view,Louder,2900);
            Click(Field<Button>(view,"cancel"));
            Require(view.Binding.Key==Quieter,"Abandoned change replaced selection");
            Click(Field<Button>(view,"change"));
            press(view,Louder,3900);press(view,Louder,4800);
            Click(Field<Button>(view,"confirm"));
            Require(view.Binding.Key==Louder,"Confirmed replacement");
            press(view,Louder,6100);
            Require(view.Binding.Running,"Simulation with resolved HID endpoint");
            view.Close();
            await Task.Delay(140);
            Require(!Listening() && !view.Binding.Running && PresenterStatus.Label=="已绑定","Choice after close");
            await RemoteTrial();
            Click(badge);
            await Task.Delay(170);
            view=app.Windows.OfType<PresenterDialog>().Single();
            Require(view.Binding.Key==Louder && !view.Binding.Running && view.Trial.Verified,"Reopen saved choice");
            Save(view,"paired-restored");
            Click(Field<Button>(view,"unbind"));
            Require(view.Binding.Key==0 && PresenterStatus.Label=="已验键","Unbind did not clear badge");
            view.Close();
            PresenterStatus.Clear();
            return "PASS paired hardware lookup, simulated button sequence, replace, cancel, close, reopen and unbind.";
        }
        return "SKIP no unambiguous compatible hardware pair available.";
    }
    static async Task Run(Application app) {
        StateTests();
        await AssistantIntegration(app);
        Map endpoints=PresenterDevices.Scan();
        Require(endpoints!=null && endpoints.All(x=>x.Key!=IntPtr.Zero && x.Value.Length==9),"USB enumeration");
        var host=new Window{Title="Test",Width=320,SizeToContent=SizeToContent.Height};
        var row=new StackPanel{Margin=new Thickness(12)};
        var full=PresenterStatus.Badge(host);
        var compact=PresenterStatus.Badge(host,true);
        var role=new ComboBox{ItemsSource=new[]{"教师","学生"},SelectedIndex=1};
        var gate=PresenterStatus.LoginBadge(host,role,0);
        row.Children.Add(full);row.Children.Add(compact);row.Children.Add(gate);
        host.Content=row;
        host.Show();
        await Task.Delay(100);
        Require(!Listening(),"Badge registered for input");
        Require(!gate.IsVisible,"Student detector exposed");
        role.SelectedIndex=0;
        Require(gate.IsVisible,"Teacher detector unavailable");
        role.SelectedIndex=1;
        PresenterStatus.Observe(Pair);
        Require(PresenterStatus.Label=="待试按","USB presence reported as verification");
        Save(host,"badge");
        Click(full);
        await Task.Delay(130);
        var view=app.Windows.OfType<PresenterDialog>().Single();
        view.UpdateLayout();
        Require(view.IsActive && Field<bool>(view,"ready"),"Foreground registration on private desktop");
        Save(view,"enumeration");
        view.Width=320;
        view.Replace(new Map());
        Require(PresenterStatus.Label=="未检测到","No device");
        Save(view,"empty");
        view.Replace(null);
        Require(PresenterStatus.Label=="检测失败","Enumeration failure");
        Save(view,"failure");
        view.Replace(Pair);
        Press(view,0x21,false,1);
        Press(view,0x21,true,111);
        Require(!view.Trial.Verified && view.Trial.Previous,"Partial test");
        Save(view,"previous");
        Press(view,0x22,false,201);
        Press(view,0x22,true,321);
        Require(view.Trial.Verified && view.Trial.Longest==120,"Two short presses");
        Save(view,"short");
        Press(view,0x22,false,601);
        Save(view,"held");
        Press(view,0x22,true,2601);
        Require(view.Trial.Verified && view.Trial.Longest==2000,"Expected verified two second press");
        foreach(var b in new[]{full,compact})
            Require(AutomationProperties.GetName(b).Contains("已验键"),"Missing verified name");
        Save(view,"verified");
        Save(host,"badge-verified");
        var remaining=new Map{{Keyboard,"F001:0001"}};
        // Race WM_DEVICECHANGE on the host against the dialog's next paint.
        PresenterStatus.Observe(remaining);
        typeof(PresenterDialog).GetMethod("Paint",Instance).Invoke(view,null);
        Require(PresenterStatus.Label!="已验键","Stale repaint restored detached endpoint");
        view.Replace(remaining);
        Require(!view.Trial.Verified && !view.Trial.Down && PresenterStatus.Label=="已断开","Detached receiver");
        Save(host,"badge-removed");
        Save(view,"removed");
        view.Replace(Pair);
        Require(!view.Trial.Verified && PresenterStatus.Label=="待试按","Reattached device inherited verified state");
        Press(view,0x22,false,2650);
        var watch=Field<System.Windows.Threading.DispatcherTimer>(view,"releaseWatch");
        watch.Interval=TimeSpan.FromMilliseconds(10);
        watch.Start();
        await Task.Delay(120);
        Require(!view.Trial.Down && !watch.IsEnabled && !view.Trial.Verified,"Missing release remained live");
        Require(!view.Trial.Apply(Pair,Pen,0x22,true,2780),"Late release completed a cancelled press");
        watch.Interval=TimeSpan.FromSeconds(15);
        Press(view,0x22,false,2800);
        host.Activate();
        await Task.Delay(80);
        Require(!view.IsActive && !Field<bool>(view,"ready") && !view.Trial.Down && !Listening(),"Lost focus while pressed");
        Save(view,"paused");
        view.Activate();
        await Task.Delay(80);
        view.Reset();
        Require(view.IsActive && !view.Trial.Verified && view.Trial.Id==null && view.Trial.Longest==0,"Reset");
        Save(view,"reset");
        view.Replace(Pair);
        Press(view,0x21,false,3000);
        var limit=Field<System.Windows.Threading.DispatcherTimer>(view,"expiry");
        limit.Interval=TimeSpan.FromMilliseconds(10);
        await Task.Delay(130);
        Require(!Listening() && !view.Trial.Down && !Field<bool>(view,"ready"),"Expiry left active input");
        Save(view,"expired");
        limit.Interval=TimeSpan.FromMinutes(3);
        view.Reset();
        Require(Listening() && !view.Trial.Down && !view.Trial.Verified,"Retry after expiry");
        // RegisterRawInputDevices can queue arrival messages for already
        // attached hardware. Isolate the synthetic fixture across dispatcher
        // ticks. Real enumeration and detach handling were exercised above.
        var source=HwndSource.FromHwnd(new WindowInteropHelper(view).Handle);
        HwndSourceHook isolate=delegate(IntPtr h,int msg,IntPtr w,IntPtr l,ref bool handled){
            if(msg==0xfe || msg==0xff)handled=true;
            return IntPtr.Zero;
        };
        source.AddHook(isolate);
        try{await BindingTests(view);}
        finally{source.RemoveHook(isolate);}
        PresenterStatus.Clear();
        Require(!view.IsVisible && !Field<bool>(view,"ready") && !Listening(),"Cleanup on exit");
        Click(compact);
        await Task.Delay(80);
        var reopened=app.Windows.OfType<PresenterDialog>().Single();
        Require(Field<bool>(reopened,"ready") && !reopened.Trial.Verified,"Reopen");
        reopened.Close();
        await Task.Delay(80);
        var hardware=await ConnectedPath(app,full,endpoints);
        host.Close();
        Require(!Listening(),"Registration outlived test");
        File.WriteAllText("presenter-ok.txt","PASS actual keyboard endpoints="+endpoints.Count+
            ", private desktop WPF, assistant, compact view, login role, timeout, reset, lost focus, close and reopen. "+
            "Synthetic only: same-model endpoints, 50 pulses, short presses, 2-second hold, detach, stale repaint, "+
            "two-tap media learning, confirmation, simulation, cancellation, timeout and unbind. "+
            "No hardware button events generated or validated. "+hardware);
    }
    [STAThread] static int Main(){
        var app=new Application{ShutdownMode=ShutdownMode.OnExplicitShutdown};
        using(var stream=typeof(PresenterProbe).Assembly.GetManifestResourceStream("Theme.xaml"))
            app.Resources.MergedDictionaries.Add((ResourceDictionary)System.Windows.Markup.XamlReader.Load(stream));
        app.Dispatcher.BeginInvoke(new Action(async ()=>{
            try{await Run(app);app.Shutdown(0);}
            catch(Exception ex){File.WriteAllText("presenter-failed.txt",ex.ToString());app.Shutdown(1);}
        }));
        return app.Run();
    }
}
}
