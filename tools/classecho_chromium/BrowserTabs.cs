using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Input;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.Wpf;

namespace ClassEcho {
internal sealed partial class StudyBrowser {
    const int TabLimit=16;
    const string Baidu="https://www.baidu.com/", Bing="https://www.bing.com/";
    // Only simplify Bing's landing page. Never touch search results, sign-in or consent dialogs.
    const string SimpleBing=@"(() => {
        if (location.protocol!=='https:' || !['www.bing.com','cn.bing.com'].includes(location.hostname)
            || location.pathname!=='/' || !document.head || !document.querySelector('#sb_form')) return;
        const style=document.createElement('style');
        style.textContent='#bnp_hflyout + .news, #b_content .news, #news, #newscontainer, #bottom_row, .hp_body .hp_trivia, .hp_body .hp_reach, .hp_body .musCard, .hp_body .hp_news, .hp_body .hp_sw_logo + .trending { display:none!important }';
        document.head.appendChild(style);
    })()";
    sealed class Sheet {
        internal WebView2 View;
        internal Floating Float;
        internal CoreWebView2Frame Slide;
        internal int Generation;
        internal readonly HashSet<string> Channels=new HashSet<string>();
        internal readonly List<CoreWebView2Frame> Frames=new List<CoreWebView2Frame>();
        internal Border Chip;
        internal TextBlock Caption;
        internal Button Pick;
        internal string Title="新标签",Notice="正在加载…",Url="",Mode="",Draft="";
        internal bool Loading=true,Failed,Checking;
        internal ulong Navigation;
        internal readonly PageStudy Study=new PageStudy();
        internal readonly InkCanvas Paper=new InkCanvas{Background=UI.B("#FFFFFF"),MinHeight=160};
        internal readonly List<System.Windows.Ink.StrokeCollectionChangedEventArgs> Undo=new List<System.Windows.Ink.StrokeCollectionChangedEventArgs>();
        internal bool Undoing,SimpleHome;
    }
    readonly List<Sheet> tabs=new List<Sheet>();
    readonly StackPanel strip=new StackPanel{Orientation=Orientation.Horizontal};
    readonly ScrollViewer overflow=new ScrollViewer{HorizontalScrollBarVisibility=ScrollBarVisibility.Hidden,
        VerticalScrollBarVisibility=ScrollBarVisibility.Disabled,Content=null};
    readonly TextBox address=new TextBox{MinHeight=32,MaxLength=8192,IsUndoEnabled=false,VerticalContentAlignment=VerticalAlignment.Center,
        Padding=new Thickness(9,3,9,3),Margin=new Thickness(6,0,8,0)};
    readonly Border tools=new Border{BorderBrush=UI.B("#DFE7E1"),Background=UI.B("#F8FAF8"),
        BorderThickness=new Thickness(1,0,0,0),Padding=new Thickness(12),Visibility=Visibility.Collapsed};
    Sheet active;
    Button goBack,goForward,addTab;
    Button switcher;
    readonly ContextMenu tabMenu=new ContextMenu{MaxWidth=350,MaxHeight=360};
    string profile,homepage=Baidu;
    bool typing;
    bool Ready {get{return IsSignedIn && !locked && !resetting && !quitting;}}
    static string CleanTitle(string raw) {
        string title=Regex.Replace(raw??"", @"[\p{Cc}\p{Cf}\s]+"," ").Trim();
        return title.Length>160?title.Substring(0,Char.IsHighSurrogate(title[159])?159:160)+"…":title;
    }
    static string Destination(string raw) {
        string text=(raw??"").Trim();
        if(text.Length==0 || text.Length>8192 || Regex.IsMatch(text,@"[\x00-\x1f\\]"))return null;
        if(!text.Contains("://")){
            if(Regex.IsMatch(text,@"^[A-Za-z][A-Za-z0-9+.-]*:") && !Regex.IsMatch(text,@"^[^:/]+:\d+(/|$)"))return null;
            if(Regex.IsMatch(text,@"\s") || (!text.Split('/')[0].Contains(".") && !text.StartsWith("localhost")))
                return "https://www.baidu.com/s?wd="+Uri.EscapeDataString(text);
            text="https://"+text;
        }
        Uri uri;
        if(!Uri.TryCreate(text,UriKind.Absolute,out uri) || !Allowed(uri) || uri.AbsoluteUri.Length>8192)return null;
        return uri.AbsoluteUri;
    }
    Button Small(string text,string tooltip,Action fn,bool main=false){
        var btn=Action(text,fn,main);
        btn.MinHeight=32;btn.MinWidth=32;btn.Padding=new Thickness(9,3,9,3);
        btn.Margin=new Thickness(2,0,2,0);btn.ToolTip=tooltip;
        AutomationProperties.SetName(btn,tooltip);
        return btn;
    }
    Button Tool(IconKind icon,string tip,Action click){
        var btn=ClassroomUi.Tap(icon,tip,click);
        btn.Width=32;btn.Height=32;btn.MinWidth=30;btn.MinHeight=30;btn.Margin=new Thickness(1,0,1,0);
        AutomationProperties.SetName(btn,tip);
        return btn;
    }
    static StackPanel Row(){return new StackPanel{Orientation=Orientation.Horizontal};}
    void ShowTabs(){
        if(!Ready)return;
        tabMenu.Items.Clear();
        foreach(var item in tabs){
            var tab=item;
            var name=new TextBlock{Text=tab.Title,MaxWidth=270,TextTrimming=TextTrimming.CharacterEllipsis};
            var option=new MenuItem{Header=name,ToolTip=tab.Title,IsChecked=tab==active,MinHeight=32};
            AutomationProperties.SetName(option,tab.Title);
            option.Click+=(s,e)=>{if(Ready)SelectTab(tab);};
            tabMenu.Items.Add(option);
        }
        tabMenu.PlacementTarget=switcher;
        tabMenu.Placement=System.Windows.Controls.Primitives.PlacementMode.Bottom;
        tabMenu.IsOpen=true;
    }
    void LoadHome(){
        homepage=Baidu;
        try{if(File.ReadAllText(Path.Combine(Home,"newtab"))=="bing")homepage=Bing;}catch(IOException){}catch(UnauthorizedAccessException){}
    }
    void BuildChrome(){
        LoadHome();ReadWindowLimit();
        var top=new DockPanel{Margin=new Thickness(10,5,9,3)};
        var window=Row();
        switcher=Tool(IconKind.ChevronDown,"所有标签页",ShowTabs);
        window.Children.Add(switcher);
        tabMenu.Closed+=(s,e)=>tabMenu.Items.Clear();
        window.Children.Add(Small("—","最小化",()=>WindowState=WindowState.Minimized));
        window.Children.Add(Tool(IconKind.Compress,"全屏或还原 · F11",Fullscreen));
        window.Children.Add(Small("×","关闭课声",Close));
        UI.Dock(top,window,Dock.Right);
        addTab=Small("+","新标签页 · Ctrl+T",()=>NewTab(homepage));
        addTab.FontSize=20;
        // The plus stays next to the last tab until overflow, then pins to the right.
        var tray=new Grid();
        tray.ColumnDefinitions.Add(new ColumnDefinition{Width=GridLength.Auto});
        tray.ColumnDefinitions.Add(new ColumnDefinition{Width=GridLength.Auto});
        tray.HorizontalAlignment=HorizontalAlignment.Left;
        overflow.Content=strip;
        overflow.PreviewMouseWheel+=(s,e)=>{overflow.ScrollToHorizontalOffset(overflow.HorizontalOffset-e.Delta);e.Handled=true;};
        Grid.SetColumn(addTab,1);
        tray.Children.Add(overflow);tray.Children.Add(addTab);top.Children.Add(tray);
        top.SizeChanged+=(s,e)=>{
            overflow.MaxWidth=Math.Max(32,top.ActualWidth-window.ActualWidth-52);
            Dispatcher.BeginInvoke(new Action(()=>{if(active!=null && Ready)active.Chip.BringIntoView();}));
        };
        UI.Dock(body,top,Dock.Top);
        var bar=new DockPanel{Margin=new Thickness(10,2,10,6)};
        var nav=Row();
        goBack=Tool(IconKind.ChevronLeft,"后退",()=>{if(Web!=null && Web.CanGoBack)Web.GoBack();});
        goForward=Tool(IconKind.ChevronRight,"前进",()=>{if(Web!=null && Web.CanGoForward)Web.GoForward();});
        nav.Children.Add(goBack);nav.Children.Add(goForward);
        nav.Children.Add(Tool(IconKind.Refresh,"刷新 · Ctrl+R",()=>ReloadPage(active)));
        nav.Children.Add(Tool(IconKind.GridHome,"LanShare 首页",()=>Visit(Platform+"/")));
        UI.Dock(bar,nav,Dock.Left);
        var commands=Row();
        commands.Children.Add(Small("教务","教务系统",()=>Visit("https://jwxt.gxufl.com/xtgl/login_slogin.html")));
        commands.Children.Add(Small("智慧课堂","智慧课堂",()=>Visit("https://edu.gxufl.edu.cn/login")));
        commands.Children.Add(Small("课声","打开课声课堂",ShowRoom,true));
        commands.Children.Add(Tool(IconKind.Lock,"锁定并验证",Lock));
        commands.Children.Add(Tool(IconKind.Settings,"浏览器设置",()=>Toggle("settings")));
        commands.Children.Add(Tool(IconKind.Power,"退出当前账号",Switch));
        UI.Dock(bar,commands,Dock.Right);
        AutomationProperties.SetName(address,"网页地址或百度搜索");
        address.ToolTip="输入网址或搜索词 · Ctrl+L";
        address.GotKeyboardFocus+=(s,e)=>{typing=true;address.SelectAll();};
        address.LostKeyboardFocus+=(s,e)=>{typing=false;SyncBar();};
        address.PreviewKeyDown+=(s,e)=>{
            if(e.Key==Key.Escape){typing=false;SyncBar();if(view!=null)view.Focus();e.Handled=true;}
            if(e.Key!=Key.Enter)return;
            e.Handled=true;
            string url=Destination(address.Text);
            if(url==null){state.Text="请输入有效的 HTTP 或 HTTPS 地址";address.SelectAll();return;}
            if(Web==null)return;
            typing=false;view.Focus();Visit(url);
        };
        bar.Children.Add(address);UI.Dock(body,bar,Dock.Top);
        UI.Dock(body,progress,Dock.Top);
        var foot=new DockPanel{Margin=new Thickness(14,4,10,5)};
        var actions=Row();
        actions.Children.Add(Tool(IconKind.Edit,"书写板",()=>Toggle("ink")));
        actions.Children.Add(Small("问 AI","询问当前网页",()=>Toggle("chat"),true));
        UI.Dock(foot,actions,Dock.Right);
        state.VerticalAlignment=VerticalAlignment.Center;state.TextTrimming=TextTrimming.CharacterEllipsis;
        foot.Children.Add(state);UI.Dock(body,foot,Dock.Bottom);
        UI.Dock(body,tools,Dock.Right);body.Children.Add(page);
        var more=Tool(IconKind.ChevronDown,"更多浏览器操作",()=>{});
        var menu=new ContextMenu();
        foreach(var item in new[]{commands.Children[0],commands.Children[1],commands.Children[4],commands.Children[5],nav.Children[3]}){
            var button=(Button)item;
            var entry=new MenuItem{Header=button.ToolTip};
            entry.Click+=(s,e)=>button.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            menu.Items.Add(entry);
        }
        more.Click+=(s,e)=>{menu.PlacementTarget=more;menu.IsOpen=true;};
        commands.Children.Add(more);
        body.SizeChanged+=(s,e)=>{
            double width=body.ActualWidth;
            bool compact=width<760;
            more.Visibility=compact?Visibility.Visible:Visibility.Collapsed;
            foreach(int i in new[]{0,1,4,5})commands.Children[i].Visibility=compact?Visibility.Collapsed:Visibility.Visible;
            nav.Children[3].Visibility=compact?Visibility.Collapsed:Visibility.Visible;
            goForward.Visibility=width<450?Visibility.Collapsed:Visibility.Visible;
            FitTools(tools,width,body.ActualHeight);
        };
    }
    bool HandleShortcut(KeyEventArgs e){
        if(!Ready || busy)return false;
        var keys=Keyboard.Modifiers;
        if(keys!=ModifierKeys.Control && keys!=(ModifierKeys.Control|ModifierKeys.Shift))return false;
        if(e.Key==Key.Tab && active!=null)SelectTab(tabs[(tabs.IndexOf(active)+(keys==ModifierKeys.Control?1:-1)+tabs.Count)%tabs.Count]);
        else if(keys!=ModifierKeys.Control)return false;
        else if(e.Key==Key.L){address.Focus();address.SelectAll();}
        else if(e.Key==Key.T){if(!e.IsRepeat)NewTab(homepage);}
        else if(e.Key==Key.W){if(!e.IsRepeat && active!=null)CloseTab(active);}
        else if(e.Key==Key.R && Web!=null)ReloadPage(active);
        else return false;
        e.Handled=true;return true;
    }
    void SyncBar(){
        if(active==null)return;
        if(!typing && address.Text!=active.Url){address.Text=active.Url;address.ScrollToHome();}
        address.ToolTip=active.Url==""?"输入网址或搜索词 · Ctrl+L":active.Url;
        state.Text=active.Notice;
        SetProgress(progress,active.Loading);
        goBack.IsEnabled=Web!=null && Web.CanGoBack;goForward.IsEnabled=Web!=null && Web.CanGoForward;
        address.IsEnabled=Web!=null;
    }
    void AddChip(Sheet tab){
        var dock=new DockPanel();
        UI.Dock(dock,Tool(IconKind.OpenExternal,"拆为浮窗",()=>Detach(tab)),Dock.Right);
        var close=Tool(IconKind.CrossCircle,"关闭标签",()=>CloseTab(tab));
        UI.Dock(dock,close,Dock.Right);
        var pick=tab.Pick=Small("","切换标签",()=>SelectTab(tab));
        pick.Style=(Style)FindResource("OutlineButton");
        pick.HorizontalContentAlignment=HorizontalAlignment.Left;
        pick.Content=tab.Caption=UI.T("正在打开…",13,"#435B51");
        tab.Caption.TextTrimming=TextTrimming.CharacterEllipsis;
        tab.Caption.MaxWidth=123;
        dock.Children.Add(pick);
        tab.Chip=new Border{Child=dock,Margin=new Thickness(1,0,2,0),CornerRadius=new CornerRadius(10),Padding=new Thickness(2),Width=209};
        tab.Chip.PreviewMouseDown+=(s,e)=>{if(e.ChangedButton==MouseButton.Middle){e.Handled=true;CloseTab(tab);}};
        strip.Children.Add(tab.Chip);
    }
    void TitleFor(Sheet tab){
        string title=CleanTitle(tab.View.CoreWebView2.DocumentTitle);
        Uri u;
        if(title=="" && Uri.TryCreate(tab.Url,UriKind.Absolute,out u))title=u.Host;
        tab.Title=title.Length>0?title:"新标签";
        if(tab.Float!=null)tab.Float.Host.Title=tab.Title+" · 课声";
        tab.Caption.Text=tab.Title;tab.Pick.ToolTip=tab.Title;
        AutomationProperties.SetName(tab.Pick,tab.Title);
    }
    void SelectTab(Sheet tab){
        if(!tabs.Contains(tab))return;
        if(active!=tab){
            InterruptBridge(active);
            if(active!=null){
                active.Study.Cancel();active.View.Visibility=Visibility.Collapsed;
                active.Chip.Background=null;active.Pick.Style=(Style)FindResource("OutlineButton");
                active.Caption.Foreground=UI.B("#435B51");active.Caption.FontWeight=FontWeights.Normal;
            }
            tools.Child=null;active=tab;typing=false;
            tab.View.Visibility=Visibility.Visible;tab.Chip.Background=UI.B("#D2E8DD");
            tab.Caption.Foreground=UI.B("#154D3A");tab.Caption.FontWeight=FontWeights.SemiBold;
            tab.Pick.Style=(Style)FindResource("SoftAccentButton");
            RenderTools();SyncBar();
        }
        Dispatcher.BeginInvoke(new Action(()=>{
            if(active!=tab || !Ready)return;
            tab.Chip.BringIntoView();
            // Detaching selects the underlying tab before showing the floating WebView.
            if(IsActive && !typing)tab.View.Focus();
        }));
    }
    async void CloseTab(Sheet tab){
        if(!await MayDiscard(tab,"关闭标签页"))return;
        int i=tabs.IndexOf(tab);
        if(i<0 || !Ready)return;
        if(tabs.Count==1)NewTab(homepage);
        if(tabs.Count==1)return;
        if(tab==active)SelectTab(tabs[i+1<tabs.Count?i+1:i-1]);
        RemoveTab(tab);
    }
    void RemoveTab(Sheet tab){
        InterruptBridge(tab);tab.Study.Cancel();tabs.Remove(tab);strip.Children.Remove(tab.Chip);
        page.Children.Remove(tab.View);tab.View.Dispose();
        addTab.IsEnabled=tabs.Count<TabLimit;
    }
    void DisposeTabs(){
        tabMenu.IsOpen=false;
        SetProgress(progress,false);
        var old=Pages().ToArray();active=null;profile=null;typing=false;
        tools.Child=null;tools.Visibility=Visibility.Collapsed;address.Clear();address.ToolTip=null;state.Text="";LoadHome();
        var web=old.Select(t=>t.View.CoreWebView2).FirstOrDefault(w=>w!=null);
        try{if(web!=null){web.CookieManager.DeleteAllCookies();web.Profile.Delete();}}catch(InvalidOperationException){}catch(System.Runtime.InteropServices.COMException){}
        foreach(var t in old){if(t.Float!=null)Dismiss(t,false);else RemoveTab(t);}
    }
    async void NewTab(string url){
        if(!Ready)return;
        if(tabs.Count>=TabLimit){state.Text="标签已满，请先关闭一页";return;}
        try{await OpenTab(url);}
        catch{if(Ready)state.Text="新标签未打开，请重试";}
    }
    async Task<Sheet> OpenTab(string url,bool floating=false){
        var tab=new Sheet{SimpleHome=url==Bing,View=new WebView2{CreationProperties=new CoreWebView2CreationProperties{
            BrowserExecutableFolder=Path.Combine(Base,"Chromium"),UserDataFolder=Path.Combine(Home,"Browser"),
            IsInPrivateModeEnabled=true,ProfileName=profile
        }}};
        var w=tab.View;
        try{
            AddChip(tab);
            if(floating){strip.Children.Remove(tab.Chip);ShowFloat(tab);}
            else {tabs.Add(tab);page.Children.Add(w);SelectTab(tab);addTab.IsEnabled=tabs.Count<TabLimit;}
            await w.EnsureCoreWebView2Async(null);
            if(!ContainsPage(tab))return null;
            var web=w.CoreWebView2;
            Configure(tab,web);
            string script;
            using(var f=typeof(StudyBrowser).Assembly.GetManifestResourceStream("BrowserBridge"))
            using(var r=new StreamReader(f))script=r.ReadToEnd();
            using(var f=typeof(StudyBrowser).Assembly.GetManifestResourceStream("LinkRouting"))
            using(var r=new StreamReader(f))script+="\n"+r.ReadToEnd().Replace("__CLASSROOM__",Platform);
            await web.AddScriptToExecuteOnDocumentCreatedAsync(script+"\n"+LegacySidebar);
            if(!ContainsPage(tab))return null;
            UpdateChrome(tab);
            if(url!=null)web.Navigate(url);
            return tab;
        }catch{
            if(tab.Float!=null)Dismiss(tab,false);
            else if(tabs.Contains(tab)){
                if(tab==active && tabs.Count>1)SelectTab(tabs.First(x=>x!=tab));
                if(tabs.Count>1)RemoveTab(tab);
                else if(url!=null)Switch();
            }
            throw;
        }
    }
    void Configure(Sheet t,CoreWebView2 web){
        web.Settings.UserAgent+=" ClassEchoStation/"+typeof(StudyBrowser).Assembly.GetName().Version.ToString(3);
        web.Settings.IsGeneralAutofillEnabled=false;
        web.Settings.IsPasswordAutosaveEnabled=false;
        web.Settings.AreDevToolsEnabled=false;
        web.Settings.AreHostObjectsAllowed=false;
        web.Settings.IsWebMessageEnabled=true;
        web.Settings.IsStatusBarEnabled=false;
        web.Settings.IsBuiltInErrorPageEnabled=true;
        web.NavigationStarting+=(s,e)=>{
            Uri u;
            if(!ContainsPage(t) || !Uri.TryCreate(e.Uri,UriKind.Absolute,out u) || !Allowed(u)){
                e.Cancel=true;Notify(t,"已阻止非网页链接");return;
            }
            if(Official(e.Uri) && Regex.IsMatch(u.AbsolutePath,@"^/(teacher/|student/)?logout/?$")){
                e.Cancel=true;Dispatcher.BeginInvoke(new Action(()=>{if(ContainsPage(t))Switch();}));return;
            }
            InterruptBridge(t);
            t.Slide=null;BeforeNavigation(t,e);
            t.Navigation=e.NavigationId;t.Loading=true;t.Failed=false;t.Notice="正在加载 · "+u.Host;
            UpdateChrome(t);
        };
        web.SourceChanged+=(s,e)=>{
            if(!ContainsPage(t))return;
            if(!e.IsNewDocument && t.Url!=web.Source){InterruptBridge(t);ResetQuestion(t);}
            t.Url=web.Source;
            UpdateChrome(t);
        };
        web.DocumentTitleChanged+=(s,e)=>{if(ContainsPage(t))TitleFor(t);};
        web.HistoryChanged+=(s,e)=>{UpdateChrome(t);};
        web.NewWindowRequested+=(s,e)=>RoutePopup(t,web,e);
        web.DOMContentLoaded+=(s,e)=>SetWindowMode(t,null);
        web.FrameCreated+=(s,e)=>{
            var frame=e.Frame;t.Frames.Add(frame);
            frame.NavigationStarting+=(sender,args)=>{
                if(!ContainsPage(t))return;
                bool wasSlide=t.Slide==frame;
                bool slide=Material(args.Uri) && Regex.IsMatch(new Uri(args.Uri).AbsolutePath,@"^/materials/(render-content|render)/");
                if(slide)t.Slide=frame;
                else if(wasSlide)t.Slide=null;
                if(!t.Loading && (slide || wasSlide))ResetQuestion(t);
            };
            frame.Destroyed+=(sender,args)=>{
                t.Frames.Remove(frame);
                if(t.Slide==frame){t.Slide=null;if(ContainsPage(t) && !t.Loading)ResetQuestion(t);}
            };
            frame.DOMContentLoaded+=(sender,args)=>SetWindowMode(t,frame);
        };
        web.NavigationCompleted+=async(s,e)=>{
            if(!ContainsPage(t) || t.Navigation!=e.NavigationId)return;
            t.Loading=false;t.Failed=!e.IsSuccess;t.Url=web.Source;
            if(e.IsSuccess && Official(web.Source) && Regex.IsMatch(new Uri(web.Source).AbsolutePath,@"^/(teacher/|student/)?login/?$")){
                await Dispatcher.InvokeAsync(()=>{if(ContainsPage(t))Switch();});return;
            }
            Uri u=null;
            t.Notice=e.IsSuccess && Uri.TryCreate(web.Source,UriKind.Absolute,out u)?u.Host:"加载失败，请刷新";
            TitleFor(t);UpdateChrome(t);if(Displayed(t) && t.Mode=="chat")RenderTools(t);
            if(t.SimpleHome && e.IsSuccess){
                if(u==null || (u.Host!="www.bing.com" && u.Host!="cn.bing.com") || u.AbsolutePath!="/")t.SimpleHome=false;
                else try{await web.ExecuteScriptAsync(SimpleBing);}catch(InvalidOperationException){}catch(System.Runtime.InteropServices.COMException){}
            }
        };
        web.WebMessageReceived+=Receive;
        web.PermissionRequested+=(s,e)=>{
            if(!Displayed(t) || !Ready || !Official(e.Uri) || !Official(web.Source))e.State=CoreWebView2PermissionState.Deny;
            e.SavesInProfile=false;
        };
        web.DownloadStarting+=(s,e)=>{if(!Displayed(t) || !Ready)e.Cancel=true;};
        web.ProcessFailed+=(s,e)=>{
            if(!ContainsPage(t))return;
            t.Study.Cancel();
            if(e.ProcessFailedKind==CoreWebView2ProcessFailedKind.BrowserProcessExited)
                Dispatcher.BeginInvoke(new Action(()=>{if(ContainsPage(t))Switch();}));
            else if(e.ProcessFailedKind==CoreWebView2ProcessFailedKind.RenderProcessExited){
                t.Failed=true;t.Notice="页面进程已退出，请刷新";UpdateChrome(t);
            }
        };
    }
}
}
