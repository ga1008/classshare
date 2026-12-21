using System;
using System.Collections.Generic;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.IO;
using System.Reflection;
using System.Threading.Tasks;
using Json=System.Collections.Generic.Dictionary<string,object>;

namespace ClassEcho {
internal partial class ClassroomProbe {
    static ClassroomWindow view;
    static T Read<T>(string field) {
        const BindingFlags flags=BindingFlags.NonPublic|BindingFlags.Instance;
        var prop=typeof(ClassroomWindow).GetProperty(field,flags);
        return (T)(prop!=null?prop.GetValue(view,null):typeof(ClassroomWindow).GetField(field,flags).GetValue(view));
    }
    static Task Invoke(string name) {
        return (Task)typeof(ClassroomWindow).GetMethod(name,BindingFlags.NonPublic|BindingFlags.Instance).Invoke(view,null);
    }
    static void Save(string path) {
        Render(view,path);
    }
    static Button FindButton(DependencyObject parent,string tip) {
        var b=parent as Button;
        if(b!=null && (string)b.ToolTip==tip)return b;
        for(int i=0;i<VisualTreeHelper.GetChildrenCount(parent);i++){
            var found=FindButton(VisualTreeHelper.GetChild(parent,i),tip);
            if(found!=null)return found;
        }
        return null;
    }
    static void Render(Window view,string path) {
        view.UpdateLayout();
        var image=new RenderTargetBitmap((int)view.ActualWidth,(int)view.ActualHeight,96,96,PixelFormats.Pbgra32);
        image.Render(view);
        var writer=new PngBitmapEncoder();
        writer.Frames.Add(BitmapFrame.Create(image));
        using (var file=File.Create(path+".png")) writer.Save(file);
    }
    static string Id() { return Guid.NewGuid().ToString("N"); }
    static long Due() { return (long)(DateTime.UtcNow-new DateTime(1970,1,1)).TotalSeconds+90; }
    [STAThread]
    static int Main() {
#if PHASE_C
        if(Environment.GetEnvironmentVariable("CE_LAB_CRASH")=="1")return CrashFixture();
#endif
        var app=new Application {ShutdownMode=ShutdownMode.OnExplicitShutdown};
        using(var f=typeof(ClassroomProbe).Assembly.GetManifestResourceStream("Theme.xaml"))
            app.Resources.MergedDictionaries.Add((ResourceDictionary)XamlReader.Load(f));
        var api=new ClassroomApi(Environment.GetEnvironmentVariable("CE_TEST_ORIGIN"));
        view=new ClassroomWindow(api);
        view.Show();
        app.Dispatcher.BeginInvoke(new Action(async ()=>{
            try {
                Save("login");
                await Invoke("Scan");
                if (Read<Json>("proof")==null) throw new Exception("No challenge");
                await Invoke("Logout");
                Read<TextBox>("identifier").Text="t1@example.invalid";
                Read<PasswordBox>("secret").Password="Lab-only-credential-93";
                typeof(ClassroomWindow).GetField("day",BindingFlags.NonPublic|BindingFlags.Instance).SetValue(view,new DateTime(2026,12,14));
                await Invoke("Login");
                Save("catalog");
#if PHASE_C
                TestPractice();
#endif
#if INSTANT_LAB
                await Instant(api);
#elif COMPANION_LAB
                await VerifyLocator();
#else
                var teacher=(string)Read<Json>("session")["token"];
                var run=await api.Call("classroom-runs",new { command_id=Id(), offering=11,lesson=51,deadline=Due() },teacher);
                string rid=(string)run["run_id"];
                var studentLogin=await api.Call("device-login/password",new {
                    label="Student",role="student",identifier="n1",password="Lab-only-credential-93"});
                var student=(string)studentLogin["token"];
                string path="runs/"+rid;
                await api.Call(path+"/join",new {command_id=Id(),epoch=1,version=1,deadline=Due()},student);
                var again=await api.Call("lessons?day=2026-12-14",null,teacher);
                Json entry=(Json)((System.Collections.IList)again["items"])[0];
                await (Task)typeof(ClassroomWindow).GetMethod("Enter",BindingFlags.NonPublic|BindingFlags.Instance|BindingFlags.DeclaredOnly)
                    .Invoke(view,new object[]{entry,"计算机网络 · 测试班 · 第 1 次",true});
                if ((int)Read<Json>("snapshot")["members"]!=1) throw new Exception("Membership");
                Save("host");
                var launch=FindButton(view,"课堂实录");
                if(launch==null)throw new Exception("Missing studio entry");
                launch.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                var studio=Read<ClassroomStudio>("studio");
                if(studio==null || !studio.IsVisible || !view.IsEnabled)throw new Exception("Modal classroom");
                studio.UpdateLayout();
                if(FindButton(studio,"打开平台归档")!=null)throw new Exception("Shared PC archive");
                await Invoke("RefreshRun");
                view.UpdateLayout();
                FindButton(view,"课堂实录").RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                if(studio!=Read<ClassroomStudio>("studio"))throw new Exception("Duplicate studio");
                studio.Close();
                if(Read<ClassroomStudio>("studio")!=null)throw new Exception("Stale studio");
#if PHASE_DRAW
                var pupil=await DrawTrial(api,studentLogin,entry);
#endif
#if PHASE_D
                await LanTest(api,path,teacher,student);
#else
#if PHASE_C
                await AssistantTest(api,rid);
                await Evidence(api,rid);
#endif
                await api.Call(path+"/policy",new {command_id=Id(),epoch=1,version=1,deadline=Due(),
                    capabilities=new[]{"poll"},seconds=60},teacher,"PATCH");
                var learner=await api.Call(path,null,student);
                if ((string)((System.Collections.IList)learner["capabilities"])[0]!="poll") throw new Exception("Policy");
                await api.Call(path+"/end",new { command_id=Id(),epoch=1,version=2,deadline=Due() },teacher);
                try { await api.Call(path,null,student); throw new Exception("Late access"); }
                catch (ClassroomError e) { if (e.Status!=401 && e.Status!=410) throw; }
#if PHASE_DRAW
                pupil.Close();
#endif
                File.WriteAllText("ok.txt","QR render + cancel, WPF login, lesson, 2 accounts, policy, end, student blocked");
#endif
#endif
                typeof(ClassroomWindow).GetMethod("Forget",BindingFlags.NonPublic|BindingFlags.Instance).Invoke(view,null);
                view.Close();
                app.Shutdown(0);
            } catch(Exception err) {
                File.WriteAllText("failed.txt",err.ToString());
                Environment.Exit(1);
            }
        }));
        return app.Run();
    }
}
}
