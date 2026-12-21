// Synthetic WPF login UI and storage checks, compiled only by remember_user.py.
using System;
using System.IO;
using System.Linq;
using System.Text;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Web.Script.Serialization;
using Json=System.Collections.Generic.Dictionary<string,object>;

namespace ClassEcho {
internal static class RememberUserProbe {
    internal const string Account="2026001248", Teacher="test.teacher@example.invalid", Password="synthetic-only-password";
    internal static void Check(bool condition,string name){
        if(!condition)throw new Exception(name);
        File.AppendAllText("result.txt",name+"\n");
    }
    internal static async Task Wait(Func<bool> ready){
        for(int i=0;i<200 && !ready();i++)await Task.Delay(20);
        if(!ready())throw new Exception("timeout waiting for UI");
    }
    internal static CheckBox Option(LoginMemory memory){
        return memory.Row.Children.OfType<CheckBox>().Single();
    }
    internal static void Click(Button button){
        if(!button.IsVisible || !button.IsEnabled)throw new Exception("cannot click hidden or disabled control");
        button.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
    }
    internal static void Shot(FrameworkElement visual,string name){
        visual.UpdateLayout();
        var frame=new RenderTargetBitmap((int)Math.Ceiling(visual.ActualWidth*1.5),
            (int)Math.Ceiling(visual.ActualHeight*1.5),144,144,PixelFormats.Pbgra32);
        frame.Render(visual);
        var png=new PngBitmapEncoder();
        png.Frames.Add(BitmapFrame.Create(frame));
        using(var stream=File.Create(name+".png"))png.Save(stream);
    }
    internal static async Task<Json> Mock(string route,object data){
        await Task.Delay(20);
        if(route=="capabilities")return new Json{{"station",1},{"mp",false},{"evidence",false}};
        if(route=="device/logout")return new Json();
        if(route.StartsWith("lessons?"))return new Json{{"server_time",1000},{"items",new object[0]}};
        if(route!="device-login/password" && route!="station/password")throw new Exception("unexpected API route");
        var codec=new JavaScriptSerializer();
        var body=codec.Deserialize<Json>(codec.Serialize(data));
        if(!Equals(body["password"],Password))throw new ClassroomError(401,"测试账号密码不正确");
        bool teacher=Equals(body["role"],"teacher");
        Check(Equals(body["identifier"],teacher?Teacher:Account) && Equals(body["public_device"],true),
              route+" uses original identifier, matched role and unchanged public flag");
        return new Json{{"public_device",true},{"role",body["role"]},{"name","示例学生"},{"token","synthetic-device-token"},
                        {"setup","synthetic-pin-setup"},{"expires",4102444800L},{"device_id","fixture-000123"}};
    }
    static void Storage(){
        var root=Environment.GetEnvironmentVariable("CLASSECHO_HOME");
        Check(LocalPersistence.Roots().SequenceEqual(new[]{Path.Combine(root,"persistent")}),"isolated persistent volume only");
        Check(!LocalPersistence.PlainDirectory(@"\\example.invalid\share") &&
              !LocalPersistence.PlainDirectory(@"D:relative") && !LocalPersistence.PlainDirectory(@"..\other"),
              "reject UNC and relative roots");
        var first=RememberedAccount.Load();
        Check(!first.Exists && !first.Save(new string('A',151),true) && !first.Save("bad\nname",false),
              "invalid identifiers cannot be stored");
        var old=RememberedAccount.Load();
        Check(first.Save(Teacher,true) && !old.Save(Account,false),"concurrent first write has one winner");
        var path=Directory.GetFiles(root,"user.bin",SearchOption.AllDirectories).Single();
        var before=File.ReadAllBytes(path);
        Check(File.GetAccessControl(path).GetOwner(typeof(System.Security.Principal.SecurityIdentifier)).Equals(
              System.Security.Principal.WindowsIdentity.GetCurrent().User),"Windows user owns the stored hint");
        Check(!Encoding.UTF8.GetString(before).Contains(Teacher),"no plaintext username on disk");
        var second=RememberedAccount.Load();
        Check(second.Name==Teacher && second.Teacher && second.Save(Account,false) && !first.Forget(),
              "a stale login page cannot erase a newer selection");
        var bytes=File.ReadAllBytes(path);bytes[bytes.Length-1]^=1;File.WriteAllBytes(path,bytes);
        var invalid=RememberedAccount.Load();
        Check(invalid.Name==null && invalid.Exists && invalid.Save(Teacher,true),
              "damaged protected hint stays unusable and can be replaced");
        Check(RememberedAccount.Load().Forget() && !File.Exists(path),"forget removes encrypted record");
        if(!LocalPersistence.IsSystem(root)){
            var school=Path.Combine(root,"school-drive");
            var hints=Path.Combine(root,"accounts-only");
            Environment.SetEnvironmentVariable("CLASSECHO_PERSISTENT_HOME",school);
            Environment.SetEnvironmentVariable("CLASSECHO_ACCOUNT_HOME",hints);
            Environment.SetEnvironmentVariable("CLASSECHO_HOME",null);
            Check(LocalPersistence.Roots().SequenceEqual(new[]{school}) && !Directory.Exists(school),
                  "school non-system root discovery has no writes");
            Check(RememberedAccount.Load().Save(Account,false) && !Directory.Exists(school) &&
                  Directory.GetFiles(hints,"user.bin",SearchOption.AllDirectories).Length==1,
                  "dedicated school account path overrides shared materials root");
            Environment.SetEnvironmentVariable("CLASSECHO_ACCOUNT_HOME",Environment.SystemDirectory);
            Check(!RememberedAccount.Load().Available,"invalid school location fails closed");
            Environment.SetEnvironmentVariable("CLASSECHO_ACCOUNT_HOME",hints);
            Check(RememberedAccount.Load().Name==Account && RememberedAccount.Load().Forget(),
                  "school persistent disk round trip");
        }
    }
    [STAThread] static int Main(){
        var app=new EchoApp{ShutdownMode=ShutdownMode.OnExplicitShutdown};
        using(var input=typeof(EchoApp).Assembly.GetManifestResourceStream("Theme.xaml"))
            app.Resources.MergedDictionaries.Add((ResourceDictionary)XamlReader.Load(input));
        Action<Exception> fail=err=>{File.AppendAllText("result.txt","FAIL "+err+"\n");app.Shutdown(1);};
        app.DispatcherUnhandledException+=(s,e)=>{e.Handled=true;fail(e.Exception);};
        var host=new Window{Width=280,Height=140,Title="隔离验收"};
        host.Loaded+=async delegate{
            try{
#if CE_BROWSER
                await StudyBrowser.RunLoginProbe();
                Storage();
                Check(true,"PASS station");
#else
                await ClassroomWindow.RunLoginProbe();
                Check(true,"PASS native");
#endif
                app.Shutdown(0);
            }catch(Exception e){fail(e);}
        };
        return app.Run(host);
    }
}

#if CE_BROWSER
internal sealed partial class StudyBrowser {
    internal static async Task RunLoginProbe(){
        var page=new StudyBrowser(false);
        page.Show();
        var memory=page.loginMemory;
        var box=RememberUserProbe.Option(memory);
        await RememberUserProbe.Wait(()=>box.IsEnabled);
        RememberUserProbe.Check(!File.Exists(Saved) && File.Exists(KeyFile) && page.mode=="password",
                                "restored station without key returns to password login");
        RememberUserProbe.Check(page.role.SelectedIndex==0 && memory.Identifier==RememberUserProbe.Account &&
            page.account.Text=="" && page.account.Visibility==Visibility.Collapsed && box.IsChecked==true &&
            page.password.Password=="","masked student restored, no secrets from the previous profile");
        page.WindowState=WindowState.Normal;page.Width=724;page.Height=600;
        RememberUserProbe.Shot(page,"station-masked");
        page.password.Password=RememberUserProbe.Password;
        page.Submit();
        await RememberUserProbe.Wait(()=>!page.busy);
        RememberUserProbe.Check(page.mode=="set" && !File.Exists(Saved),"password login continues to PIN setup without bypass");
        await Task.Delay(60);
        page.Form("password");
        await RememberUserProbe.Wait(()=>box.IsEnabled);
        page.password.Password="clear-on-switch";
        var masked=(DockPanel)memory.Input.Children.OfType<Border>().Single().Child;
        RememberUserProbe.Click(masked.Children.OfType<Button>().Single());
        RememberUserProbe.Check(memory.Identifier=="" && page.password.Password=="" && box.IsChecked==false &&
                                RememberedAccount.Load().Name==RememberUserProbe.Account,"switch clears fields and resets consent");
        page.role.SelectedIndex=1;
        page.account.Text=RememberUserProbe.Teacher;
        page.password.Password=RememberUserProbe.Password;
        box.IsChecked=true;
        page.Submit();
        await RememberUserProbe.Wait(()=>!page.busy);
        var record=RememberedAccount.Load();
        RememberUserProbe.Check(record.Teacher && record.Name==RememberUserProbe.Teacher,"teacher choice persisted only after success");
        await Task.Delay(60);
        page.Form("password");
        await RememberUserProbe.Wait(()=>box.IsEnabled);
        RememberUserProbe.Check(memory.Identifier==RememberUserProbe.Teacher && page.role.SelectedIndex==1,
                                "teacher role restored in campus login");
        page.password.Password="clear-on-role-change";
        page.role.SelectedIndex=0;
        RememberUserProbe.Check(memory.Identifier=="" && page.password.Password=="" && box.IsChecked==false,
                                "changing role does not reuse another account");
        RememberUserProbe.Click(memory.Row.Children.OfType<Button>().Single());
        RememberUserProbe.Check(!RememberedAccount.Load().Exists && box.IsChecked==false,"explicit forget without authentication");
        page.quitting=true;page.Close();
    }
}
#else
internal sealed partial class ClassroomWindow {
    internal static async Task RunLoginProbe(){
        var page=new ClassroomWindow(new ClassroomApi()){Width=354};
        page.Show();
        var box=RememberUserProbe.Option(page.loginMemory);
        await RememberUserProbe.Wait(()=>box.IsEnabled);
        RememberUserProbe.Check(!Directory.Exists(Environment.GetEnvironmentVariable("CLASSECHO_HOME")) &&
                                box.IsChecked==false && page.identifier.IsVisible,"fresh login is opt-in and read-only");
        RememberUserProbe.Shot(page,"native-narrow");
        page.role.SelectedIndex=1;
        page.identifier.Text=RememberUserProbe.Account;
        page.secret.Password="invalid";box.IsChecked=true;
        try{await page.Login();throw new Exception("failure was not rejected");}
        catch(ClassroomError e){if(e.Status!=401)throw;}
        RememberUserProbe.Check(!RememberedAccount.Load().Exists && page.secret.Password=="","failed authentication writes nothing");
        box.IsChecked=false;page.secret.Password=RememberUserProbe.Password;
        await page.Login();
        RememberUserProbe.Check(page.session!=null && !RememberedAccount.Load().Exists,
                                "unchecked successful login writes nothing");
        await Task.Delay(60);
        page.Forget();page.LoginForm();
        await RememberUserProbe.Wait(()=>box.IsEnabled);
        page.role.SelectedIndex=1;
        page.identifier.Text=RememberUserProbe.Account;
        box.IsChecked=true;
        page.secret.Password=RememberUserProbe.Password;
        await page.Login();
        RememberUserProbe.Check(page.session!=null && RememberedAccount.Load().Name==RememberUserProbe.Account,
                                "successful student login on native app");
        await Task.Delay(60);
        page.Forget();page.LoginForm();
        await RememberUserProbe.Wait(()=>box.IsEnabled);
        RememberUserProbe.Check(page.role.SelectedIndex==1 && page.loginMemory.Identifier==RememberUserProbe.Account &&
                                page.secret.Password=="" && page.identifier.Text=="","native role order and masked restore after logout");
        RememberUserProbe.Shot(page,"native-masked");
        page.Close();
    }
}
#endif
}
