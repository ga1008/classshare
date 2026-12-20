// Reflection against the real release. Synthetic logins are allowed only on loopback.
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Markup;
using System.Windows.Media;

class ActivityProbe
{
    const BindingFlags NonPublic=BindingFlags.NonPublic|BindingFlags.Instance;
    static Window view;
    static object Field(object target,string name) {
        var prop=target.GetType().GetProperty(name,NonPublic);
        if(prop!=null)return prop.GetValue(target,null);
        return target.GetType().GetField(name,NonPublic).GetValue(target);
    }
    static Task Invoke(string name) {
        return (Task)view.GetType().GetMethod(name,NonPublic).Invoke(view,null);
    }
    static Button Find(DependencyObject parent,string tip) {
        var button=parent as Button;
        if(button!=null && Equals(button.ToolTip,tip))return button;
        for(int i=0;i<VisualTreeHelper.GetChildrenCount(parent);i++) {
            var found=Find(VisualTreeHelper.GetChild(parent,i),tip);
            if(found!=null)return found;
        }
        return null;
    }
    static async Task Wait(Func<bool> done,string stage) {
        var timeout=Stopwatch.StartNew();
        while(!done()) {
            if(timeout.Elapsed.TotalSeconds>32)throw new Exception(stage+": "+((TextBlock)Field(view,"status")).Text);
            await Task.Delay(50);
        }
    }
    static async Task Login(string id) {
        ((ComboBox)Field(view,"role")).SelectedIndex=1;
        ((TextBox)Field(view,"identifier")).Text=id;
        ((PasswordBox)Field(view,"secret")).Password="Lab-only-credential-93";
        await Invoke("Login");
        if(Field(view,"session")==null)throw new Exception("Login failed");
        view.UpdateLayout();
    }
    static async Task CheckIntervals(object live) {
        // Test only an isolated tracker, never mutate the running session's clock or queue.
        Type t=live.GetType();
        var tracker=Activator.CreateInstance(t,NonPublic,null,new object[]{Field(view,"api"),"synthetic",
            Field(view,"snapshot"),false},null);
        var queue=(System.Collections.IList)Field(tracker,"queue");
        Action<bool> tick=active=>t.GetMethod("Tick",NonPublic).Invoke(tracker,new object[]{active});
        Action<string,long> put=(name,value)=>t.GetField(name,NonPublic).SetValue(tracker,value);
        long now=(long)Field(tracker,"Now");
        tick(false);tick(true);
        if((long)Field(tracker,"start")!=-1)throw new Exception("Background presence");
        put("lastInput",now);tick(true);tick(false);
        if((long)Field(tracker,"start")!=-1)throw new Exception("Unfocused");
        put("lastInput",now-151000);tick(true);
        if((long)Field(tracker,"start")!=-1)throw new Exception("Idle");
        queue.Clear();
        put("start",now-9000);put("lastTick",now-8000);put("lastInput",now);
        tick(true);
        if(queue.Count!=1 || (long)((System.Collections.IDictionary)queue[0])["duration_ms"]!=1000)
            throw new Exception("Sleep interval");
        put("start",-1);
        ((System.Collections.IDictionary)queue[0])["at"]=now-241000;
        await (Task)t.GetMethod("Flush",NonPublic).Invoke(tracker,null);
        if(queue.Count!=0 || (int)Field(tracker,"discarded")!=1 || (int)Field(tracker,"confirmed")!=0)
            throw new Exception("Expired diagnostics");
    }
    static async Task Verify() {
        await Login("S501");
        Find(view,"加入").RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        await Wait(()=>Field(view,"activity")!=null,"join");
        object tracker=Field(view,"activity");
        await CheckIntervals(tracker);
        long initial=(long)Field(tracker,"next")-(long)Field(tracker,"origin");
        if(initial<5000 || initial>12000)throw new Exception("First jitter");
        await Wait(()=>(int)Field(tracker,"failures")==1,"lost response");
        await Wait(()=>Field(tracker,"pending")==null,"retry");
        var clock=(Stopwatch)Field(tracker,"elapsed");
        long next=(long)Field(tracker,"next")-(long)Field(tracker,"origin")-clock.ElapsedMilliseconds;
        if(next<4000 || next>120000)throw new Exception("Retry jitter");
        view.UpdateLayout();
        Find(view,"刷新").RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        await Wait(()=>!(bool)Field(view,"busy"),"manual refresh");
        await Invoke("Logout");
        if(Field(view,"activity")!=null || !(bool)Field(tracker,"retired"))throw new Exception("Retained session");
        await Login("S502");
        if(Field(view,"activity")!=null)throw new Exception("Cross-account activity");
        await Invoke("Logout");
        File.WriteAllText("ok.txt","First upload delay "+initial+" ms. Next delay "+next+" ms. Background, focus, idle, sleep, stale event, lost ACK, retry, manual refresh, logout and account switch passed.");
    }
    [STAThread]
    static int Main() {
        try {
            var app=new Application{ShutdownMode=ShutdownMode.OnExplicitShutdown};
            string origin=Environment.GetEnvironmentVariable("CE_TEST_ORIGIN");
            if(new Uri(origin).Host!="127.0.0.1")throw new Exception("Not a private lab");
            var assembly=Assembly.LoadFrom(Environment.GetEnvironmentVariable("CE_ACTIVITY_EXE"));
            using(var f=assembly.GetManifestResourceStream("Theme.xaml"))
                app.Resources.MergedDictionaries.Add((ResourceDictionary)XamlReader.Load(f));
            var client=Activator.CreateInstance(assembly.GetType("ClassEcho.ClassroomApi",true),NonPublic,null,new object[]{origin},null);
            view=(Window)Activator.CreateInstance(assembly.GetType("ClassEcho.ClassroomWindow",true),NonPublic,null,new[]{client},null);
            view.Show();
            app.Dispatcher.BeginInvoke(new Action(async ()=>{
                try {await Verify();view.Close();app.Shutdown(0);}
                catch(Exception ex){File.WriteAllText("failed.txt",ex.ToString());app.Shutdown(1);}
            }));
            return app.Run();
        } catch(Exception ex){File.WriteAllText("failed.txt",ex.ToString());return 1;}
    }
}
