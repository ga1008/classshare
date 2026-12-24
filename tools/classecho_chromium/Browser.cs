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
    WebView2 view {get{return active==null?null:active.View;}}
    string deviceToken;
    bool resetting,full;
    CoreWebView2 Web {get{return view==null?null:view.CoreWebView2;}}
    static bool Allowed(Uri u){
        return u!=null && u.IsAbsoluteUri && !String.IsNullOrEmpty(u.Host)
            && (u.Scheme=="https" || u.Scheme=="http") && String.IsNullOrEmpty(u.UserInfo);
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
        BuildChrome();
        PreviewKeyDown+=(s,e)=>{
            if(HandleShortcut(e))return;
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
            if(e.Key==Key.Escape && full && !e.Handled && (view==null || !view.IsKeyboardFocusWithin)){Fullscreen();e.Handled=true;}
        };
        Loaded+=(s,e)=>{if(!full)Fullscreen();};
    }
    void Reveal(){
        gate.Visibility=Visibility.Collapsed;body.Visibility=Visibility.Visible;hint.Text="";
        if(view!=null)view.Focus();
    }
    static void InterruptBridge(Sheet t){if(t!=null){t.Generation++;t.Channels.Clear();}}
    void StopMessages(){foreach(var t in Pages())InterruptBridge(t);}
    async void Receive(object sender,CoreWebView2WebMessageReceivedEventArgs e){
        var tab=Pages().FirstOrDefault(x=>Displayed(x) && sender==x.View.CoreWebView2);
        if(tab==null || !Ready)return;
        var web=tab.View.CoreWebView2;
        var channels=tab.Channels;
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
        bool v2=Equals(q["v"],2);
        if(v2 && (tools || !Front(tab) || !ScopeMatches(uri,q["lesson"]) ||
            "/classroom/"+q["offering"]!=uri.AbsolutePath))return;
        if(tools){
            if((op!="resource" && op!="hello") || !Regex.IsMatch(uri.Query,@"[?&]tool=[0-9a-f]{32}(?:&|$)"))return;
        }else{
            if(!Regex.IsMatch(uri.AbsolutePath,@"^/classroom/[1-9][0-9]*$") || op=="resource" ||
                (op!="hello" && (!q.ContainsKey("offering") || "/classroom/"+q["offering"]!=uri.AbsolutePath)))return;
        }
        if(channels.Count>=8 || !channels.Add(id))return;
        int ticket=tab.Generation;
        Func<bool> current=()=>ticket==tab.Generation && !locked && Displayed(tab) && channels.Contains(id) && IsSignedIn;
        try {
            string reply;
            if(!v2 && op!="hello" && op!="lessonCheck" && op!="locate")ShowRoom();
            try{reply=await room.FromBrowser(q,()=>current() && (!v2 || Front(tab)));}catch{reply=CompanionWire.Reply(q,"retry");}
            if(current() && source==web.Source)web.PostWebMessageAsJson(reply);
        }catch(InvalidOperationException){}
        finally{if(ticket==tab.Generation)channels.Remove(id);}
    }
    async Task Enter(Json result,string[] legacy){
        if(!Equals(result["public_device"],true))throw new SecurityException();
        string access=legacy==null?(string)result["access"]:null;
        result.Remove("access");result.Remove("setup");
        int version=epoch;
        deviceToken=(string)result["token"];
        hint.Text="正在打开课堂…";
        profile="session"+Guid.NewGuid().ToString("N");
        var firstTab=await OpenTab(null);
        if(version!=epoch)return;
        if(firstTab==null)throw new InvalidOperationException();
        var web=firstTab.View.CoreWebView2;
        if(legacy==null){
            var cookies=web.CookieManager;
            var auth=cookies.CreateCookie("access_token",access,new Uri(Platform).Host,"/");
            auth.IsHttpOnly=true;auth.IsSecure=true;auth.SameSite=CoreWebView2CookieSameSiteKind.Lax;
            cookies.AddOrUpdateCookie(auth);
        }
        var desk=room=new ClassroomWindow(api){WindowStartupLocation=WindowStartupLocation.CenterScreen};
        if(loginKeys!=null){desk.Adopt(loginKeys);loginKeys=null;}
        desk.ReturnInteractionPage=(offering,lesson)=>ReturnInteraction(desk,offering,lesson);
        desk.ClassroomInteractionPage=offering=>{
            if(room!=desk || Web==null || !Ready || offering<=0)return false;
            if(tabs.Count>=TabLimit){Raise();ShowTabs();return false;}
            NewTab(Platform+"/classroom/"+offering+"?tab=interaction");Raise();return true;
        };
        desk.SignedOut=()=>Dispatcher.BeginInvoke(new Action(()=>{if(room==desk)Switch();}));
        desk.Closing+=(s,e)=>{
            if(room!=desk || quitting || e.Cancel)return;
            e.Cancel=true;desk.Hide();
            Dispatcher.BeginInvoke(new Action(()=>{if(room==desk && !quitting)Raise();}));
        };
        desk.Closed+=(s,e)=>{if(room==desk&&!quitting)Switch();};
        desk.Opacity=0;desk.ShowInTaskbar=false;desk.ShowActivated=false;
        desk.Show();desk.Hide();desk.Opacity=1;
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
        if(quitting)return;
        if(resetting){Raise();return;}
        await Reset(false);
        if(quitting)return;
        Form(File.Exists(Saved)?"pin":"password");
        Raise();
    }
    async Task Reset(bool final){
        if(resetting)return;
        resetting=true;epoch++;StopMessages();
        if(loginKeys!=null){loginKeys.Dispose();loginKeys=null;}
        var desk=room;room=null;
        var old=pending;pending=null;
        if(desk!=null)desk.SignedOut=null;
        try{
            locked=false;paired=false;first=null;account.Clear();password.Clear();deviceToken=null;role.SelectedIndex=0;
            ClearCode();hidden.Clear();
            body.Visibility=Visibility.Collapsed;gate.Visibility=Visibility.Visible;
            panel.Children.Clear();hint.Text="正在退出…";Add(hint);
            // Restore the login host before retiring the classroom HWND or waiting for receipts.
            HideFloatingGroup();
            if(!final)Raise();
            DisposeTabs();
            if(desk!=null){
                desk.DetachStation();
                try{desk.Close();}catch(InvalidOperationException){}
                await desk.Drain();
            }
            if(old!=null)await Task.WhenAny(Revoke(old),Task.Delay(2500));
        }finally{
            resetting=false;busy=false;panel.IsEnabled=true;
            if(!final && !quitting)Raise();
        }
    }
}
}
