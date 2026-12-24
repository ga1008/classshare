using System;
using System.IO;
using Microsoft.Web.WebView2.Core;
using System.Linq;
using System.Runtime.InteropServices;
using System.Windows.Interop;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Web.Script.Serialization;
using Json=System.Collections.Generic.Dictionary<string,object>;

namespace ClassEcho {
internal sealed partial class ClassroomWindow {
    [DllImport("user32.dll")] static extern IntPtr GetLastActivePopup(IntPtr owner);
    [DllImport("user32.dll",CharSet=CharSet.Unicode)] static extern int GetWindowText(IntPtr h,System.Text.StringBuilder b,int size);
    [DllImport("user32.dll")] static extern bool PostMessage(IntPtr h,uint message,IntPtr param,IntPtr l);
    // Same private-desktop mechanism as the end-of-class check. Only click the
    // expected modal owned by this exact synthetic window.
    internal static async Task AnswerInTrial(Window window,string title,int answer,Func<Task> work){
        var hwnd=new WindowInteropHelper(window).Handle;
        var timer=new System.Windows.Threading.DispatcherTimer{Interval=TimeSpan.FromMilliseconds(80)};
        bool replied=false;
        timer.Tick+=(s,e)=>{
            var h=GetLastActivePopup(hwnd);var caption=new System.Text.StringBuilder(128);
            if(h!=IntPtr.Zero && h!=hwnd && GetWindowText(h,caption,128)>0 && caption.ToString()==title){
                timer.Stop();replied=PostMessage(h,0x111,(IntPtr)answer,IntPtr.Zero);
            }
        };
        timer.Start();
        try{await work();}finally{timer.Stop();}
        if(!replied)throw new Exception("Expected prompt: "+title);
    }
    internal async Task TrialFinish(){
        if(!((string)session["role"]=="teacher" && (bool)session["public_device"]))throw new Exception("test-only");
        timer.Stop();run="browser-fixture";
        snapshot=new Json{{"version",1},{"epoch",1},{"is_host",true}};
        var owner=new WindowInteropHelper(this).Handle;
        var click=new System.Windows.Threading.DispatcherTimer{Interval=TimeSpan.FromMilliseconds(75)};
        click.Tick+=(s,e)=>{
            var h=GetLastActivePopup(owner);var caption=new System.Text.StringBuilder(128);
            if(h!=IntPtr.Zero && h!=owner && GetWindowText(h,caption,128)>0 && caption.ToString()=="确认下课"){
                click.Stop();PostMessage(h,0x111,(IntPtr)1,IntPtr.Zero);
            }
        };
        click.Start();
        try{await Change("end");}finally{click.Stop();}
    }
}
internal static class BrowserTrial {
    [STAThread]
    static int Main(){return StudyBrowser.Trial();}
}
internal sealed partial class StudyBrowser {
    [DllImport("user32.dll")] static extern IntPtr GetWindow(IntPtr hwnd,uint command);
    [DllImport("user32.dll")] static extern IntPtr GetActiveWindow();
    [DllImport("user32.dll")] static extern IntPtr SetActiveWindow(IntPtr hwnd);
    [DllImport("user32.dll")] static extern bool IsWindowEnabled(IntPtr hwnd);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr hwnd);
    static IntPtr Hwnd(Window w){return new WindowInteropHelper(w).Handle;}
    static bool Above(Window upper,Window lower){
        // Inspect the actual HWND stack on the private desktop, not application collection order.
        var target=Hwnd(lower);
        var h=Hwnd(upper);
        for(int i=0;i<256 && h!=IntPtr.Zero;i++){
            h=GetWindow(h,2); // GW_HWNDNEXT
            if(h==target && h!=IntPtr.Zero)return true;
        }
        return false;
    }
    static async Task ActivateInLab(Window w){
        // Keep activation on our private desktop. Never move the user's pointer.
        w.Activate();
        SetActiveWindow(Hwnd(w));
        for(int i=0;i<24;i++){
            // A newly loaded WebView can reclaim focus asynchronously. Repeat the
            // same explicit activation and still require both native and WPF focus.
            if(i==6 || i==12){w.Activate();SetActiveWindow(Hwnd(w));}
            await Task.Delay(50);
            if(GetActiveWindow()==Hwnd(w) && w.IsActive)return;
        }
        throw new Exception("Unable to activate "+w.Title+" wanted "+Hwnd(w)+" active "+GetActiveWindow());
    }
    static void Log(string s){File.AppendAllText("trial.log",s+"\n");}
    static void Check(bool ok,string label){if(!ok)throw new Exception(label);Log("PASS "+label);}
    static async Task Until(Func<bool> ok,string label){
        for(int i=0;i<350;i++){if(ok())return;await Task.Delay(80);}
        throw new TimeoutException(label);
    }
    void Shot(string name,Window window=null){
        window=window??this;
        UpdateLayout();
        window.UpdateLayout();
        var image=new RenderTargetBitmap((int)window.ActualWidth,(int)window.ActualHeight,96,96,PixelFormats.Pbgra32);
        image.Render(window);
        var enc=new PngBitmapEncoder();enc.Frames.Add(BitmapFrame.Create(image));
        using(var output=File.Create(name+".png"))enc.Save(output);
    }
    internal static int Trial(){
        if(!Platform.StartsWith("http://127.0.0.1:") || Home!=Path.GetFullPath("station"))return 3;
        try{
            var app=new EchoApp{ShutdownMode=ShutdownMode.OnExplicitShutdown};
            using(var f=typeof(EchoApp).Assembly.GetManifestResourceStream("Theme.xaml"))
                app.Resources.MergedDictionaries.Add((ResourceDictionary)XamlReader.Load(f));
            var host=new StudyBrowser(false);
            host.Loaded+=async(s,e)=>{
                await Task.Delay(150);
                try{await host.Exercise();app.Shutdown(0);}
                catch(Exception ex){Log(ex.ToString());host.quitting=true;app.Shutdown(2);}
            };
            return app.Run(host);
        }catch(Exception ex){Log(ex.ToString());return 1;}
    }
    async Task MouseLink(Sheet t,int y,int modifiers=0){
        var web=t.View.CoreWebView2;
        foreach(string type in new[]{"mousePressed","mouseReleased"}){
            var body=new JavaScriptSerializer().Serialize(new{type,x=35,y,button="left",clickCount=1,modifiers});
            await web.CallDevToolsProtocolMethodAsync("Input.dispatchMouseEvent",body);
        }
        await Task.Delay(300);
        Log("click "+y+" "+modifiers+" "+tabs.Count+"/"+floats.Count+" "+t.Notice);
    }
    async Task WindowOrderTrial(Sheet deck,Sheet a,Sheet b){
        var first=a.Float.Host;var second=b.Float.Host;
        first.Width=620;first.Height=475;first.Left=Left+210;first.Top=Top+55;
        second.Width=650;second.Height=460;second.Left=Left+300;second.Top=Top+140;
        await ActivateInLab(this);
        Check(Above(second,this) && Above(first,this),"both floats remain above active main window");
        Check(GetWindow(Hwnd(first),4)==Hwnd(this) && GetWindow(Hwnd(second),4)==Hwnd(this) &&
            !first.Topmost && !second.Topmost && IsWindowEnabled(Hwnd(this)) &&
            IsWindowEnabled(Hwnd(first)) && IsWindowEnabled(Hwnd(second)),"modeless siblings owned only by browser");
        deck.View.Focus();
        await MouseLink(deck,193);
        Check(deck.Title=="平台按钮正常" && Above(first,this) && Above(second,this),"main page click under floats");
        var main=deck.View.CoreWebView2;
        await main.ExecuteScriptAsync("document.body.style.minHeight='200vh';void(0)");
        await main.CallDevToolsProtocolMethodAsync("Input.dispatchMouseEvent",
            "{\"type\":\"mouseWheel\",\"x\":35,\"y\":250,\"deltaX\":0,\"deltaY\":160}");
        await Task.Delay(380);
        Check((await main.ExecuteScriptAsync("window.scrollY>0"))=="true" && Above(first,this) && Above(second,this),
            "scroll exposed main page under floats");
        await main.ExecuteScriptAsync("window.scrollTo(0,0);document.body.style.minHeight='';void(0)");
        await ActivateInLab(first);
        a.View.Focus();
        await MouseLink(a,94);
        var web=a.View.CoreWebView2;
        await web.CallDevToolsProtocolMethodAsync("Input.insertText","{\"text\":\"文\"}");
        Check((await web.ExecuteScriptAsync("document.getElementById('value').value")).Contains("文") &&
            Above(first,second) && Above(second,this),"float input and focus order");
        await ActivateInLab(second);
        Check(Above(second,first) && Above(first,this),"reverse sibling focus order");
        await ActivateInLab(this);
        Check(Above(second,first) && Above(first,this),"returning to main preserves last float order");
        Check((await web.ExecuteScriptAsync("document.getElementById('value').value")).Contains("文") &&
            await main.ExecuteScriptAsync("window.scrollY")== "0","independent page state after focus change");
        Fullscreen();await Task.Delay(150);
        Check(Above(second,this) && Above(first,this),"full screen owner below floats");
        Fullscreen();WindowState=WindowState.Normal;
        WindowState=WindowState.Minimized;await Task.Delay(180);
        Check(floats.Count==2 && !IsWindowVisible(Hwnd(first)) && !IsWindowVisible(Hwnd(second)),
            "minimizing browser hides group without docking");
        WindowState=WindowState.Normal;await Task.Delay(220);
        Check(floats.Count==2 && IsWindowVisible(Hwnd(first)) && IsWindowVisible(Hwnd(second)) &&
            Above(first,this) && Above(second,this),"restore floating group above owner");
        second.WindowState=WindowState.Minimized;
        await Until(()=>b.Float==null,"dock second only");
        Check(active==deck && tabs.Last()==b && floats.Count==1 && IsWindowVisible(Hwnd(first)) &&
            Above(first,this),"only minimized float docks to background");
        Detach(b);
        await Task.Delay(180);
        Check(b.Float!=null && Above(b.Float.Host,this) && Above(first,this) &&
            GetWindow(Hwnd(b.Float.Host),4)==Hwnd(this),"redetached page joins owner group");
    }
    async Task FloatTrial(){
        Width=1040;Height=730;
        var deck=await OpenTab(Platform+"/materials/render-view/42");
        await Until(()=>!deck.Loading && deck.Frames.Count>0,"deck");
        await Task.Delay(340);
        var content=await ReadPage(Web,"visible",System.Threading.CancellationToken.None);
        Check(Visible(content).Contains("课堂示意图"),"sandbox material text");
        await MouseLink(deck,60);
        Check(floats.Count==0 && active==deck,"preserve slide anchor");
        await MouseLink(deck,18);
        await Until(()=>floats.Count==1 && !floats[0].Loading,"material popup");
        var a=floats.First();var web=a.View.CoreWebView2;
        Check(active==deck && a.Title=="资料链接" && a.Float.Host.IsVisible,"material frame to floating page");
        await web.ExecuteScriptAsync("document.getElementById('value').value='typed';window.marker=913");
        Toggle(a,"chat");a.Draft="浮窗提问";Ask(a);
        await Until(()=>a.Study.Work==null,"float reply");
        Check(a.Study.Dialog.Last().Answer=="只读浮窗" && deck.Study.Dialog.Count==0,"floating AI isolation");
        Shot("float-chat",a.Float.Host);
        Toggle(a,"ink");
        a.Paper.Strokes.Add(new System.Windows.Ink.Stroke(new System.Windows.Input.StylusPointCollection(
            new[]{new System.Windows.Input.StylusPoint(7,7),new System.Windows.Input.StylusPoint(95,70)})));
        a.Float.Host.Width=610;a.Float.Host.Height=480;await Task.Delay(150);
        Check(a.Float.Slot.ActualWidth>230 && a.Paper.ActualWidth>=240,"floating resize");
        Shot("float-ink",a.Float.Host);
        a.Float.Host.WindowState=WindowState.Maximized;await Task.Delay(100);
        Check(a.Float.Host.WindowState==WindowState.Maximized,"maximize");
        a.Float.Host.WindowState=WindowState.Minimized;
        await Until(()=>a.Float==null,"minimize returns");
        Check(active==deck && tabs.Last()==a && floats.Count==0,"minimize preserves background");
        SelectTab(a);await Task.Delay(180);
        Check(web==Web && (await Web.ExecuteScriptAsync("window.marker+document.getElementById('value').value"))=="\"913typed\"" &&
            a.Paper.Strokes.Count==1 && a.Study.Dialog.Count==1,"same document ink and dialog");
        Detach(a);await Task.Delay(220);
        Check(a.Float!=null && a.View.CoreWebView2==web && active==deck,"detach back to float");
        await web.ExecuteScriptAsync("window.keepDraft='第 30 次课堂'");
        for(int i=0;i<20;i++){
            DockFloat(a,false); await Task.Delay(45);
            Detach(a);await Task.Delay(85);
            Check(a.Float!=null && a.View.CoreWebView2==web && floats.Count==1 &&
                a.Study.Dialog.Count>0 && await web.ExecuteScriptAsync("window.keepDraft.length")=="8",
                "round trip "+(i+1)+" preserves the same document, draft and answers");
        }
        Toggle(a,"ink");
        await MouseLink(a,60);
        await Until(()=>floats.Count==2 && !floats.Last().Loading,"new from float");
        var other=floats.Last();
        Check(other.Title.StartsWith("对照") && a.Title=="资料链接","target blank float");
        using(var pressure=new AdaptiveCapture(false)){
            pressure.Depth(3);
            Detach(deck);
            Check(tabs.Contains(deck) && deck.Float==null && floats.Count==2 && a.Float!=null &&
                other.Float!=null && a.Study.Dialog.Count>0,"recording protects active pages under pressure");
        }
        await WindowOrderTrial(deck,a,other);
        other.Float.Host.Close();Check(floats.Count==1,"close float");
        await MouseLink(a,14);
        await Until(()=>!a.Loading && a.Title.StartsWith("对照"),"follow in place");
        Check(floats.Count==1 && a.Study.Dialog.Count==0,"float same window navigation");
        DockFloat(a,true);
        Check(active==a && tabs.Last()==a && floats.Count==0,"dock rightmost and foreground");
        CloseTab(a);
        await MouseLink(deck,18,2);
        await Until(()=>active!=deck && !active.Loading,"ctrl on material");
        var plain=active;Check(plain.Title=="资料链接" && floats.Count==0,"ctrl-click to tab");
        string handout=System.IO.Path.GetFullPath("handout.txt");
        bool downloaded=false;
        plain.View.CoreWebView2.DownloadStarting+=(s,e)=>{
            if(!e.DownloadOperation.Uri.EndsWith("/handout"))return;
            Log("download request received, cancelled="+e.Cancel);
            e.Handled=true;e.ResultFilePath=handout;
            e.DownloadOperation.StateChanged+=(sender,args)=>{
                downloaded=((CoreWebView2DownloadOperation)sender).State==CoreWebView2DownloadState.Completed;
            };
        };
        Check(await plain.View.CoreWebView2.ExecuteScriptAsync("document.elementFromPoint(35,123).download")=="\"handout.txt\"","download hit target");
        await MouseLink(plain,123);
        await Until(()=>downloaded,"native attachment");
        Check(active==plain && floats.Count==0 && File.ReadAllText(handout)=="course handout","download preserves page");
        await MouseLink(plain,14,1);
        await Until(()=>floats.Count==1 && !floats[0].Loading,"alt click");
        Check(plain.Title=="资料链接" && floats[0].Title.StartsWith("对照"),"alt-click to float");
        floats[0].Float.Host.Close();
        int before=tabs.Count;
        await MouseLink(plain,60);
        await Until(()=>tabs.Count==before+1 && !active.Loading,"plain blank link");
        Check(floats.Count==0,"non-material blank to tab");
        CloseTab(active);
        await MouseLink(plain,14);
        await Until(()=>plain.Title.StartsWith("对照"),"normal");
        Check(active==plain && floats.Count==0,"normal primary click stays");
        CloseTab(plain);
        await MouseLink(deck,193);
        Check(deck.Title=="平台按钮正常" && floats.Count==0,"platform widget clicks unaffected");
        CloseTab(deck);
        Check(WindowBudget.ForMiB(0)==5 && WindowBudget.ForMiB(4096)==8 && WindowBudget.ForMiB(16384)==34,"RAM sizing");
        Log("physical limit "+floatLimit);
        var original=active;
        floatLimit=5;
        Func<long> used=()=>{
            long n=0;
            foreach(var proc in Web.Environment.GetProcessInfos()){
                try{using(var p=System.Diagnostics.Process.GetProcessById(proc.ProcessId))n+=p.PrivateMemorySize64;}
                catch(ArgumentException){}
            }
            return n/(1024*1024);
        };
        long start=used();
        for(int i=0;i<5;i++)OpenFloating(original,Platform+"/linked?doc="+i);
        await Until(()=>floats.Count==5 && floats.All(x=>!x.Loading),"five floating pages");
        Log("browser private MiB "+start+" -> "+used());
        OpenFloating(original,Platform+"/lesson");
        await Until(()=>active!=original && !active.Loading,"overflow route");
        Check(floats.Count==5 && active.Title.StartsWith("对照"),"at limit fallback to tab");
        CloseTab(active);
        foreach(var sheet in floats.ToArray())sheet.Float.Host.Close();
        Check(floats.Count==0 && active==original,"release floating slots");
    }
    async Task WaitQuiz(string js,string label){
        for(int retry=0;retry<120;retry++){
            if(await Web.ExecuteScriptAsync("Boolean("+js+")")=="true"){Log("PASS "+label);return;}
            await Task.Delay(120);
        }
        Log(await Web.ExecuteScriptAsync("document.body.innerText.slice(0,500)"));
        throw new TimeoutException(label);
    }
    async Task QuizShot(string name){
        await Task.Delay(250);
        using(var image=File.Create(name+".png"))
            await Web.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png,image);
    }
    async Task QuizTrial(){
        Visit(Platform+"/classroom/410?tab=interaction");
        await WaitQuiz("document.querySelector('[data-quiz-op=list]')","private inbox");
        await ActivateInLab(this);
        active.View.Focus();
        await Web.ExecuteScriptAsync(@"window.btn=k=>document.querySelector('[data-quiz-op='+k+']');
            window.field=k=>document.querySelector('[data-quiz-inbox] [name='+k+']');
            document.getElementById('interaction-panel').dispatchEvent(new CustomEvent('classecho:review',{cancelable:true}));");
        await WaitQuiz("btn('open')","handoff finds device draft");
        await Web.ExecuteScriptAsync("btn('open').click()");
        await WaitQuiz("field('prompt')?.value==='从课声送来'","read native draft");
        await Web.ExecuteScriptAsync("field('prompt').focus();field('prompt').select()");
        await Web.CallDevToolsProtocolMethodAsync("Input.insertText","{\"text\":\"两条路由同时匹配，优先选择哪条？\"}");
        Check(await Editing(active),"protect typed question on tab close");
        await ClassroomWindow.AnswerInTrial(this,"确认关闭标签页",2,async ()=>{
            CloseTab(active);await Until(()=>!active.Checking,"cancel close");
        });
        await Web.ExecuteScriptAsync("btn('resume')?.click()");
        await WaitQuiz("!btn('resume') && field('prompt').value.startsWith('两条')","student preview retains edit");
        await Web.ExecuteScriptAsync("document.querySelectorAll('[data-quiz-inbox] [name=correct_option]')[1].click();btn('preview').click()");
        await WaitQuiz("btn('publish')","teacher confirmation");
        await QuizShot("private-preview");
        await Web.ExecuteScriptAsync("btn('publish').click()");
        await WaitQuiz("btn('receipt') && !btn('publish')","receipt recovery replaces publish");
        await QuizShot("recover");
        await Web.ExecuteScriptAsync("btn('receipt').click()");
        await WaitQuiz("btn('again') && document.body.innerText.includes('有效作答')","published and compared");
        await QuizShot("published");
        await Web.ExecuteScriptAsync("btn('close').click()");
        await WaitQuiz("btn('list')","private UI closed");
        // Switch the synthetic web fixture only, with no real student credentials.
        await Web.ExecuteScriptAsync("location.assign('/classroom/410?tab=interaction&lab_student=1')");
        await WaitQuiz("location.search.includes('lab_student') && document.querySelector('[data-interaction-respond]')","student can answer");
        Check(await Web.ExecuteScriptAsync("Boolean(document.querySelector('[data-quiz-inbox]'))")=="false","no student draft UI");
        for(int i=0;i<2;i++){
            await Web.ExecuteScriptAsync("(()=>{const f=document.querySelector('[data-interaction-respond]');f.querySelectorAll('label')["+i+"].click();f.requestSubmit()})()");
            await WaitQuiz("document.querySelector('[data-interaction-respond]')?.innerText.includes('已选择：') && document.querySelectorAll('[data-interaction-respond] input[type=radio]')["+i+"].defaultChecked","saved choice "+i);
        }
        await QuizShot("student");
        foreach(var t in tabs)t.View.Dispose();
        quitting=true;
    }
    async Task Exercise(){
        // Synthetic WPF calls on the private desktop do not update the physical user's
        // last-input time. Drive the timeout and real Lock() tests independently.
        var last=new LastInput{size=8};
        Log("ambient timeout due="+(!GetLastInputInfo(ref last) || IdleDue(unchecked((uint)Environment.TickCount),last.tick)));
        idle.Stop();
        Check(!IdleDue(1799999,0) && IdleDue(1800000,0) && !IdleDue(1,uint.MaxValue) &&
            LockMode(false,true)=="recordingLock" && LockMode(true,true)=="unlock" &&
            LockMode(false,false)=="logout","30 minute timeout and recording protection");
        var codec=new JavaScriptSerializer();
        if(full)Fullscreen();
        WindowState=WindowState.Normal;Width=1176;Height=724;
        var login=codec.Deserialize<Json>(File.ReadAllText("session.json"));
        File.Delete("session.json");
        Check(Destination("example.org/path")=="https://example.org/path" && Destination("javascript:alert(1)")==null &&
            Destination("file:///C:/secret")==null && Destination("https://a:b@example.org")==null &&
            Destination("课堂 活动").StartsWith("https://www.baidu.com/s?"),"address policy");
        await Enter(login,null);
        await Until(()=>active!=null && !active.Loading && active.Title=="合成课堂","first navigation");
        if(Environment.GetEnvironmentVariable("CE_QUIZ_TEST")=="1"){await QuizTrial();return;}
        var firstTab=active;
        Check(Ready && tabs.Count==1 && address.Text==Platform+"/","login and URL");
        Check(homepage==Baidu,"default Baidu");
        await Web.ExecuteScriptAsync("window.open('/lesson','_blank');void(0)");
        await Until(()=>tabs.Count==2,"new window");
        var next=active;
        await Until(()=>!next.Loading && next.Title.StartsWith("对照"),"second load");
        next.View.CoreWebView2.ProcessFailed+=(sender,e)=>Log("fixture process status "+e.ProcessFailedKind);
        Check(tabs.Count==2 && address.Text.EndsWith("/lesson") && active.Caption.ActualWidth<=140,"long title and URL");
        Check((await Web.ExecuteScriptAsync("document.body.innerText")).Contains("合成证据"),"private login shared");
        Toggle("ink");active.Paper.Strokes.Add(new System.Windows.Ink.Stroke(new System.Windows.Input.StylusPointCollection(
            new[]{new System.Windows.Input.StylusPoint(5,5),new System.Windows.Input.StylusPoint(120,50)})));
        SelectTab(firstTab);
        Check(active.Paper.Strokes.Count==0 && active.Mode=="","no cross-tab board");
        SelectTab(next);
        Check(next.Paper.Strokes.Count==1 && next.Mode=="ink","restore board");
        next.Paper.Strokes.Clear();UndoInk(next);
        Check(next.Paper.Strokes.Count==1,"undo clear");
        await Task.Delay(120);Shot("board");
        Toggle("chat");
        await Task.Delay(150);Shot("ask");
        next.Draft="对照合成证据";next.Study.Picture=true;Ask(next);
        await Until(()=>next.Study.Confirm!=null || next.Study.Work==null,"refresh prompt");
        Log("stage "+next.Study.Stage+" active="+(active==next)+" ready="+Ready+" locked="+locked);
        Check(next.Study.Confirm!=null && next.Study.Dialog.Last().Steps.Count==2,"third step awaits consent");
        await Task.Delay(130);Shot("confirm");next.Study.ClearCache=true;next.Study.Confirm.TrySetResult(true);
        await Until(()=>next.Study.Work==null,"final reply");
        Log("stage "+next.Study.Stage);
        Check(next.Study.Dialog.Count==1 && next.Study.Dialog.Last().Answer=="三轮已核对" &&
            next.Study.Dialog.Last().Steps.Count==3,"three resumptions, refresh, final");
        Check(next.Study.Dialog.Last().Steps.Last().Contains("已清理") &&
            (await Web.ExecuteScriptAsync("document.body.innerText")).Contains("合成证据"),"cache cleared, login retained");
        await Task.Delay(150);Shot("answer");
        Width=670;Height=490;await Task.Delay(220);Shot("narrow");
        Check(address.ActualWidth>80 && page.ActualWidth>230 && tools.ActualWidth>=310,"narrow layout");
        next.Draft="检查缓存";Ask(next);
        await Until(()=>next.Study.Work==null,"cache");
        Check(next.Study.Dialog.Last().Answer=="缓存已核对","cache follow-up");
        next.Draft="拒绝刷新";Ask(next);
        await Until(()=>next.Study.Confirm!=null || next.Study.Work==null,"decline prompt");
        next.Study.Confirm.TrySetResult(false);
        await Until(()=>next.Study.Work==null,"declined");
        Check(next.Study.Dialog.Last().Answer=="按已有资料回答","decline retains context");
        next.Draft="延迟";Ask(next);await Task.Delay(230);SelectTab(firstTab);await Task.Delay(1500);
        Check(next.Study.Work==null && next.Draft=="延迟" && firstTab.Study.Dialog.Count==0,"switch cancels stale answer");
        SelectTab(next);
        Visit(Platform+"/secret");
        await Until(()=>!next.Loading && next.Title=="密码测试","sensitive page");
        next.Draft="不得发送";Ask(next);await Until(()=>next.Study.Work==null,"blocked");
        Check(next.Study.Stage.Contains("保护") && next.Draft=="不得发送","credential screen blocked");
        CloseTab(next);Check(tabs.Count==1 && active==firstTab,"close tab");
        Visit(Platform+"/classroom/11");
        await Until(()=>!firstTab.Loading && firstTab.Title.StartsWith("已联动"),"existing companion hello");
        Check(firstTab.Title=="已联动ready","existing companion ready");
        await ActivateInLab(this);
        firstTab.View.Focus();
        await Task.Delay(180);
        await Web.ExecuteScriptAsync("probeSurface()");
        for(int k=0;k<30 && await Web.ExecuteScriptAsync("window.ack")=="null";k++)await Task.Delay(100);
        var ack=await Web.ExecuteScriptAsync("window.ack");
        Check(ack=="\"conflict\"" || ack=="\"signin\"","v2 hello on actual WebView rejects unbound run: "+ack);
        await Web.ExecuteScriptAsync("document.querySelector('#draft').value='草稿保留';void(0)");
        Check(await Editing(firstTab),"detect restored interaction draft without sending text");
        await ClassroomWindow.AnswerInTrial(this,"确认关闭标签页",2,async ()=>{
            CloseTab(firstTab);await Until(()=>!firstTab.Checking,"cancel close");
        });
        Check(tabs.Count==1 && active==firstTab && await Editing(firstTab),"cancel close protects draft");
        foreach(int answer in new[]{2,7,6}){
            await firstTab.View.CoreWebView2.ExecuteScriptAsync("window.returned=0");
            ShowRoom();
            string notice=null;
            await ClassroomWindow.AnswerInTrial(room,"回到课堂",answer,async ()=>{
                notice=await ReturnInteraction(room,11,51);
            });
            if(answer==6){
                Check(tabs.Count==2 && active!=firstTab && await Editing(firstTab),"open separately preserves original input");
                var separate=active;
                await Until(()=>!separate.Loading && separate.Url.Contains("ce_return=1"),"safe route");
                Check(new Uri(separate.Url).Query=="?tab=interaction&session_id=51&ce_return=1","navigation metadata only");
                CloseTab(separate);await Until(()=>tabs.Count==1 && active==firstTab,"close separate lesson");
            }else{
                await ActivateInLab(this);
                firstTab.View.Focus();await Task.Delay(150);
                Check(tabs.Count==1 && active==firstTab && await Editing(firstTab) &&
                    await Web.ExecuteScriptAsync("window.returned")==(answer==2?"0":"51"),
                    "keep input "+answer+" "+notice);
            }
        }
        room.Hide();await ActivateInLab(this);firstTab.View.Focus();await Task.Delay(120);
        await Web.ExecuteScriptAsync("document.querySelector('#draft').value='';void(0)");
        Check(!await Editing(firstTab),"clear interaction draft");
        string returned=await ReturnInteraction(room,11,51);
        await Task.Delay(240);
        Check(tabs.Count==1 && await Web.ExecuteScriptAsync("window.returned")=="51","return to same live lesson: "+returned);
        var classroomPopup=await OpenTab(Platform+"/classroom/11",true);
        await Until(()=>!classroomPopup.Loading && classroomPopup.Title=="已联动ready","floating companion ready");
        Check(active==firstTab && firstTab.Title=="已联动ready","separate classroom channels");
        await ActivateInLab(classroomPopup.Float.Host);
        classroomPopup.View.Focus();await Task.Delay(120);
        await classroomPopup.View.CoreWebView2.ExecuteScriptAsync("probeSurface()");
        await Task.Delay(420);
        var floatingAck=await classroomPopup.View.CoreWebView2.ExecuteScriptAsync("window.ack");
        Check(floatingAck==ack,"v2 channel isolated in foreground float: "+floatingAck);
        classroomPopup.Float.Host.Close();
        await Until(()=>floats.Count==0,"float edit check completes before disposal");
        var pdf=await OpenTab(Platform+"/course.pdf");
        await Until(()=>!pdf.Loading && pdf.Url.EndsWith("/course.pdf"),"native PDF");
        Check(!pdf.Failed && await pdf.View.CoreWebView2.ExecuteScriptAsync("typeof window.classEchoBridge")=="\"undefined\"",
            "no classroom bridge on PDF");
        CloseTab(pdf);
        await FloatTrial();
        Width=670;Height=490;
        Toggle("settings");
        var prefs=(StackPanel)((ScrollViewer)((DockPanel)tools.Child).Children[1]).Content;
        var choices=(ComboBox)prefs.Children[1];
        var limits=prefs.Children.OfType<DockPanel>().Last();
        var number=limits.Children.OfType<TextBox>().Single();
        number.Text="5";((Button)limits.Children[1]).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        ReadWindowLimit();Check(floatLimit==5,"persist manual limit");
        number.Text="4";((Button)limits.Children[1]).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        Check(floatLimit==5 && number.Text=="4","reject invalid limit");
        ((Button)limits.Children[0]).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        Check(floatLimit==autoLimit && floatLimit>=5,"automatic reset");
        Shot("preferences");
        choices.SelectedIndex=1;
        Check(homepage==Bing && File.ReadAllText(Path.Combine(Home,"newtab"))=="bing","persist Bing");
        CloseTools();
        addTab.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        await Until(()=>tabs.Count==2 && active.Url.StartsWith(Bing),"plus to Bing (DNS intentionally blocked)");
        Check(address.Text.StartsWith(Bing),"plus uses selected home");
        CloseTab(active);
        for(int i=0;i<4;i++)await OpenTab(Platform+"/lesson#"+i);
        await Until(()=>tabs.All(t=>!t.Loading),"multiple loads");
        await Task.Delay(200);Shot("overflow");
        Check(overflow.ScrollableWidth>0 && addTab.IsVisible,"overflow and plus");
        ShowTabs();
        Check(tabMenu.IsOpen && tabMenu.Items.Count==tabs.Count && ((MenuItem)tabMenu.Items[tabs.Count-1]).IsChecked,"all tabs menu");
        tabMenu.IsOpen=false;
        while(tabs.Count>1)CloseTab(active);
        Toggle("settings");
        prefs=(StackPanel)((ScrollViewer)((DockPanel)tools.Child).Children[1]).Content;
        ((ComboBox)prefs.Children[1]).SelectedIndex=2;
        var custom=(DockPanel)prefs.Children[2];
        ((TextBox)custom.Children[1]).Text="file:///C:/secret";
        ((Button)custom.Children[0]).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        Check(homepage==Bing,"reject non-web home");
        ((TextBox)custom.Children[1]).Text=Platform+"/lesson";
        ((Button)custom.Children[0]).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        Check(homepage==Platform+"/lesson","temporary custom home");
        CloseTab(firstTab);
        await Until(()=>active!=firstTab && tabs.Count==1,"await classroom edit check");
        Check(tabs.Count==1 && active!=firstTab && active.Paper.Strokes.Count==0,"close last creates fresh tab");
        await Until(()=>!active.Loading,"fresh home");
        var remain=await OpenTab(Platform+"/linked",true);
        await Until(()=>!remain.Loading,"outstanding floating window");
        ShowRoom();WindowState=WindowState.Minimized;Hide();
        await Task.Delay(240);
        await room.TrialFinish();
        await Until(()=>!resetting && room==null && gate.IsVisible,"return after end");
        Check(IsVisible && WindowState!=WindowState.Minimized && IsEnabled && panel.IsEnabled && !busy,"end restores visible login");
        Hide();ActivateShortcut(false);Check(IsVisible && gate.IsVisible,"browser reactivation");
        Hide();ActivateShortcut(true);
        Check(IsVisible && gate.IsVisible && !resetting,"both desktop shortcuts after end");
        Check(floats.Count==0 && tabs.Count==0 && active==null && page.Children.Count==0 && !IsSignedIn && deviceToken==null &&
            homepage==Bing && !address.CanUndo && address.ToolTip==null,"account cleanup");
        var second=codec.Deserialize<Json>(File.ReadAllText("second.json"));
        File.Delete("second.json");
        await Enter(second,null);
        await Until(()=>active!=null && !active.Loading && active.Title=="合成课堂","second login");
        Check(Ready && tabs.Count==1 && floats.Count==0 && active.Paper.Strokes.Count==0 &&
            active.Study.Dialog.Count==0 && active.Mode=="","next teacher starts clean");
        var lockedPopup=await OpenTab(Platform+"/linked",true);
        await Until(()=>!lockedPopup.Loading,"second popup");
        var popupHost=lockedPopup.Float.Host;
        var popupWeb=lockedPopup.View.CoreWebView2;
        await popupWeb.ExecuteScriptAsync("window.beforeLock=417");
        WindowState=WindowState.Minimized;
        await Task.Delay(180);
        File.WriteAllText(Saved,"1");paired=true;Lock();
        await Task.Delay(180);
        Check(locked && !lockedPopup.Float.Host.IsVisible && !IsWindowVisible(Hwnd(lockedPopup.Float.Host)),
            "lock hides floating content even when the owner was minimized");
        ActivateShortcut(true);
        Check(locked && gate.IsVisible && !lockedPopup.Float.Host.IsVisible,"shortcut respects lock");
        Fill(0,"BAD123");
        await Until(()=>!busy,"incorrect code");
        Check(locked && !IsWindowVisible(Hwnd(popupHost)),"failed unlock keeps group hidden");
        Fill(0,"LAB123");
        await Until(()=>!busy,"unlock response");
        Check(Ready && popupHost.IsVisible && IsWindowVisible(Hwnd(popupHost)) && Above(popupHost,this) &&
            GetWindow(Hwnd(popupHost),4)==Hwnd(this) && await popupWeb.ExecuteScriptAsync("window.beforeLock")=="417",
            "unlock restores same floating page above browser");
        Lock();
        Check(locked && !popupHost.IsVisible && !IsWindowVisible(Hwnd(popupHost)),"lock visible browser group");
        Switch();
        await Until(()=>!resetting && room==null && gate.IsVisible,"lock exit");
        Check(floats.Count==0 && tabs.Count==0 && mode=="pin" && cells.Length==6,"locked signout and PIN login");
        quitting=true;
    }
}
}
