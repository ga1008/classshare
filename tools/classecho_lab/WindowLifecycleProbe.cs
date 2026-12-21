// Runs only on the private desktop created by tests/PrivateDesktop.cs.
// Use the actual WPF children and native close messages. Never send global input.
using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Interop;
using System.Windows.Markup;
using System.Windows.Threading;

namespace ClassEcho {
internal static class WindowLifecycleProbe {
    [DllImport("kernel32")] static extern uint GetCurrentThreadId();
    [DllImport("user32")] static extern IntPtr GetThreadDesktop(uint id);
    [DllImport("user32",CharSet=CharSet.Unicode)]
    static extern bool GetUserObjectInformation(IntPtr obj,int index,StringBuilder text,int size,out int needed);
    [DllImport("user32",CharSet=CharSet.Unicode)]
    static extern IntPtr SendMessage(IntPtr hwnd,uint msg,IntPtr w,IntPtr l);
    static EchoApp app;
    static bool failed;
    static int cycles,tapsOnHost;
    static void Check(bool condition,string what){
        if(!condition)throw new Exception(what);
    }
    static void Fail(Exception ex){
        if(failed)return;
        failed=true;
        File.AppendAllText("window-state.txt",ex.GetType().Name+"\n"+ex.StackTrace+"\n"+ex.Message+"\n");
        app.Shutdown(1);
    }
    static Window Child(string kind){
        switch(kind){
            case "assistant":return new AssistantDesk("示例",null,()=>true,()=>false,null);
            case "draw":return new DrawTeacherWindow(new DrawTicket("fixture"),
                value=>{throw new Exception("unexpected draw request");},()=>true,()=>false);
            case "card":
                var card=new DrawStudentCard();
                card.Prepare("示例问题",3500,false);
                card.Response=reply=>{throw new Exception("unexpected response");};
                return card;
            default:throw new ArgumentException();
        }
    }
    static void Retire(Window child){
        if(child is AssistantDesk)((AssistantDesk)child).Retire();
        else if(child is DrawTeacherWindow)((DrawTeacherWindow)child).Retire();
        else ((DrawStudentCard)child).Retire();
    }
    static void NativeClose(Window window,bool titlebar){
        var hwnd=new WindowInteropHelper(window).Handle;
        Check(hwnd!=IntPtr.Zero,"missing test window");
        SendMessage(hwnd,titlebar?0x112U:0x10U,new IntPtr(titlebar?0xf060:0),IntPtr.Zero);
    }
    static async Task Cycle(Window root,string kind,string action){
        var owner=new Window{Owner=root,Width=340,Height=180,Title="测例"};
        owner.Show();
        var child=Child(kind);
        if(kind!="card" || action=="owner")child.Owner=owner;
        int closed=0;
        child.Closed+=delegate{closed++;};
        child.Show();
        if(action!="early"){
            await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
            Check(child.IsVisible && child.IsLoaded && child.Content!=null,"startup");
            // A secondary popup clicked while the teacher is using the desk must
            // not dismiss the desk, the classroom owner, or the application.
            var button=new Button{Content="完成"};
            var pop=new Window{Content=button,Owner=child,Width=160,Height=112};
            int taps=0;
            button.Click+=delegate{taps++;pop.Close();};
            pop.Show();pop.Activate();
            await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
            button.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
            // The private desktop deliberately has no interactive foreground.
            child.Activate();
            Check(taps==1 && !pop.IsVisible && child.IsVisible && child.Content!=null &&
                owner.IsVisible && root.IsVisible,"child popup click");
        }
        switch(action){
            case "titlebar":NativeClose(child,true);break;
            case "message":NativeClose(child,false);break;
            case "owner":owner.Close();break;
            case "retire":Retire(child);Retire(child);break;
            case "cancel":
                bool cancel=true;
                child.Closing+=(s,e)=>{if(cancel)e.Cancel=true;};
                NativeClose(child,true);
                Check(closed==0 && child.Content!=null && child.IsVisible,"cancelled close purged state");
                cancel=false;
                child.Hide();
                break;
            default:child.Hide();break;
        }
        Check(child.Content==null,"secret remained after close / hide");
        await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
        Check(closed==1 && !child.IsVisible,"child close count "+closed);
        if(child is DrawStudentCard){
            var card=(DrawStudentCard)child;
            Check(card.Question.Text=="" && card.Response==null && card.Rendered==null,"card data");
        }
        Check(root.IsVisible && !app.Dispatcher.HasShutdownStarted && !app.Quitting,"application exited");
        var hostButton=(Button)root.Content;
        Check(hostButton.IsVisible && hostButton.IsEnabled,"host disabled");
        hostButton.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        Check(tapsOnHost==cycles+1,"host no longer processes clicks");
        if(action!="owner"){
            Check(owner.IsVisible,"owner exited");
            owner.Close();
        }
        await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
        Check(app.Windows.Count==1,"orphaned window count "+app.Windows.Count);
        cycles++;
    }
    static async Task Run(Window root){
        var name=new StringBuilder(128);
        int needed;
        Check(GetUserObjectInformation(GetThreadDesktop(GetCurrentThreadId()),2,name,name.Capacity*2,out needed)
           && name.ToString().StartsWith("ClassEchoTest",StringComparison.Ordinal),"private desktop required");
        foreach(string kind in new[]{"assistant","draw","card"}){
            foreach(string action in new[]{"titlebar","message","hide","retire","owner","early","cancel"}){
                File.AppendAllText("window-state.txt",kind+" "+action+"\n");
                await Cycle(root,kind,action);
            }
        }
        Check(cycles==21,"coverage");
        foreach(string action in new[]{"titlebar","hide","owner"}){
            bool locking=action=="hide" && Environment.GetEnvironmentVariable("CLASSECHO_TEST_LOCK")=="1";
            if(locking)Environment.SetEnvironmentVariable("CLASSECHO_VOICE_CHILD",null);
            var parent=action=="owner"?new Window{Owner=root,Width=320,Height=220}:null;
            if(parent!=null)parent.Show();
            var trial=new AssistantTrial(parent??root,new AssistantOptions(),()=>true);
            int closed=0;
            trial.Closed+=delegate{closed++;};
            trial.Show();
            await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
            var sample=(TextBlock)typeof(AssistantTrial).GetField("transcript",
                System.Reflection.BindingFlags.Instance|System.Reflection.BindingFlags.NonPublic).GetValue(trial);
            sample.Text="合成试用";
            Process worker=null;
            if(locking){
                var wait=Stopwatch.StartNew();
                while(!AssistantSynthesis.Ready("jade") && wait.ElapsedMilliseconds<14000)await Task.Delay(30);
                Check(AssistantSynthesis.Ready("jade"),"trial never warmed");
                worker=Process.GetProcessById(Int32.Parse(File.ReadAllText("lock-child.pid")));
            }
            if(parent!=null)parent.Close();
            else if(action=="hide")trial.Hide();
            else NativeClose(trial,true);
            await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
            Check(closed==1 && sample.Text=="" && root.IsVisible && app.Windows.Count==1,"trial "+action);
            if(locking){
                using(worker)Check(!AssistantSynthesis.Ready("jade") && worker.WaitForExit(3000),"trial worker survived hide");
                Environment.SetEnvironmentVariable("CLASSECHO_VOICE_CHILD","1");
                File.AppendAllText("window-state.txt","lock: private trial cleared and native worker exited\n");
            }
            File.AppendAllText("window-state.txt","trial "+action+"\n");
        }
        File.AppendAllText("window-state.txt","PASS 24 child lifecycles; no orphaned windows, automatic exits or residual private content\n");
    }
    [STAThread]
    static int Main(string[] args){
        if(AssistantSynthesis.WorkerRequest(args)){
            File.WriteAllText("lock-child.pid",Process.GetCurrentProcess().Id.ToString());
            return AssistantSynthesis.Worker();
        }
        app=new EchoApp{ShutdownMode=ShutdownMode.OnExplicitShutdown};
        using(var input=typeof(EchoApp).Assembly.GetManifestResourceStream("Theme.xaml"))
            app.Resources.MergedDictionaries.Add((ResourceDictionary)XamlReader.Load(input));
        app.DispatcherUnhandledException+=(s,e)=>{e.Handled=true;Fail(e.Exception);};
        var root=new Window{Width=420,Height=260,Title="隔离宿主"};
        var action=new Button{Content="继续使用"};
        action.Click+=delegate{tapsOnHost++;};
        root.Content=action;
        root.Loaded+=async delegate{
            try{await Run(root);app.Shutdown(0);}
            catch(Exception error){Fail(error);}
        };
        return app.Run(root);
    }
}
}
