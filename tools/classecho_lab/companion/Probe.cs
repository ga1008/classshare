using System;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Threading;
using Json=System.Collections.Generic.Dictionary<string,object>;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;

namespace ClassEcho {
internal partial class ClassroomProbe {
    // Personal account, synthetic PCM, no microphone. Only the meter/consent
    // inputs are injected. All requests pass the real extension, IPC and API.
    const BindingFlags Fields=BindingFlags.NonPublic|BindingFlags.Instance;
    static string folder,owner,rid;
    static ClassroomVault vault;
    static CancellationTokenSource capture;
    static async Task Personal() {
        Read<CheckBox>("shared").IsChecked=false;
        Read<TextBox>("identifier").Text="t1@example.invalid";
        Read<PasswordBox>("secret").Password="Lab-only-credential-93";
        await Invoke("Login");
        var api=Read<ClassroomApi>("api");
        var session=Read<Json>("session");
        if((bool)session["public_device"])throw new Exception("Private login");
        var room=await api.Call("classroom-runs",new{command_id=Id(),offering=11,lesson=53,deadline=Due()},(string)session["token"]);
        rid=(string)room["run_id"];owner=(string)session["owner_key"];
        typeof(ClassroomWindow).GetField("run",Fields).SetValue(view,rid);
        typeof(ClassroomWindow).GetField("lesson",Fields).SetValue(view,"测试课次");
        await Invoke("RefreshRun");
        File.Delete("private.lab");
    }
    static void Set(ClassroomStudio w,string name,object value){
        typeof(ClassroomStudio).GetField(name,Fields).SetValue(w,value);
    }
    static void BeginSample(){
        var w=Read<ClassroomStudio>("studio");
        vault=ClassroomVault.Create(Environment.CurrentDirectory,"Lab-only-store",owner,rid,"测试课次",false);
        folder=vault.Folder;
        vault.Data.Running=true;
        var pcm=new byte[32000];
        for(int i=0;i<12;i++) {
            vault.Append(pcm,pcm.Length,i*1000);
            var part=vault.Data.Parts.Last();
            part.Text="<script>throw 1</script> 测试片段 "+(i+1);
            part.Origin="teacher";part.Reviewed=true;
        }
        Set(w,"vault",vault);Set(w,"recording",true);Set(w,"webMarks",true);
        capture=new CancellationTokenSource();Set(w,"active",capture);Set(w,"mediaMs",11200);
        Set(w,"mediaTick",unchecked(Environment.TickCount-1100));
        if(w.CaptureBookmark(Id(),false)!=null)throw new Exception("Stalled microphone");
        Set(w,"mediaTick",Environment.TickCount);
        File.Delete("pcm.lab");
    }
    static async Task SealSample(){
        var w=Read<ClassroomStudio>("studio");
        var marks=vault.Bookmarks();
        if(marks.Count!=1 || marks[0].Ms!=11200)throw new Exception("Wrong bookmark");
        Set(w,"recording",false);Set(w,"active",null);capture.Dispose();
        vault.Data.Running=false;vault.Data.Finished=true;
        ClassroomSync.Queue(vault);
        var api=Read<ClassroomApi>("api");
        await ClassroomSync.Send(vault,(path,obj)=>api.Call(path,obj,Read<string>("Token")),CancellationToken.None);
        w.Close();
        File.Delete("seal.lab");
    }
    static async Task CheckSample(){
        var w=Read<ClassroomStudio>("studio");
        vault=ClassroomVault.Open(folder,"Lab-only-store",owner,false);
        Set(w,"vault",vault);
        await (Task)typeof(ClassroomStudio).GetMethod("VerifySegment",Fields).Invoke(w,new object[]{false});
        w.UpdateLayout();
        if(FindButton(w,"重新核对后播放本机原声")==null ||
            (int)typeof(ClassroomStudio).GetField("current",Fields).GetValue(w)!=10)
            throw new Exception("Review mismatch");
        Render(w,"review");
        w.Close();
        var api=Read<ClassroomApi>("api");
        await api.Call("runs/"+rid+"/end",new{command_id=Id(),epoch=1,version=1,deadline=Due()},Read<string>("Token"));
        typeof(ClassroomWindow).GetMethod("Forget",Fields).Invoke(view,null);
        File.Delete("check.lab");
    }
    static async Task VerifyLocator() {
        if(Read<CompanionPipe>("companion")==null)throw new Exception("No trusted companion pipe");
        bool actions=Environment.GetEnvironmentVariable("CE_TEST_ACTIONS")=="1";
        if(actions)await Invoke("Logout");
        File.WriteAllText("ready.lab","ok");
        Button previous=null;
        int approvals=0;
        while(!File.Exists("stop.lab")) {
            await Task.Delay(80);
            if(actions && capture!=null && vault!=null && File.Exists("meter.lab")) {
                var active=Read<ClassroomStudio>("studio");
                if(active!=null)Set(active,"mediaTick",Environment.TickCount);
            }
            if(actions && File.Exists("invited.lab")) {
                var chips=Read<WrapPanel>("invitations");
                if(chips.Children.Count!=3)throw new Exception("Expected quiz, poll, dismiss");
                Save("invited");
                var dismiss=FindButton(view,"收起本次邀请");
                dismiss.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                await Invoke("RefreshRun");
                if(chips.Children.Count!=0)throw new Exception("Dismissed invitation returned");
                File.Delete("invited.lab");
            }
            if(actions && File.Exists("private.lab"))await Personal();
            if(actions && File.Exists("pcm.lab"))BeginSample();
            if(actions && File.Exists("seal.lab"))await SealSample();
            if(actions && File.Exists("check.lab"))await CheckSample();
            if(File.Exists("assistant-close.lab")){
                var desk=Read<AssistantDesk>("assistant");
                if(desk==null || !desk.IsVisible || desk.ReturnToClass==null)throw new Exception("Assistant window");
                if(Environment.GetEnvironmentVariable("CE_TEST_QUOTES")=="1"){
                    var permit=(CheckBox)typeof(AssistantDesk).GetField("permit",Fields).GetValue(desk);
                    var choices=(StackPanel)typeof(AssistantDesk).GetField("choices",Fields).GetValue(desk);
                    if(permit.IsChecked==true || choices.Children.OfType<Expander>().Any())
                        throw new Exception("Quote exposed before privacy confirmation");
                    var original=(Json)typeof(AssistantDesk).GetField("webQuote",Fields).GetValue(desk);
                    if(original==null)throw new Exception("No pending quote");
                    Render(desk,"surface");
                    permit.IsChecked=true;
                    permit.RaiseEvent(new RoutedEventArgs(CheckBox.ClickEvent));
                    desk.UpdateLayout();
                    var part=choices.Children.OfType<Expander>().SingleOrDefault();
                    if(part==null || !part.IsExpanded || ((TextBlock)part.Content).Text!="路由按最长前缀匹配" ||
                       !((TextBlock)part.Header).Text.Contains("第 4 页"))
                        throw new Exception("Classroom excerpt missing after private confirmation");
                    if(choices.Children.OfType<TextBox>().Any())throw new Exception("AI offered before authorization");
                    for(int i=0;i<60 && !choices.Children.OfType<TextBox>().Any();i++)await Task.Delay(50);
                    if(!choices.Children.OfType<TextBox>().Any() || !choices.Children.Contains(part))
                        throw new Exception("Delayed grant did not enable consultation on the original card");
                    desk.UpdateLayout();Render(desk,"quote");
                    permit.IsChecked=false;permit.RaiseEvent(new RoutedEventArgs(CheckBox.ClickEvent));
                    desk.ReceiveQuote(original);
                    permit.IsChecked=true;permit.RaiseEvent(new RoutedEventArgs(CheckBox.ClickEvent));
                    var late=(Task)typeof(AssistantDesk).GetField("featureRequest",Fields).GetValue(desk);
                    if(late.IsCompleted)throw new Exception("Expected delayed permission check");
                    permit.IsChecked=false;permit.RaiseEvent(new RoutedEventArgs(CheckBox.ClickEvent));
                    await late;await Task.Yield();
                    if(choices.Children.OfType<Expander>().Any() || choices.Children.OfType<TextBox>().Any())
                        throw new Exception("Late permission restored a private excerpt");
                }else Render(desk,"surface");
                desk.Close();
                File.Delete("assistant-close.lab");
            }
            if(File.Exists("studio-close.lab")) {
                var opened=Read<ClassroomStudio>("studio");
                if(opened==null || !opened.IsVisible || FindButton(opened,"仅录音，自动选麦并加密保存")==null || FindButton(opened,"配置后再开始")==null)
                    throw new Exception("Lesson studio");
                opened.Close();
                File.Delete("studio-close.lab");
            }
            var panel=Read<StackPanel>("companionPanel");
            if(!panel.IsVisible || File.Exists("pause.lab"))continue;
            view.UpdateLayout();
            var confirm=FindButton(view,actions?"确认网页课堂操作":"核对网页号码后定位");
            if(confirm==null)throw new Exception("Missing native confirmation");
            if(previous==confirm)continue;
            previous=confirm;
            if(approvals++==0)Save("confirm");
            if(actions && approvals==3)Save("host");
            confirm.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        }
        if(approvals==0 || (!actions && Read<string>("locatedLesson")!="53") || Read<string>("run")!=null ||
            (actions && Read<object>("session")!=null))
            throw new Exception("Locator never reached the expected card");
        Save("located");
        File.WriteAllText("ok.txt","WPF confirmations: "+approvals);
    }
}
}
