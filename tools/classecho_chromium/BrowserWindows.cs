using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media.Animation;
using System.Windows.Threading;
using Microsoft.Web.WebView2.Core;

namespace ClassEcho {
internal sealed partial class StudyBrowser {
    sealed class Floating {
        internal readonly Window Host=new Window{
            Title="正在打开 · 课声",MinWidth=Math.Min(340,SystemParameters.WorkArea.Width),MinHeight=Math.Min(330,SystemParameters.WorkArea.Height),Width=940,Height=660,
            Background=UI.B("#F8FAF8"),ResizeMode=ResizeMode.CanResize,
            WindowStartupLocation=WindowStartupLocation.Manual
        };
        internal readonly Grid Slot=new Grid();
        internal readonly ProgressBar Progress=LoadingLine();
        internal readonly Border Tools=new Border{
            BorderThickness=new Thickness(1,0,0,0),BorderBrush=UI.B("#DFE7E1"),
            Padding=new Thickness(12),Width=315,Visibility=Visibility.Collapsed
        };
        internal readonly TextBox Url=new TextBox{
            IsUndoEnabled=false,MinHeight=32,MaxLength=8192,Margin=new Thickness(6,0,6,0),
            Padding=new Thickness(9,3,9,3),VerticalContentAlignment=VerticalAlignment.Center
        };
        internal readonly TextBlock State=UI.T("",13,"#435B51");
        internal Button Back,Forward;
        internal bool Closed,Returning;
    }
    readonly List<Sheet> floats=new List<Sheet>();
    readonly ProgressBar progress=LoadingLine();
    static ProgressBar LoadingLine(){
        var line=new ProgressBar{Height=2,MinHeight=0,BorderThickness=new Thickness(0),
            Background=UI.B("#E3F1EA"),Foreground=UI.B("#1F6B52"),Visibility=Visibility.Hidden,Value=100};
        AutomationProperties.SetName(line,"正在加载网页");
        return line;
    }
    static void SetProgress(ProgressBar line,bool running){
        line.IsIndeterminate=running && SystemParameters.ClientAreaAnimation && !SystemParameters.HighContrast;
        line.Visibility=running?Visibility.Visible:Visibility.Hidden;
    }
    int floatLimit,autoLimit,maxFloats;
    IEnumerable<Sheet> Pages(){return tabs.Concat(floats);}
    bool ContainsPage(Sheet t){return t!=null && (tabs.Contains(t)||floats.Contains(t));}
    bool Displayed(Sheet t){return t!=null && (t==active || (t.Float!=null && floats.Contains(t)));}
    static void RevealPanel(FrameworkElement element){
        if(!SystemParameters.ClientAreaAnimation || SystemParameters.HighContrast)return;
        element.BeginAnimation(OpacityProperty,new DoubleAnimation(.63,1,TimeSpan.FromMilliseconds(175)){
            EasingFunction=new CubicEase{EasingMode=EasingMode.EaseOut},FillBehavior=FillBehavior.Stop});
    }
    void ReadWindowLimit(){
        maxFloats=WindowBudget.Detect();floatLimit=autoLimit=WindowBudget.Initial(Base,maxFloats);
        try{
            int n;
            if(Int32.TryParse(File.ReadAllText(Path.Combine(Home,"float-limit")),out n) && n>=5)floatLimit=Math.Min(maxFloats,n);
        }catch(IOException){}catch(UnauthorizedAccessException){}
    }
    void WindowPreferences(StackPanel stack){
        var title=Label("自由浮窗上限");title.FontWeight=FontWeights.SemiBold;
        title.Margin=new Thickness(0,17,0,5);stack.Children.Add(title);
        var row=new DockPanel();
        var input=new TextBox{Text=floatLimit.ToString(),MinHeight=34,VerticalContentAlignment=VerticalAlignment.Center,MaxLength=10};
        AutomationProperties.SetName(input,"同时打开的浮窗数");
        var note=Label("");
        Action update=()=>note.Text="已用 "+floats.Count+" / "+floatLimit+"   ·   可设 5–"+maxFloats+" 个";
        Action<bool> save=automatic=>{
            int n=autoLimit;
            if(!automatic && (!Int32.TryParse(input.Text,out n)||n<5||n>maxFloats)){
                note.Text="请输入 5 到 "+maxFloats+" 之间的整数";input.Focus();input.SelectAll();return;
            }
            try{
                var config=Path.Combine(Home,"float-limit");
                if(automatic)File.Delete(config);else File.WriteAllText(config,n.ToString());
                floatLimit=n;input.Text=n.ToString();update();
                note.Text=(floats.Count>n?"已保存，现有浮窗保留":"已保存")+" · 上限 "+n+" 个";
            }catch(IOException){note.Text="保存失败，请重试";}catch(UnauthorizedAccessException){note.Text="没有写入权限";}
        };
        UI.Dock(row,Small("自动","使用安装时按内存计算的上限",()=>save(true)),Dock.Right);
        UI.Dock(row,Small("保存","保存本机浮窗上限",()=>save(false),true),Dock.Right);
        input.TextChanged+=(s,e)=>note.Text="待保存 · 可设 5–"+maxFloats+" 个";
        input.PreviewKeyDown+=(s,e)=>{if(e.Key==Key.Enter){e.Handled=true;save(false);}};
        row.Children.Add(input);stack.Children.Add(row);stack.Children.Add(note);update();
        stack.Children.Add(Label("Ctrl + 单击   新标签页\nAlt + 单击    自由浮窗\n最小化浮窗可放回后台标签"));
    }
    void Notify(Sheet t,string text){
        t.Notice=text;
        if(Displayed(t))UpdateChrome(t);
    }
    void UpdateChrome(Sheet t){
        if(!Displayed(t))return;
        var f=t.Float;
        if(f==null){SyncBar();return;}
        var core=t.View.CoreWebView2;
        SetProgress(f.Progress,t.Loading);
        f.State.Text=t.Notice;
        if(!f.Url.IsKeyboardFocused && f.Url.Text!=t.Url){f.Url.Text=t.Url;f.Url.ScrollToHome();}
        f.Url.ToolTip=t.Url;
        f.Url.IsEnabled=core!=null;
        f.Back.IsEnabled=core!=null && core.CanGoBack;
        f.Forward.IsEnabled=core!=null && core.CanGoForward;
    }
    static bool Material(string source){
        return Official(source) && Regex.IsMatch(new Uri(source).AbsolutePath,
            @"^/materials/(view|render-view|render-content|render|inline|raw)/");
    }
    void RoutePopup(Sheet source,CoreWebView2 web,CoreWebView2NewWindowRequestedEventArgs e){
        e.Handled=true;
        if(!Ready || !Displayed(source))return;
        Uri link;
        if(!Uri.TryCreate(e.Uri,UriKind.Absolute,out link) || !Allowed(link) || link.AbsoluteUri.Length>8192){
            Notify(source,"已阻止非网页链接");return;
        }
        var origin=e.OriginalSourceFrameInfo;
        string from=origin==null?web.Source:origin.Source;
        bool material=Material(from) && Material(web.Source) && (e.Name=="ce-material" ||
            Regex.IsMatch(new Uri(from).AbsolutePath,@"^/materials/(render-content|render|inline|raw)/"));
        bool gesture=e.IsUserInitiated;
        if(!gesture && !(Official(web.Source) && Official(from) && Official(e.Uri) && !material)){
            Notify(source,"已阻止自动弹窗");return;
        }
        bool toFloat=source.Float!=null || (e.Name!="ce-tab" && (e.Name=="ce-float" || material));
        ulong generation=source.Navigation;
        Dispatcher.BeginInvoke(new Action(()=>{
            if(!Ready || !Displayed(source) || source.Navigation!=generation)return;
            if(toFloat)OpenFloating(source,link.AbsoluteUri);
            else if(tabs.Count>=TabLimit)Notify(source,"标签已满，请先关闭一页");
            else NewTab(link.AbsoluteUri);
        }));
    }
    async void SetWindowMode(Sheet t,CoreWebView2Frame frame){
        if(!ContainsPage(t) || t.View.CoreWebView2==null)return;
        string script=t.Float==null?
            "document.documentElement?.removeAttribute('data-ce-window')":
            "document.documentElement?.setAttribute('data-ce-window','floating')";
        try{
            if(frame==null)await t.View.CoreWebView2.ExecuteScriptAsync(script);
            else await frame.ExecuteScriptAsync(script);
        }catch(InvalidOperationException){}catch(COMException){}catch(ArgumentException){}
    }
    void UpdateMode(Sheet t){
        SetWindowMode(t,null);
        foreach(var frame in t.Frames.ToArray())SetWindowMode(t,frame);
    }
    async void OpenFloating(Sheet source,string url){
        if(AdaptiveCapture.Level>=1){Notify(source,"优先录制 · 暂缓新建浮窗");return;}
        if(floats.Count>=floatLimit || tabs.Count+floats.Count>=floatLimit+TabLimit){
            if(tabs.Count<TabLimit){NewTab(url);state.Text="浮窗已满，已改用标签页";Raise();}
            else Notify(source,"浮窗和标签已满，请关闭一页");
            return;
        }
        try{await OpenTab(url,true);}
        catch{if(Ready && Displayed(source))Notify(source,"打开失败，请重试");}
    }
    void Detach(Sheet t){
        if(!Ready || !tabs.Contains(t) || t.View.CoreWebView2==null)return;
        if(AdaptiveCapture.Level>=1){state.Text="优先录制 · 暂缓拆分，当前页面已保留";return;}
        if(floats.Count>=floatLimit){state.Text="浮窗已满，可在设置中调整";return;}
        int i=tabs.IndexOf(t);
        if(tabs.Count==1)NewTab(homepage);
        if(tabs.Count<2)return;
        if(active==t)SelectTab(tabs[i+1<tabs.Count?i+1:i-1]);
        InterruptBridge(t);tabs.Remove(t);strip.Children.Remove(t.Chip);page.Children.Remove(t.View);
        addTab.IsEnabled=tabs.Count<TabLimit;
        try{ShowFloat(t);UpdateMode(t);}
        catch{
            if(t.Float!=null)Dismiss(t,true);
            if(!tabs.Contains(t))AttachTab(t,true);
            state.Text="未能拆分，已放回标签栏";
        }
    }
    void AttachTab(Sheet t,bool select){
        t.View.Visibility=Visibility.Collapsed;
        t.Chip.Background=null;t.Pick.Style=(Style)FindResource("OutlineButton");
        t.Caption.Foreground=UI.B("#435B51");t.Caption.FontWeight=FontWeights.Normal;
        tabs.Add(t);strip.Children.Add(t.Chip);page.Children.Add(t.View);
        addTab.IsEnabled=tabs.Count<TabLimit;
        UpdateMode(t);
        if(select)SelectTab(t);
        else {t.Study.Cancel();t.Chip.BringIntoView();state.Text="已收回 · "+t.Title;}
        RevealPanel(t.Chip);
    }
    void DockFloat(Sheet t,bool select){
        if(!Ready || t.Float==null)return;
        Dismiss(t,true);
        AttachTab(t,select);
        Raise();
    }
    void HideFloatingGroup(){
        // Windows remembers popups hidden by minimizing their owner. Break the
        // connection before raising the lock/login screen, even for hidden HWNDs.
        foreach(var t in floats.ToArray()){
            var host=t.Float.Host;
            host.Hide();
            host.Owner=null;
        }
    }
    void ResumeFloatingGroup(){
        foreach(var t in floats.ToArray()){
            var host=t.Float.Host;
            host.Owner=this;
            host.Show();
        }
    }
    void Dismiss(Sheet t,bool keep){
        var f=t.Float;if(f==null)return;
        floats.Remove(t);InterruptBridge(t);t.Float=null;
        hidden.Remove(f.Host);f.Tools.Child=null;f.Slot.Children.Remove(t.View);
        if(!keep){t.Study.Cancel();t.View.Dispose();}
        if(!f.Closed)f.Host.Close();
    }
    void ShowFloat(Sheet t){
        var f=t.Float=new Floating();floats.Add(t);
        var host=f.Host;
        // Sibling modeless windows stay above the browser even when the page has focus.
        // A link opened from another float must not be pinned above that float.
        host.Owner=this;
        host.Title=t.Title+" · 课声";
        var area=SystemParameters.WorkArea;
        var offset=24*((floats.Count-1)%6);
        host.Width=Math.Max(host.MinWidth,Math.Min(1020,area.Width*.78));
        host.Height=Math.Max(host.MinHeight,Math.Min(740,area.Height*.84));
        host.Left=area.Left+Math.Max(0,Math.Min(area.Width-host.Width,(area.Width-host.Width)*.5+offset));
        host.Top=area.Top+Math.Max(0,Math.Min(area.Height-host.Height,(area.Height-host.Height)*.4+offset));
        var rootPanel=new DockPanel();host.Content=rootPanel;
        var bar=new DockPanel{Margin=new Thickness(9,7,9,7)};
        var nav=Row();
        Func<CoreWebView2> core=()=>t.Float==f && Ready?t.View.CoreWebView2:null;
        nav.Children.Add(f.Back=Tool(IconKind.ChevronLeft,"后退",()=>{var w=core();if(w!=null && w.CanGoBack)w.GoBack();}));
        nav.Children.Add(f.Forward=Tool(IconKind.ChevronRight,"前进",()=>{var w=core();if(w!=null && w.CanGoForward)w.GoForward();}));
        nav.Children.Add(Tool(IconKind.Refresh,"刷新",()=>ReloadPage(t)));
        UI.Dock(bar,nav,Dock.Left);
        UI.Dock(bar,Small("放回标签","放回主窗口并切换到此页",()=>DockFloat(t,true)),Dock.Right);
        AutomationProperties.SetName(f.Url,"浮窗地址或百度搜索");
        f.Url.GotKeyboardFocus+=(s,e)=>f.Url.SelectAll();
        f.Url.LostKeyboardFocus+=(s,e)=>{if(t.Float==f)f.Url.Text=t.Url;};
        f.Url.PreviewKeyDown+=(s,e)=>{
            if(e.Key==Key.Escape){t.View.Focus();e.Handled=true;}
            if(e.Key!=Key.Enter || core()==null)return;
            e.Handled=true;
            string url=Destination(f.Url.Text);
            if(url==null){Notify(t,"地址无效，请检查网址");return;}
            t.View.Focus();core().Navigate(url);
        };
        bar.Children.Add(f.Url);UI.Dock(rootPanel,bar,Dock.Top);
        UI.Dock(rootPanel,f.Progress,Dock.Top);
        var footer=new DockPanel{Margin=new Thickness(12,5,9,6)};
        var actions=Row();
        actions.Children.Add(Tool(IconKind.Edit,"书写板",()=>Toggle(t,"ink")));
        actions.Children.Add(Small("问 AI","询问浮窗里的网页",()=>Toggle(t,"chat"),true));
        UI.Dock(footer,actions,Dock.Right);
        f.State.TextTrimming=TextTrimming.CharacterEllipsis;
        f.State.VerticalAlignment=VerticalAlignment.Center;footer.Children.Add(f.State);
        UI.Dock(rootPanel,footer,Dock.Bottom);
        UI.Dock(rootPanel,f.Tools,Dock.Right);rootPanel.Children.Add(f.Slot);
        f.Slot.Children.Add(t.View);t.View.Visibility=Visibility.Visible;
        host.SizeChanged+=(s,e)=>{
            f.Forward.Visibility=host.ActualWidth<440?Visibility.Collapsed:Visibility.Visible;
            FitTools(f.Tools,host.ActualWidth,host.ActualHeight);
        };
        bool discarding=false;
        host.Closing+=async(s,e)=>{
            if(discarding || t.Float!=f || !Ready || !ClassPage(t.Url))return;
            e.Cancel=true;
            await Dispatcher.InvokeAsync(()=>{});
            if(await MayDiscard(t,"关闭浮窗") && t.Float==f){
                discarding=true;host.Close();
            }
        };
        host.PreviewKeyDown+=(s,e)=>{
            if(!Ready || t.Float!=f)return;
            if(e.Key==Key.F11){host.WindowState=host.WindowState==WindowState.Maximized?WindowState.Normal:WindowState.Maximized;}
            else if(Keyboard.Modifiers!=ModifierKeys.Control)return;
            else if(e.Key==Key.L){f.Url.Focus();f.Url.SelectAll();}
            else if(e.Key==Key.W)host.Close();
            else if(e.Key==Key.R && core()!=null)ReloadPage(t);
            else if(e.Key==Key.T)OpenFloating(t,homepage);
            else return;
            e.Handled=true;
        };
        host.StateChanged+=(s,e)=>{
            if(host.WindowState!=WindowState.Minimized || t.Float!=f || !Ready || f.Returning)return;
            f.Returning=true;
            Dispatcher.BeginInvoke(new Action(()=>{
                f.Returning=false;
                if(Ready && t.Float==f && host.WindowState==WindowState.Minimized)DockFloat(t,false);
            }));
        };
        host.Closed+=(s,e)=>{f.Closed=true;if(t.Float==f)Dismiss(t,false);};
        RenderTools(t);UpdateChrome(t);
        host.Show();RevealPanel(bar);host.Activate();
    }
}
}
