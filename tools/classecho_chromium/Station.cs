using System;
using System.IO;
using System.Linq;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Markup;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Animation;
using System.Windows.Automation;
using System.Windows.Threading;
using System.Security.Cryptography;
using System.Text.RegularExpressions;
using System.Runtime.InteropServices;
using Json=System.Collections.Generic.Dictionary<string,object>;

namespace ClassEcho {
internal sealed partial class ClassroomWindow {
    internal Action SignedOut;
    internal void Adopt(RecordingKeys keys){recordingKeys.Dispose();recordingKeys=keys;}
    internal async Task Attach(Json login) {
        try {await Accept(login);}
        catch(ClassroomError error) {
            if(session==null || error.Status==401 || error.Status==403)throw;
            status.Text="课表加载失败，请刷新";Schedule(20);
        }
    }
    internal Task<string> FromBrowser(Json request,Func<bool> current){return Bridge(request,current);}
    internal void DetachStation(){
        SignedOut=null;
        closed=true;timer.Stop();if(IsVisible)Hide();
        StopCompanion();Forget();
        // If a studio is flushing an encrypted segment it closes this hidden owner when done.
    }
    internal bool IsCapturing {get{return studio!=null && studio.IsCapturing;}}
    internal bool ReadyToClose(){return CloseStudio();}
}

internal sealed partial class StudyBrowser : Window {
    static readonly string Home=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"ClassEchoStation");
    static readonly string KeyFile=Path.Combine(Home,"device.bin"), Saved=Path.Combine(Home,"configured");
    static readonly string Base=AppDomain.CurrentDomain.BaseDirectory;
    readonly ClassroomApi api=new ClassroomApi();
    readonly Grid root=new Grid();
    readonly Border gate=new Border{Background=UI.B("#F3F6F3")};
    readonly StackPanel panel=new StackPanel();
    readonly TextBlock hint=UI.T("",13,"#97432C");
    readonly TextBox account=new TextBox{MaxLength=150,MinHeight=42};
    readonly LoginMemory loginMemory;
    readonly PasswordBox password=new PasswordBox{MinHeight=42,MaxLength=128};
    readonly ComboBox role=new ComboBox {ItemsSource=new[]{"学生","教师"},SelectedIndex=0,MinHeight=38};
    readonly DispatcherTimer idle=new DispatcherTimer{Interval=TimeSpan.FromSeconds(2)};
    readonly bool openRoom;
    ClassroomWindow room;
    string station,first,mode;
    Json pending;
    RecordingKeys loginKeys;
    bool busy,locked,quitting,paired;
    int errors,epoch;
    DateTime setupDeadline;
    Button submit;
    PasswordBox[] cells;
    readonly System.Collections.Generic.List<Window> hidden=new System.Collections.Generic.List<Window>();
    [StructLayout(LayoutKind.Sequential)] struct LastInput {internal uint size,tick;}
    [DllImport("user32.dll")] static extern bool GetLastInputInfo(ref LastInput data);
    static string Device() {
        Directory.CreateDirectory(Home);
        if(File.Exists(KeyFile)){
            try{
                var old=ProtectedData.Unprotect(File.ReadAllBytes(KeyFile),null,DataProtectionScope.CurrentUser);
                if(old.Length==32)return BitConverter.ToString(old).Replace("-","").ToLowerInvariant();
            }catch(CryptographicException){}
            File.Move(KeyFile,KeyFile+"."+Guid.NewGuid().ToString("N"));
        }
        // A restored C: image can leave the setup marker without its station key.
        if(File.Exists(Saved))File.Delete(Saved);
        var bytes=new byte[32];using(var rng=RandomNumberGenerator.Create())rng.GetBytes(bytes);
        var tmp=KeyFile+"."+Guid.NewGuid().ToString("N");
        File.WriteAllBytes(tmp,ProtectedData.Protect(bytes,null,DataProtectionScope.CurrentUser));
        File.Move(tmp,KeyFile);
        return BitConverter.ToString(bytes).Replace("-","").ToLowerInvariant();
    }
    [STAThread]
    public static int Main(string[] args) {
        if (AssistantFolderReader.WorkerRequest(args)) return AssistantFolderReader.Worker();
        if (AssistantSynthesis.WorkerRequest(args)) return AssistantSynthesis.Worker();
        bool firstInstance;
        string channel=@"Local\ClassEcho.Browser."+System.Diagnostics.Process.GetCurrentProcess().SessionId;
        using(var single=new Mutex(true,channel,out firstInstance))
        using(var bring=new EventWaitHandle(false,EventResetMode.AutoReset,channel+".open"))
        using(var tool=new EventWaitHandle(false,EventResetMode.AutoReset,channel+".room")) {
            bool classroom=args.Contains("--classroom");
            if(!firstInstance){(classroom?tool:bring).Set();return 0;}
            try{
                var app=new EchoApp{ShutdownMode=ShutdownMode.OnMainWindowClose};
                using(var f=typeof(EchoApp).Assembly.GetManifestResourceStream("Theme.xaml"))
                    app.Resources.MergedDictionaries.Add((ResourceDictionary)XamlReader.Load(f));
                var shell=new StudyBrowser(classroom);
                app.MainWindow=shell;
                var timer=new DispatcherTimer(DispatcherPriority.Normal){Interval=TimeSpan.FromMilliseconds(220)};
                timer.Tick+=(s,e)=>{
                    if(bring.WaitOne(0))shell.ActivateShortcut(false);
                    if(tool.WaitOne(0))shell.ActivateShortcut(true);
                };
                timer.Start();
                try{return app.Run(shell);}finally{timer.Stop();}
            } catch(Exception e) {
                MessageBox.Show("课声启动失败，请重新安装。\n"+e.GetType().Name,"课声");return 1;
            }
        }
    }
    void ActivateShortcut(bool classroom){
        if(quitting)return;
        if(classroom && Ready && room!=null)ShowRoom();else Raise();
    }
    void Raise(){
        if(quitting)return;
        if(!IsVisible)Show();
        if(WindowState==WindowState.Minimized)WindowState=full?WindowState.Maximized:WindowState.Normal;
        Activate();
        if(gate.IsVisible && !resetting && !busy){
            if(mode=="password")loginMemory.Focus();
            else if(cells!=null && cells.Length>0)cells[0].Focus();
        }
    }
    void ShowRoom(){
        if(!Ready || room==null){Raise();return;}
        if(!room.ShowInTaskbar)room.ShowInTaskbar=true;
        room.ShowActivated=true;
        if(!room.IsVisible)room.Show();
        if(room.WindowState==WindowState.Minimized)room.WindowState=WindowState.Normal;
        room.Activate();
    }
    bool IsSignedIn {get{return gate.Visibility!=Visibility.Visible;}}
    StudyBrowser(bool launchRoom){
        openRoom=launchRoom;
        station=Device();
        Title="课声 · 课堂浏览器";
        WindowState=WindowState.Maximized;WindowStartupLocation=WindowStartupLocation.CenterScreen;
        Width=1100;Height=750;MinWidth=Math.Min(360,SystemParameters.WorkArea.Width);MinHeight=Math.Min(360,SystemParameters.WorkArea.Height);Content=root;
        InitBrowser();
        root.Children.Add(gate);
        var card = new Border { Width=410, Margin=new Thickness(20),Padding=new Thickness(31,26,31,22),
            CornerRadius=new CornerRadius(22), Background=UI.B("#FFFFFF"),BorderThickness=new Thickness(1),
            BorderBrush=UI.B("#DFE7E1"), Child=panel, HorizontalAlignment=HorizontalAlignment.Center,
            VerticalAlignment=VerticalAlignment.Center };
        var backdrop=new Grid();
        var controls=new StackPanel{Orientation=Orientation.Horizontal,HorizontalAlignment=HorizontalAlignment.Right,
            VerticalAlignment=VerticalAlignment.Top,Margin=new Thickness(10,5,10,0)};
        foreach(var label in new[]{"—","×"}){
            var button=Action(label,()=>{if(label=="×")Close();else WindowState=WindowState.Minimized;});
            button.ToolTip=label=="×"?"退出课声":"最小化";button.MinWidth=38;button.MinHeight=32;
            button.Padding=new Thickness(7,2,7,2);button.Margin=new Thickness(3,4,3,4);
            AutomationProperties.SetName(button,(string)button.ToolTip);controls.Children.Add(button);
        }
        backdrop.Children.Add(new ScrollViewer{Content=card,VerticalScrollBarVisibility=ScrollBarVisibility.Auto,Margin=new Thickness(0,46,0,8)});
        backdrop.Children.Add(controls);gate.Child=backdrop;
        StyleSecret(password);
        password.Padding=new Thickness(10,7,10,7);password.FontSize=14;
        password.GotKeyboardFocus+=(s,e)=>password.BorderBrush=UI.B("#1F6B52");
        password.LostKeyboardFocus+=(s,e)=>password.BorderBrush=UI.B("#C3D2C8");
        AutomationProperties.SetName(account,"邮箱、学号或职工号");
        AutomationProperties.SetName(role,"身份");
        AutomationProperties.SetName(password,"平台密码");
        loginMemory=new LoginMemory(account,password,role,1);
        hint.TextWrapping=TextWrapping.Wrap;
        Form(File.Exists(Saved)?"pin":"password");
        Loaded+=(s,e)=>{idle.Start();if(mode=="password")loginMemory.Focus();else cells[0].Focus();};
        idle.Tick+=(s,e)=>{
            if(!quitting && !resetting && !IsVisible && (room==null || !room.IsVisible))Raise();
            if(locked && mode=="recordingLock" && room!=null && !room.IsCapturing && !resetting && !quitting){
                Switch();return;
            }
            if(!busy && !resetting && pending!=null && DateTime.UtcNow>=setupDeadline){
                AccountForm("设置已超时，请重新登录");return;
            }
            if(!IsSignedIn || room==null || locked)return;
            var last=new LastInput{size=8};
            if(!GetLastInputInfo(ref last) || IdleDue(unchecked((uint)Environment.TickCount),last.tick))Lock();
        };
        Closing+=(s,e)=>{
            if(quitting)return;
            e.Cancel=true;
            if(resetting)return;
            if(room!=null && !room.ReadyToClose())return;
            quitting=true;idle.Stop();
            Dispatcher.BeginInvoke(new Action(async()=>{
                try{await Reset(true);}finally{Application.Current.Shutdown();}
            }));
        };
    }
    internal static bool IdleDue(uint tick,uint last){return unchecked(tick-last)>=1800000U;}
    internal static string LockMode(bool canUnlock,bool recording){
        return canUnlock?"unlock":recording?"recordingLock":"logout";
    }
    void Lock(){
        if(!IsSignedIn || locked)return;
        locked=true;epoch++;StopMessages();CancelQuestions();tabMenu.IsOpen=false;CloseTools();
        HideFloatingGroup();
        foreach(var t in floats)if(t.Mode=="chat")RenderTools(t);
        if(room!=null){room.DrawLock(true);room.StopAssistant();room.CloseKeySettings();}
        foreach(Window w in Application.Current.Windows.Cast<Window>().ToArray()){
            if(w==this || !w.IsVisible)continue;
            hidden.Add(w);w.Hide();
        }
        Raise();
        // An idle browser must protect the screen without ending a lecture at minute 30.
        string target=LockMode(paired && File.Exists(Saved),room!=null && room.IsCapturing);
        if(target=="logout")Switch();
        else Form(target,target=="recordingLock"?"原声将保存在加密实录中":"");
    }
    Button Action(string text,System.Action call,bool main=false){
        var b=new Button{Content=text,MinHeight=40,Margin=new Thickness(0,5,0,0),ToolTip=text};
        b.Style=(Style)FindResource(main?"PrimaryButton":"OutlineButton");
        ToolTipService.SetInitialShowDelay(b,500);
        b.Click+=(s,e)=>{if(!busy)call();};
        return b;
    }
    void Add(FrameworkElement e){e.Margin=new Thickness(0,6,0,6);panel.Children.Add(e);}
    void Form(string state,string notice=""){
        mode=state;hint.Text=notice;
        gate.Visibility=Visibility.Visible;body.Visibility=Visibility.Collapsed;
        panel.Children.Clear();password.Clear();
        var brand=UI.T("课声   /   LanShare",14,"#1F6B52");brand.FontWeight=FontWeights.SemiBold;Add(brand);
        var title=UI.T(state=="password"?"登录课堂":state=="set"?"设置验证码":state=="confirm"?"再次输入":
            state=="recordingLock" || state=="unlock"?"课堂已锁定":"输入验证码",25);
        title.FontWeight=FontWeights.SemiBold;
        if(state=="password" && !locked){
            var head=new DockPanel();
            head.Children.Add(title);Add(head);
        }else Add(title);
        if(locked && room!=null && room.IsCapturing){
            Add(UI.T("正在录音 · 屏幕内容已隐藏",14,"#1F6B52"));
        }
        if(state=="recordingLock"){
            Add(Action("停止录音并退出",Switch));
        }else if(state=="password"){
            Add(role);Add(UI.T("邮箱、学号或职工号",13,"#435B51"));Add(loginMemory.Input);
            Add(UI.T("密码",13,"#435B51"));Add(password);
            Add(loginMemory.Row);
            submit=Action("登录",Submit,true);submit.IsDefault=true;Add(submit);
            if(File.Exists(Saved))Add(Action("验证码登录",()=>Form("pin")));
            Dispatcher.BeginInvoke(new Action(()=>{if(mode=="password")loginMemory.Focus();}));
        }else{
            if(state=="set" || state=="confirm")Add(UI.T("本机使用 · 6 位字母和数字",13,"#435B51"));
            Add(CodeRow());
            if(state=="confirm")Add(Action("重新设置",()=>{first=null;Form("set");}));
            else if(state=="set")Add(Action("稍后设置",Skip));
            else if(state=="unlock")Add(Action(room!=null && room.IsCapturing?"停止录音并换号":"切换账号",Switch));
            else Add(Action(errors>=5?"账号密码登录":"其他账号",()=>Form("password")));
        }
        Add(hint);
    }
    static void StyleSecret(PasswordBox input){
        var border=new FrameworkElementFactory(typeof(Border));
        border.SetValue(Border.CornerRadiusProperty,new CornerRadius(10));
        border.SetValue(Border.BackgroundProperty,new TemplateBindingExtension(Control.BackgroundProperty));
        border.SetValue(Border.BorderBrushProperty,new TemplateBindingExtension(Control.BorderBrushProperty));
        border.SetValue(Border.BorderThicknessProperty,new TemplateBindingExtension(Control.BorderThicknessProperty));
        var field=new FrameworkElementFactory(typeof(ScrollViewer),"PART_ContentHost");
        field.SetValue(VerticalAlignmentProperty,VerticalAlignment.Center);
        border.AppendChild(field);
        input.Template=new ControlTemplate(typeof(PasswordBox)){VisualTree=border};
        input.FocusVisualStyle=null;input.Background=UI.B("#F8FAF8");input.BorderBrush=UI.B("#C3D2C8");
        input.BorderThickness=new Thickness(1);input.CaretBrush=UI.B("#1F6B52");
    }
    StackPanel CodeRow(){
        var row=new StackPanel{Orientation=Orientation.Horizontal,HorizontalAlignment=HorizontalAlignment.Center};
        var slots=cells=new PasswordBox[6];
        for(int i=0;i<6;i++){
            int n=i;
            var cell=slots[i]=new PasswordBox{Width=48,Height=56,Margin=new Thickness(4,0,4,0),FontSize=21,
                HorizontalContentAlignment=HorizontalAlignment.Center,VerticalContentAlignment=VerticalAlignment.Center,
                Padding=new Thickness(1),RenderTransform=new TranslateTransform()};
            StyleSecret(cell);
            AutomationProperties.SetName(cell,"验证码第 "+(n+1)+" 位");
            InputMethod.SetIsInputMethodEnabled(cell,false);
            cell.GotKeyboardFocus+=(s,e)=>{cell.SelectAll();cell.BorderBrush=UI.B("#1F6B52");};
            cell.LostKeyboardFocus+=(s,e)=>cell.BorderBrush=UI.B("#C3D2C8");
            cell.PreviewKeyDown+=(s,e)=>{
                if(e.Key==Key.Back && cell.Password=="" && n>0){slots[n-1].Clear();slots[n-1].Focus();e.Handled=true;}
                if(e.Key==Key.Left && n>0){slots[n-1].Focus();e.Handled=true;}
                if(e.Key==Key.Right && n<5){slots[n+1].Focus();e.Handled=true;}
                if(e.Key==Key.Enter){e.Handled=true;Submit();}
            };
            cell.PreviewTextInput+=(s,e)=>{e.Handled=true;Fill(n,e.Text);};
            DataObject.AddPastingHandler(cell,(s,e)=>{
                e.CancelCommand();
                var value=e.DataObject.GetData(DataFormats.UnicodeText) as string;
                if(value!=null)Fill(value.Length==6?0:n,value);
            });
            row.Children.Add(cell);
        }
        Dispatcher.BeginInvoke(new Action(()=>slots[0].Focus()));return row;
    }
    void Invalid(PasswordBox c,string message){
        hint.Text=message;
        c.BorderBrush=UI.B("#B13F31");
        if(!SystemParameters.ClientAreaAnimation)return;
        var shake=new DoubleAnimation(-3,3,TimeSpan.FromMilliseconds(42)){AutoReverse=true,RepeatBehavior=new RepeatBehavior(2),FillBehavior=FillBehavior.Stop};
        c.RenderTransform.BeginAnimation(TranslateTransform.XProperty,shake);
    }
    void Fill(int start,string value){
        if(busy)return;
        if(!Regex.IsMatch(value,@"\A[A-Za-z0-9]+\z") || start+value.Length>6){
            Invalid(cells[start],"仅限 A–Z 和 0–9");return;
        }
        hint.Text="";
        foreach(char ch in value.ToUpperInvariant()){cells[start].BorderBrush=UI.B("#C3D2C8");cells[start++].Password=ch.ToString();}
        var next=cells.FirstOrDefault(c=>c.Password=="");
        if(next==null)Submit();else next.Focus();
    }
    void ClearCode(){
        if(cells==null)return;
        foreach(var c in cells)c.Clear();
        cells[0].Focus();
    }
    async void AccountForm(string reason){
        if(resetting || quitting)return;
        await Reset(false); Form("password",reason);
    }
    async void Skip(){
        if(busy || pending==null)return;
        busy=true;panel.IsEnabled=false;first=null;paired=false;
        try{await Enter(pending,null);}catch{AccountForm("启动失败，请重新登录");}
        finally{busy=false;panel.IsEnabled=true;}
    }
    async void Submit(){
        if(busy || quitting || resetting)return;
        string code=mode=="password"?"":String.Concat(cells.Select(c=>c.Password));
        if(mode!="password" && (!Regex.IsMatch(code,@"\A[A-Z0-9]{6}\z") || !code.Any(Char.IsLetter) || !code.Any(Char.IsDigit))){
            ClearCode();Invalid(cells[0],"请混合输入 6 位字母和数字");return;
        }
        if(mode=="set"){first=code;ClearCode();Form("confirm");return;}
        if(mode=="confirm" && code!=first){first=null;ClearCode();Form("set","两次输入不同，请重新设置");return;}
        if(mode=="password" && (String.IsNullOrWhiteSpace(loginMemory.Identifier)||password.Password.Length==0)){hint.Text="请输入账号和密码";return;}
        int stamp=epoch;
        busy=true;panel.IsEnabled=false;hint.Text="正在核验…";
        try{
            if(mode=="password"){
                var flags=await api.Call("capabilities");
                if(stamp!=epoch)return;
                paired=flags.ContainsKey("station") && Equals(flags["station"],1);
                var name=loginMemory.Identifier;var secret=password.Password;password.Clear();
                var kind=role.SelectedIndex==1?"teacher":"student";
                var data=new Json{{"label","课堂电脑"},{"role",kind},{"identifier",name},{"password",secret},{"public_device",true}};
                if(paired)data.Add("station",station);
                var result=await api.Call(paired?"station/password":"device-login/password",data);
                if(stamp!=epoch){await Revoke(result);return;}
                if(kind=="teacher" && result.ContainsKey("owner_key")){
                    var prepared=await Task.Run(()=>RecordingKeys.ForLogin((string)result["owner_key"],secret));
                    if(stamp!=epoch){prepared.Dispose();await Revoke(result);return;}
                    if(loginKeys!=null)loginKeys.Dispose();
                    loginKeys=prepared;
                }
                var warning=await loginMemory.AfterPasswordLogin(name,kind=="teacher");
                if(stamp!=epoch){await Revoke(result);return;}
                pending=result;errors=0;account.Clear();
                setupDeadline=DateTime.UtcNow.AddMinutes(5);
                if(paired){Form("set",warning);return;}
                await Enter(result,new[]{kind,name,secret});
            }else if(mode=="confirm"){
                await api.Call("station/setup",new{station,code,repeat=first,setup=pending["setup"]},(string)pending["token"]);
                if(stamp!=epoch)return;
                first=null;ClearCode();File.WriteAllText(Saved,"1");
                await Enter(pending,null);
            }else if(mode=="unlock"){
                await api.Call("station/unlock",new{station,code},deviceToken);
                if(stamp!=epoch)return;
                ClearCode();locked=false;if(room!=null)room.DrawLock(false);errors=0;Reveal();
                foreach(var w in hidden)if(Application.Current.Windows.Cast<Window>().Contains(w))w.Show();
                hidden.Clear();
                ResumeFloatingGroup();
            }else{
                var result=await api.Call("station/pin",new{station,code});
                if(stamp!=epoch){await Revoke(result);return;}
                pending=result;paired=true;errors=0;ClearCode();await Enter(result,null);
            }
        }catch(ClassroomError ex){
            if(stamp!=epoch)return;
            if(view!=null && pending!=null){
                AccountForm("连接中断，请重新登录");return;
            }
            if(mode=="pin" || mode=="unlock"){
                ClearCode();
                if(ex.Status==401 || ex.Status==403 || ex.Status==429){
                    if(++errors>=5 || ex.Status==403 || ex.Status==429){
                        AccountForm("请使用账号密码登录");return;
                    }
                    Invalid(cells[0],"验证码不正确");return;
                }
            }
            if(mode=="confirm"){
                first=null;ClearCode();
                if(ex.Status==401){AccountForm("请重新登录");}
                else Form("set",ex.Status==409?"请换一个验证码":ex.Message);
            }else hint.Text=mode=="password" && (ex.Status==401 || ex.Status==403)?"请核对身份、账号和密码":ex.Message;
        }catch(Exception ex){
            AccountForm("初始化失败 · "+ex.GetType().Name+"，请重试");
        }finally{busy=false;panel.IsEnabled=true;
            if(!IsSignedIn && !resetting && !quitting){
                if(mode!="password")cells[0].Focus();
                else loginMemory.Focus();
            }
        }
    }
}
}
