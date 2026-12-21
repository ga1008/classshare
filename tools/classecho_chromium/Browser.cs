using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Security;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.Wpf;
using Json=System.Collections.Generic.Dictionary<string,object>;

namespace ClassEcho {
internal sealed partial class StudyBrowser {
    const string Platform="https://guardianangel.net.cn";
    // Older platform CSS keeps the closed accordion in layout until the end
    // of its exit animation. Retire this fallback after the shell update ships.
    const string LegacySidebar=@"(() => {
        if (window.top !== window || location.origin !== '" + Platform + @"') return;
        document.addEventListener('DOMContentLoaded', () => {
            const selector = '[data-lq-manage-sidebar] #manageNav > details.lq-manage-domain:not([open])';
            const closed = document.querySelector(selector);
            if (!closed || !document.head || document.getElementById('ce-sidebar-release')) return;
            if (!getComputedStyle(closed, '::details-content').transitionProperty.includes('content-visibility')) return;
            const style = document.createElement('style');
            style.id = 'ce-sidebar-release';
            style.textContent = selector + `::details-content { transition: none; }
                @media (min-width:1024px) and (max-width:1359px) {
                    :is(.lq-manage-pilot,.lq-manage-shell) #manage-pilot-topbar { column-gap: var(--ls-s-1); padding-inline: var(--ls-s-2); }
                    :is(.lq-manage-pilot,.lq-manage-shell) #manage-pilot-topbar .lq-topbar__actions > [data-lq-slot=more] { gap: var(--ls-s-1); }
                    #manage-pilot-topbar :is(.lq-manage-context-actions,.lq-manage-utility) { gap: calc(var(--ls-s-1) / 2); }
                    #manage-pilot-topbar .lq-manage-context-actions .app-topbar-action { padding-inline: var(--ls-s-1); }
                    #manage-pilot-topbar .lq-manage-context-actions .app-topbar-action__icon { display: none; }
                    #manage-pilot-topbar .lq-manage-utility .ui-palette-control { margin-inline-start: 0; padding-inline-start: var(--ls-s-1); }
                    #manage-pilot-topbar .lq-manage-utility .ui-preferences-toggle { padding-inline: var(--ls-s-1); }
                    #manage-pilot-topbar .lq-manage-utility .ui-preferences-toggle,
                    #manage-pilot-topbar .lq-manage-utility > :is(a,button).lq-btn {
                        min-width: calc(var(--ls-s-10) + var(--ls-s-1)); min-height: calc(var(--ls-s-10) + var(--ls-s-1));
                    }
                }`;
            document.head.append(style);
        }, {once:true});
    })();";
    readonly DockPanel body=new DockPanel();
    readonly TextBlock state=UI.T("课声",13,"#435B51");
    readonly Grid page=new Grid();
    readonly HashSet<string> channels=new HashSet<string>();
    WebView2 view;
    string deviceToken;
    bool resetting,full;
    int navigation;
    CoreWebView2 Web {get{return view==null?null:view.CoreWebView2;}}
    static bool Allowed(Uri u){
        return u!=null && String.IsNullOrEmpty(u.UserInfo) && (u.GetLeftPart(UriPartial.Authority)==Platform ||
            u.Scheme=="https" && (u.Host=="gxufl.com" || u.Host.EndsWith(".gxufl.com",StringComparison.OrdinalIgnoreCase) ||
            u.Host=="gxufl.edu.cn" || u.Host.EndsWith(".gxufl.edu.cn",StringComparison.OrdinalIgnoreCase)));
    }
    static bool Official(string url){
        Uri u;
        return Uri.TryCreate(url,UriKind.Absolute,out u) && String.IsNullOrEmpty(u.UserInfo) &&
            u.GetLeftPart(UriPartial.Authority)==Platform;
    }
    void Visit(string url){if(Web!=null && IsSignedIn)Web.Navigate(url);}
    void Fullscreen(){
        full=!full;
        WindowState=WindowState.Normal;
        WindowStyle=full?WindowStyle.None:WindowStyle.SingleBorderWindow;
        ResizeMode=full?ResizeMode.NoResize:ResizeMode.CanResize;
        WindowState=WindowState.Maximized;
    }
    void InitBrowser(){
        root.Children.Add(body);body.Visibility=Visibility.Collapsed;
        var bar=new DockPanel{Margin=new Thickness(12,7,12,7)};
        var left=new StackPanel{Orientation=Orientation.Horizontal};
        var right=new StackPanel{Orientation=Orientation.Horizontal};
        Action<Panel,string,string,Action> add=(p,name,tip,fn)=>{
            var b=Action(name,fn,name=="课声");
            b.ToolTip=tip;b.MinHeight=34;b.MinWidth=38;b.Padding=new Thickness(9,4,9,4);
            b.Margin=new Thickness(3,0,3,0);
            System.Windows.Automation.AutomationProperties.SetName(b,tip);
            p.Children.Add(b);
        };
        add(left,"‹","后退",()=>{if(Web!=null && Web.CanGoBack)Web.GoBack();});
        add(left,"↻","刷新",()=>{if(Web!=null)Web.Reload();});
        add(left,"首页","LanShare 首页",()=>Visit(Platform+"/"));
        add(left,"教务","教务系统",()=>Visit("https://jwxt.gxufl.com/xtgl/login_slogin.html"));
        add(left,"智慧课堂","智慧课堂",()=>Visit("https://edu.gxufl.edu.cn/login"));
        add(right,"课声","打开课声课堂",ShowRoom);
        add(right,"锁定","锁定并验证",Lock);
        add(right,"换号","退出当前账号",Switch);
        add(right,"—","最小化",()=>WindowState=WindowState.Minimized);
        add(right,"⛶","全屏或还原 · F11",Fullscreen);
        add(right,"×","关闭课声",Close);
        UI.Dock(bar,left,Dock.Left);UI.Dock(bar,right,Dock.Right);
        state.VerticalAlignment=VerticalAlignment.Center;state.TextTrimming=TextTrimming.CharacterEllipsis;
        state.Margin=new Thickness(12,0,8,0);bar.Children.Add(state);
        UI.Dock(body,bar,Dock.Top);body.Children.Add(page);
        PreviewKeyDown+=(s,e)=>{
            // Never observe character input inside web content. Forward only
            // standalone function keys from the signed-in first-party page.
            int key=AssistantKeys.Code(e);
            if(!locked && !resetting && !quitting && room!=null && IsSignedIn && IsActive &&
                !e.Handled && Keyboard.Modifiers==ModifierKeys.None && key>=112 && key<=135 &&
                key!=122 && key!=123 && Web!=null && Official(Web.Source) && room.AcceptsShortcut(key)){
                e.Handled=true;
                if(!e.IsRepeat){
                    var target=room;int stamp=epoch;
                    Dispatcher.BeginInvoke(new Action(()=>{
                        if(epoch!=stamp || room!=target || locked || !IsActive || Web==null || !Official(Web.Source) ||
                            !target.AcceptsShortcut(key))return;
                        ShowRoom();target.Launch();
                    }));
                }
                return;
            }
            if(e.Key==Key.F11){Fullscreen();e.Handled=true;}
            if(e.Key==Key.Escape && full){Fullscreen();e.Handled=true;}
        };
        Loaded+=(s,e)=>{if(!full)Fullscreen();};
    }
    void Reveal(){
        gate.Visibility=Visibility.Collapsed;body.Visibility=Visibility.Visible;hint.Text="";
        if(view!=null)view.Focus();
    }
    void StopMessages(){navigation++;channels.Clear();}
    async void Receive(object sender,CoreWebView2WebMessageReceivedEventArgs e){
        var web=Web;
        if(!IsSignedIn || room==null || locked || !Official(e.Source) || web==null || e.Source!=web.Source)return;
        var uri=new Uri(e.Source);
        string source=e.Source;
        string raw=e.WebMessageAsJson;
        if(raw.Length>4096)return;
        var cancel=Regex.Match(raw,"^\\{\"cancel\":\"([a-f0-9]{32})\"\\}$");
        if(cancel.Success){channels.Remove(cancel.Groups[1].Value);return;}
        Json q;
        try{q=CompanionWire.Request(raw);}catch{return;}
        string op=(string)q["op"],id=(string)q["channel"];
        bool tools=uri.AbsolutePath=="/tools" || uri.AbsolutePath=="/manage/library/tools";
        if(tools){
            if((op!="resource" && op!="hello") || !Regex.IsMatch(uri.Query,@"[?&]tool=[0-9a-f]{32}(?:&|$)"))return;
        }else{
            if(!Regex.IsMatch(uri.AbsolutePath,@"^/classroom/[1-9][0-9]*$") || op=="resource" ||
                (op!="hello" && (!q.ContainsKey("offering") || "/classroom/"+q["offering"]!=uri.AbsolutePath)))return;
        }
        if(channels.Count>=8 || !channels.Add(id))return;
        int ticket=navigation;
        Func<bool> current=()=>ticket==navigation && !locked && web==Web && channels.Contains(id) && IsSignedIn;
        try {
            string reply;
            if(op!="hello" && op!="lessonCheck" && op!="locate")ShowRoom();
            try{reply=await room.FromBrowser(q,current);}catch{reply=CompanionWire.Reply(q,"retry");}
            if(current() && source==web.Source)web.PostWebMessageAsJson(reply);
        }catch(InvalidOperationException){}
        finally{channels.Remove(id);}
    }
    async Task Enter(Json result,string[] legacy){
        if(!Equals(result["public_device"],true))throw new SecurityException();
        string access=legacy==null?(string)result["access"]:null;
        result.Remove("access");result.Remove("setup");
        int version=epoch;
        deviceToken=(string)result["token"];
        hint.Text="正在打开课堂…";
        var w=new WebView2{CreationProperties=new CoreWebView2CreationProperties{
            BrowserExecutableFolder=Path.Combine(Base,"Chromium"),
            UserDataFolder=Path.Combine(Home,"Browser"),IsInPrivateModeEnabled=true,
            ProfileName="session"+Guid.NewGuid().ToString("N")
        }};
        view=w;page.Children.Add(w);
        await w.EnsureCoreWebView2Async(null);
        if(version!=epoch)return;
        var web=w.CoreWebView2;
        web.Settings.UserAgent=web.Settings.UserAgent+" ClassEchoStation/1.25.0";
        web.Settings.IsGeneralAutofillEnabled=false;
        web.Settings.IsPasswordAutosaveEnabled=false;
        web.Settings.AreDevToolsEnabled=false;
        web.Settings.AreHostObjectsAllowed=false;
        web.Settings.IsWebMessageEnabled=true;
        web.Settings.IsStatusBarEnabled=false;
        web.Settings.IsBuiltInErrorPageEnabled=true;
        web.NavigationStarting+=(s,e)=>{
            StopMessages();
            Uri uri;
            if(!Uri.TryCreate(e.Uri,UriKind.Absolute,out uri) || !Allowed(uri)){
                e.Cancel=true;state.Text="仅支持平台与校园站点";return;
            }
            if(Official(e.Uri) && (uri.AbsolutePath.TrimEnd('/')=="/logout" || uri.AbsolutePath=="/student/logout" || uri.AbsolutePath=="/teacher/logout")){
                e.Cancel=true;Dispatcher.BeginInvoke(new Action(Switch));return;
            }
            state.Text=uri.Host;
        };
        web.NewWindowRequested+=(s,e)=>{
            e.Handled=true;Uri u;
            if(Uri.TryCreate(e.Uri,UriKind.Absolute,out u) && Allowed(u))Dispatcher.BeginInvoke(new Action(()=>Visit(u.AbsoluteUri)));
            else state.Text="已阻止外部页面";
        };
        web.NavigationCompleted+=(s,e)=>{
            if(web!=Web || locked || resetting)return;
            if(!e.IsSuccess){state.Text="加载失败，请刷新";return;}
            if(Official(web.Source) && Regex.IsMatch(new Uri(web.Source).AbsolutePath,@"^/(teacher/|student/)?login/?$")){
                Dispatcher.BeginInvoke(new Action(Switch));return;
            }
            state.Text=new Uri(web.Source).Host;
        };
        web.WebMessageReceived+=Receive;
        web.PermissionRequested+=(s,e)=>{
            if(web!=Web || locked || !IsSignedIn || !Official(e.Uri))e.State=CoreWebView2PermissionState.Deny;
            e.SavesInProfile=false;
        };
        web.DownloadStarting+=(s,e)=>{if(web!=Web || locked || !IsSignedIn)e.Cancel=true;};
        web.ProcessFailed+=(s,e)=>{if(web==Web && e.ProcessFailedKind==CoreWebView2ProcessFailedKind.BrowserProcessExited)
            Dispatcher.BeginInvoke(new Action(Switch));};
        string script;
        using(var f=typeof(StudyBrowser).Assembly.GetManifestResourceStream("BrowserBridge"))
        using(var r=new StreamReader(f))script=r.ReadToEnd();
        await web.AddScriptToExecuteOnDocumentCreatedAsync(script+"\n"+LegacySidebar);
        if(version!=epoch)return;
        if(legacy==null){
            var cookies=web.CookieManager;
            var auth=cookies.CreateCookie("access_token",access,new Uri(Platform).Host,"/");
            auth.IsHttpOnly=true;auth.IsSecure=true;auth.SameSite=CoreWebView2CookieSameSiteKind.Lax;
            cookies.AddOrUpdateCookie(auth);
        }
        var desk=room=new ClassroomWindow(api){WindowStartupLocation=WindowStartupLocation.CenterScreen};
        desk.ClassroomInteractionPage=offering=>{
            // A successful unlock retains this exact desk and browser but rolls epoch.
            // A switch replaces both objects. Never navigate while locked or resetting.
            if(room!=desk || web!=Web || locked || resetting || quitting || !IsSignedIn || offering<=0)return false;
            Visit(Platform+"/classroom/"+offering+"?tab=interaction");Raise();return true;
        };
        desk.SignedOut=()=>Dispatcher.BeginInvoke(new Action(()=>{if(room==desk)Switch();}));
        desk.Closing+=(s,e)=>{if(room==desk && !quitting){e.Cancel=true;desk.Hide();}};
        desk.Closed+=(s,e)=>{if(room==desk&&!quitting)Switch();};
        desk.Opacity=0;desk.ShowInTaskbar=false;desk.ShowActivated=false;
        desk.Show();desk.Hide();desk.Opacity=1;desk.ShowInTaskbar=true;
        await desk.Attach(result);
        if(version!=epoch)return;
        pending=null;Reveal();
        if(legacy==null)web.Navigate(Platform+"/");
        else {
            string fields="identifier="+Uri.EscapeDataString(legacy[1])+"&password="+Uri.EscapeDataString(legacy[2]);
            var req=web.Environment.CreateWebResourceRequest(Platform+"/"+legacy[0]+"/login","POST",
                new MemoryStream(Encoding.UTF8.GetBytes(fields)),"Content-Type: application/x-www-form-urlencoded\r\n");
            Array.Clear(legacy,0,legacy.Length);web.NavigateWithWebResourceRequest(req);
        }
        if(openRoom)ShowRoom();else Raise();
    }
    async Task Revoke(Json value){
        try{await api.Call("device/logout",new Json(),(string)value["token"]);}catch{}
    }
    async void Switch(){
        if(resetting || quitting)return;
        await Reset(false);
        Form(File.Exists(Saved)?"pin":"password");
        Raise();
    }
    async Task Reset(bool final){
        if(resetting)return;
        resetting=true;epoch++;StopMessages();
        locked=false;first=null;account.Clear();password.Clear();deviceToken=null;role.SelectedIndex=0;
        ClearCode();hidden.Clear();
        body.Visibility=Visibility.Collapsed;gate.Visibility=Visibility.Visible;
        panel.Children.Clear();hint.Text="正在退出…";Add(hint);
        var old=view;view=null;
        if(old!=null){
            try{if(old.CoreWebView2!=null){
                old.CoreWebView2.CookieManager.DeleteAllCookies();
                old.CoreWebView2.Profile.Delete();
            }}catch{}
            page.Children.Remove(old);old.Dispose();
        }
        var desk=room;
        room=null;
        if(desk!=null){
            desk.DetachStation();
            try{desk.Close();}catch(InvalidOperationException){}
            await desk.Drain();
        }
        if(pending!=null)await Task.WhenAny(Revoke(pending),Task.Delay(2500));
        pending=null;resetting=false;busy=false;
    }
}
}
