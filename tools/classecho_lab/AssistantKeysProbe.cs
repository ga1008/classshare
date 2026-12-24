// Synthetic WPF events and line input only, isolated by PrivateDesktop.
using System;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Interop;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;
using NAudio.Wave;

namespace ClassEcho {
internal static class AssistantCallInput {
    internal static string Label(string name,string endpoint){return name+" · SYNTHETIC";}
    internal static string[] Devices(){return new[]{"测试输入"};}
    internal static volatile bool done;
    internal static async Task Listen(string device,Task closed,Action<byte[],int> frame){
        done=false;
        byte[] data=File.ReadAllBytes("command.pcm");
        for(int i=0;i<data.Length && !closed.IsCompleted;i+=960){
            var slice=data.Skip(i).Take(960).ToArray();
            frame(slice,slice.Length);await Task.Delay(22);
        }
        done=true;
        while(!closed.IsCompleted){frame(new byte[640],640);await Task.Delay(20);}
    }
}
internal class SampleCapture : AssistantSpeaker.IOutput {
    readonly IWaveProvider samples;
    internal static volatile byte[] Last;
    internal SampleCapture(IWaveProvider provider){samples=provider;}
    public void Start(){
        var buffer=new byte[320000];
        int n=samples.Read(buffer,0,buffer.Length);
        if(n>0)Last=buffer.Take(n).ToArray();
    }
    public bool Finished{get{return true;}}
    public void Dispose(){}
}
internal static class AssistantKeysProbe {
    static EchoApp app;
    const BindingFlags flags=BindingFlags.Instance|BindingFlags.NonPublic;
    static void Log(string line){File.AppendAllText("result.txt",line+"\n");}
    static T Field<T>(object target,string name){return (T)target.GetType().GetField(name,flags).GetValue(target);}
    static void Click(Button b){
        Check(b.IsEnabled,"unexpected disabled "+b.ToolTip);
        b.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
    }
    static void Check(bool ok,string name){if(!ok)throw new Exception(name);}
    static async Task Wait(Func<bool> check,string tag){
        for(int i=0;i<500 && !check();i++)await Task.Delay(24);
        Check(check(),tag);
    }
    static void Shot(Window w,string file){
        w.UpdateLayout();
        var view=(FrameworkElement)w.Content;
        var bmp=new RenderTargetBitmap((int)Math.Ceiling(view.ActualWidth),(int)Math.Ceiling(view.ActualHeight),96,96,PixelFormats.Pbgra32);
        bmp.Render(view);
        var png=new PngBitmapEncoder();
        png.Frames.Add(BitmapFrame.Create(bmp));
        using(var stream=File.Create(file+".png"))png.Save(stream);
    }
    static bool KeyDown(Window w,Key key){
        var e=new KeyEventArgs(Keyboard.PrimaryDevice,PresentationSource.FromVisual(w),Environment.TickCount,key);
        e.RoutedEvent=Keyboard.PreviewKeyDownEvent;w.RaiseEvent(e);return e.Handled;
    }
    static void Active(Window w){
        w.Activate();
        if(!w.IsActive)SendMessage(new WindowInteropHelper(w).Handle,6,new IntPtr(1),IntPtr.Zero);
        Check(w.IsActive,"private focus");
    }
    static void Fail(Exception ex){
        Log(ex.ToString());app.Shutdown(1);
    }
    [DllImport("kernel32")] static extern uint GetCurrentThreadId();
    [DllImport("user32")] static extern IntPtr GetThreadDesktop(uint id);
    [DllImport("user32",CharSet=CharSet.Unicode)]
    static extern bool GetUserObjectInformation(IntPtr obj,int index,StringBuilder text,int size,out int needed);
    [DllImport("user32")] static extern IntPtr SendMessage(IntPtr owner,uint message,IntPtr w,IntPtr l);
    static async Task Exercise(AssistantTrial trial,Key start,Key end,AssistantOptions opt){
        Active(trial);
        var call=Field<AssistantCall>(trial,"call");
        var status=Field<TextBlock>(trial,"status");
        await Wait(()=>call.Device!=null,"no trial device");
        await call.Settled;
        SampleCapture.Last=null;AssistantCallInput.done=false;
        Check(KeyDown(trial,start) && call.Listening,"start "+status.Text);
        Check(KeyDown(trial,start) && call.Listening,"bounce / wrong edge");
        await Wait(()=>call.Ready,"no input");
        Shot(trial,"listening");
        await Wait(()=>AssistantCallInput.done,"capture");
        Check(KeyDown(trial,end),"end");
        await Wait(()=>!call.Active,"recognition");
        await Task.Delay(100);
        var answer=Field<TextBlock>(trial,"answer").Text;
        string transcript=Field<TextBlock>(trial,"transcript").Text;
        Log(start+"/"+end+" "+transcript+" "+answer+" "+status.Text);
        Check(answer.Contains("10 秒"),"expected countdown "+status.Text);
        await Wait(()=>SampleCapture.Last!=null,"empty voice response");
        var configured=Field<AssistantOptions>(trial,"options");
        Check(configured.Voice==opt.Voice && configured.Speed==opt.Speed && configured.English==opt.English,"trial settings");
        Check(SampleCapture.Last.Length>1000 && SampleCapture.Last.Any(b=>b!=0),"silent response");
        Shot(trial,"reply");
        trial.Close();await Task.Delay(50);
        Check(!call.Active && Field<TextBlock>(trial,"transcript").Text=="" && Field<TextBlock>(trial,"answer").Text=="","trial cleanup");
    }
    // Exercise the native WPF confirmation dialog using only this test thread.
    delegate bool EachWindow(IntPtr window,IntPtr state);
    [DllImport("user32")] static extern bool EnumThreadWindows(uint thread,EachWindow check,IntPtr data);
    [DllImport("user32")] static extern IntPtr GetWindow(IntPtr hwnd,uint command);
    [DllImport("user32",CharSet=CharSet.Unicode)] static extern int GetClassName(IntPtr hwnd,StringBuilder name,int capacity);
    [DllImport("user32")] static extern bool PostMessage(IntPtr hwnd,int message,IntPtr wp,IntPtr lp);
    static void ConfirmClose(Window host,int choice){
        var id=GetCurrentThreadId();
        var owner=new WindowInteropHelper(host).Handle;
        bool sent=false;
        using(var poll=new System.Threading.Timer(_=>{
            EnumThreadWindows(id,(h,p)=>{
                var cls=new StringBuilder(64);
                if(GetWindow(h,4)==owner && GetClassName(h,cls,64)>0 && cls.ToString()=="#32770"){
                    sent=PostMessage(h,0x111,new IntPtr(choice),IntPtr.Zero);return false;
                }
                return true;
            },IntPtr.Zero);
        },null,40,50)){
            host.Close();
        }
        Check(sent,"missing native confirmation");
    }
    static async Task Run(Window root){
        var name=new StringBuilder(128);int bytes;
        Check(GetUserObjectInformation(GetThreadDesktop(GetCurrentThreadId()),2,name,name.Capacity*2,out bytes)
            && name.ToString().StartsWith("ClassEchoTest",StringComparison.Ordinal),"test desktop only");
        var prefs=AssistantPreferences.ForTeacher("A",true);
        Check(prefs.Read().Start==112 && prefs.Read().End==112,"first install");
        var dialog=new AssistantKeySettings(root,prefs,()=>true,()=>true);
        dialog.Show();await Task.Delay(140);Active(dialog);
        var panel=Field<AssistantOptionsPanel>(dialog,"panel");
        var edits=Field<Button[]>(panel,"edits");
        var draft=Field<AssistantOptions>(panel,"draft");
        var notes=Field<TextBlock[]>(panel,"notes");
        Shot(dialog,"shortcut");
        Click(edits[0]);
        Check(panel.Waiting && !panel.Ready,"capture mode");
        Shot(dialog,"capture");
        Click(edits[0]);Check(!panel.Waiting && draft.Start==112,"cancel");
        Check(AssistantKeys.AppCommand(new IntPtr(10<<16))==175 && AssistantKeys.AppCommand(new IntPtr(9<<16))==174
            && AssistantKeys.AppCommand(new IntPtr(30<<16))==0,"media dispatch");
        foreach(var key in new[]{Key.A,Key.D7,Key.F1,Key.Escape,Key.VolumeUp,Key.Down,Key.F12}){
            Click(edits[0]);
            Check(KeyDown(dialog,key) && draft.Start==KeyInterop.VirtualKeyFromKey(key),"arbitrary key "+key);
        }
        Check(notes[0].Text.StartsWith("冲突"),"F12 is reserved");
        Click(edits[0]);
        Check(KeyDown(dialog,Key.LeftCtrl) && panel.Waiting,"modifier down");
        var released=new KeyEventArgs(Keyboard.PrimaryDevice,PresentationSource.FromVisual(dialog),Environment.TickCount,Key.LeftCtrl);
        released.RoutedEvent=Keyboard.PreviewKeyUpEvent;dialog.RaiseEvent(released);
        Check(released.Handled && draft.Start==162 && !panel.Waiting,"standalone modifier");
        Click(edits[0]);
        Check(KeyDown(dialog,Key.PageDown) && draft.Start==34 && notes[0].Text.StartsWith("冲突"),"page warning");
        dialog.Width=345;dialog.Height=344;await Task.Delay(80);Shot(dialog,"narrow");
        Click(edits[0]);
        Check(KeyDown(dialog,Key.F8) && draft.Start==119 && notes[0].Text=="可用","start binding");
        Click(edits[1]);
        Check(KeyDown(dialog,Key.F9) && draft.End==120,"end binding");
        var voice=Field<ComboBox>(panel,"voice");
        var speed=Field<ComboBox>(panel,"speed");
        var language=Field<ComboBox>(panel,"language");
        Check(voice.Items.Count==8 && speed.Items.Count==16,"voices and rates");
        voice.SelectedIndex=2;voice.SelectedIndex=3;
        await Wait(()=>panel.Ready,"offline import");
        Check(draft.Voice=="river" && NeuralVoice.Available("river"),"extra pack");
        await Task.Delay(250);
        Check(draft.Voice=="river","late voice completion");
        voice.SelectedIndex=1;speed.SelectedIndex=10;language.SelectedIndex=1;
        await Wait(()=>panel.Ready,"voice loaded");
        Check(panel.Ready && draft.Voice=="pine" && draft.Speed==125 && draft.English,"draft");
        dialog.Width=488;dialog.Height=538;await Task.Delay(90);
        Shot(dialog,"custom");
        if(NeuralVoice.Available("pine")){
            Click(Field<Button>(panel,"preview"));
            await Wait(()=>SampleCapture.Last!=null,"preview");
            Check(SampleCapture.Last.SequenceEqual(AssistantSynthesis.Render("pine","en","Preview",null,125)),"wrong preview");
            Log("preview PCM matched pine English 125%");
        }
        Check(panel.Save(),"persist");
        var read=AssistantPreferences.ForTeacher("A",true).Read();
        Check(read.Start==119 && read.End==120 && read.Speed==125 && read.Voice=="pine" && read.English,"reload");
        Check(AssistantPreferences.ForTeacher("B",true).Read().Start==112 && AssistantPreferences.Personal.Read().Start==112,"shared users");
        read.Speed=200;Check(!prefs.Save(read) && prefs.Read().Speed==125,"invalid prefs");
        var run=new TaskCompletionSource<bool>();
        var task=dialog.Dispatcher.BeginInvoke(new Action(async delegate{
            try{
                var trial=Field<AssistantTrial>(panel,"trial");
                Check(trial!=null && trial.Owner==dialog,"dialog owner");
                await Exercise(trial,Key.F8,Key.F9,draft);
                run.SetResult(true);
            }catch(Exception ex){Fail(ex);}
        }));
        Click(Field<Button>(panel,"test"));
        await run.Task;await task.Task;
        Check(dialog.IsVisible && root.IsVisible,"owner died");
        Active(dialog);Click(edits[0]);
        ConfirmClose(dialog,7);Check(dialog.IsVisible && panel.Waiting,"declined reset");
        ConfirmClose(dialog,6);
        Check(!dialog.IsVisible && prefs.Read().Start==112 && prefs.Read().End==120,"reset exactly one pending key");
        Log("close without input: No stays open, Yes restores only pending key");
        var dismissed=new AssistantKeySettings(root,prefs,()=>true,()=>false);
        dismissed.Show();await Task.Delay(60);
        var hidden=Field<AssistantOptionsPanel>(dismissed,"panel");
        Click(Field<Button[]>(hidden,"edits")[1]);
        dismissed.Hide();await Task.Delay(120);
        Check(!dismissed.IsLoaded && prefs.Read().End==120,"lock/hide asked or saved");
        Log("hide during binding: dismissed without changing stored keys");
        var def=new AssistantTrial(root,new AssistantOptions(),()=>true);
        def.Show();await Task.Delay(80);
        await Exercise(def,Key.F1,Key.F1,new AssistantOptions());
        var desk=new AssistantDesk("演练",null,()=>true,()=>false,null){Owner=root};
        desk.Show();await Task.Delay(150);Active(desk);
        Check(!KeyDown(desk,Key.A),"ordinary key swallowed");
        AssistantCallInput.done=false;
        var live=Field<AssistantCall>(desk,"call");
        Check(KeyDown(desk,Key.F1) && live.Listening,"live F1 first press");
        await Wait(()=>AssistantCallInput.done,"live fixture");
        Check(KeyDown(desk,Key.F1) && !live.Listening,"F1 end");
        await Wait(()=>!live.Active,"live ASR");
        Check(Field<long>(desk,"due")>AssistantAudioTap.Now,"live timer "+Field<TextBlock>(desk,"state").Text);
        Log("Live F1 to ASR to actual local countdown");
        await Task.Delay(300);
        var custom=new AssistantOptions{Start=65,End=66};
        Check(desk.Preferences.Save(custom),"live rebind");
        var editor=Field<TextBox>(desk,"text");
        editor.Focus();Keyboard.Focus(editor);
        Check(!KeyDown(desk,Key.A) && !live.Active,"typing started a call");
        Field<Button>(desk,"hold").Focus();
        Check(KeyDown(desk,Key.A) && live.Listening,"live A starts");
        Check(KeyDown(desk,Key.A) && live.Listening,"live A does not end");
        Check(desk.Preferences.Save(new AssistantOptions()),"restore default");
        Check(!live.Active,"rebind must discard the active call");
        await live.Settled;await Task.Delay(320);
        Check(KeyDown(desk,Key.F1) && live.Listening,"default restored");
        await Task.Delay(110);desk.Hide();await Task.Delay(150);
        Check(!Field<AssistantCall>(desk,"call").Active && desk.Content==null,"live hide");
        Check(app.Windows.Count==1 && root.IsVisible,"orphaned window");
        app.Cfg=Store.Load();
        var settings=(SettingsDialog)Activator.CreateInstance(typeof(SettingsDialog),flags,null,new object[]{app},null);
        settings.Owner=root;settings.Show();
        await Task.Delay(180);
        Shot(settings,"settings");
        var pick=Field<Action<bool>>(settings,"selectPage");
        pick(true);await Task.Delay(120);
        Shot(settings,"settings-keys");
        var general=Field<AssistantOptionsPanel>(settings,"assistant");
        Check(general.IsVisible && general.Ready,"settings shortcuts");
        Click(Field<Button[]>(general,"edits")[1]);
        Click(Field<Button[]>(general,"edits")[1]);
        pick(false);await Task.Delay(100);
        Check(!general.IsVisible,"return to audio settings");
        settings.Close();await Task.Delay(100);
        Check(!new AssistantOptions{Start=-1}.Valid() && !new AssistantOptions{Speed=99}.Valid()
            && !new AssistantOptions{Voice="../../other"}.Valid(),"bad preferences");
        var library=new Library(app){Owner=root};
        app.Library=library;
        library.Show();await Task.Delay(150);Active(library);
        var viewTask=library.Dispatcher.BeginInvoke(new Action(async delegate{
            try{
                var assist=app.Windows.OfType<AssistantTrial>().Single();
                Active(assist);
                await Wait(()=>Field<AssistantCall>(assist,"call").Listening,"first F1");
                assist.Close();
            }catch(Exception ex){Fail(ex);}
        }));
        Check(KeyDown(library,Key.F1),"library F1");
        await viewTask.Task;await Task.Delay(120);
        Check(library.IsVisible && !app.Windows.OfType<AssistantTrial>().Any(),"library returned");
        library.Close();Log("PASS shortcut tests");
    }
    [STAThread] static int Main(string[] args){
        if(AssistantSynthesis.WorkerRequest(args))return AssistantSynthesis.Worker();
        app=new EchoApp{ShutdownMode=ShutdownMode.OnExplicitShutdown};
        using(var input=typeof(EchoApp).Assembly.GetManifestResourceStream("Theme.xaml"))
            app.Resources.MergedDictionaries.Add((ResourceDictionary)XamlReader.Load(input));
        app.DispatcherUnhandledException+=(s,e)=>{e.Handled=true;Fail(e.Exception);};
        var root=new Window{Width=470,Height=400};
        root.Loaded+=async delegate{
            try{await Run(root);app.Shutdown(0);}catch(Exception ex){Fail(ex);}
        };
        return app.Run(root);
    }
}
}
