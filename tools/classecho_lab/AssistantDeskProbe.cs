using System;
using System.IO;
using System.Threading.Tasks;
using System.Reflection;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;

namespace ClassEcho {
internal partial class ClassroomProbe {
    static T DeskField<T>(AssistantDesk ui,string name){
        return (T)typeof(AssistantDesk).GetField(name,Flags).GetValue(ui);
    }
    static object DeskAction(AssistantDesk ui,string name,params object[] args){
        return typeof(AssistantDesk).GetMethod(name,Flags).Invoke(ui,args);
    }
    static void DeskClick(Window ui,string tip){
        ui.UpdateLayout();
        var button=FindButton(ui,tip);
        Check(button!=null && button.IsEnabled,"control "+tip);
        button.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
    }
    static void TestPractice(){
        DeskClick(view,"试用实时助教");
        var ui=Read<AssistantDesk>("assistant");
        Check(ui!=null && ui.IsVisible && !DeskField<CheckBox>(ui,"permit").IsEnabled &&
            !DeskField<CheckBox>(ui,"remote").IsEnabled && DeskField<bool>(ui,"practice"),"preflight");
        DeskClick(ui,"给当前问题一个思路");
        Check(!String.IsNullOrEmpty(DeskField<TextBlock>(ui,"answer").Text),"missing example");
        DeskClick(ui,"停用助教并清空本场临时内容");
    }
    static void KeyPress(Button button,Key key,RoutedEvent kind){
        var args=new KeyEventArgs(Keyboard.PrimaryDevice,PresentationSource.FromVisual(button),Environment.TickCount,key);
        args.RoutedEvent=kind;button.RaiseEvent(args);
        Check(args.Handled,"unhandled "+key);
    }
    // Private desktop: measure completion of WPF layout and off-screen rendering.
    // This does not measure display scanout, physical keyboard or device latency.
    static void RenderStatus(TextBlock state,string expected){
        state.UpdateLayout();
        Check(state.IsVisible && state.ActualWidth>0 && state.ActualHeight>0 &&
            state.Text.StartsWith(expected),"status "+expected+" got "+state.Text);
        var image=new System.Windows.Media.Imaging.RenderTargetBitmap(
            (int)Math.Ceiling(state.ActualWidth),(int)Math.Ceiling(state.ActualHeight),96,96,
            System.Windows.Media.PixelFormats.Pbgra32);
        image.Render(state);
    }
    static async Task<string> TimeVoice(AssistantDesk ui,AssistantAudioTap source,Button hold,
                                        AssistantCall call,byte[] block,int end){
        var lines=new System.Text.StringBuilder();
        var state=DeskField<TextBlock>(ui,"state");
        for(int i=0;i<60;i++){
            await Task.Delay(65);
            source.Block(block,0,640,end+=20);
            var key=i%2==0?Key.Space:Key.Enter;
            var watch=System.Diagnostics.Stopwatch.StartNew();
            KeyPress(hold,key,Keyboard.PreviewKeyDownEvent);
            await System.Windows.Threading.Dispatcher.Yield(System.Windows.Threading.DispatcherPriority.ContextIdle);
            RenderStatus(state,"准备收音");
            var press=watch.Elapsed.TotalMilliseconds;
            // The shared input skips a block that could straddle the press.
            await Task.Delay(20);
            source.Block(block,0,640,end+=20);
            await Task.Delay(20);
            source.Block(block,0,640,end+=20);
            await System.Windows.Threading.Dispatcher.Yield(System.Windows.Threading.DispatcherPriority.ContextIdle);
            RenderStatus(state,"在听");
            var ready=watch.Elapsed.TotalMilliseconds;
            Check(call.Ready,"no real input block");
            KeyPress(hold,Key.Escape,Keyboard.PreviewKeyDownEvent);
            KeyPress(hold,key,Keyboard.PreviewKeyUpEvent);
            Check(!call.Active && state.Text=="已取消","release after cancel");
            lines.AppendFormat(System.Globalization.CultureInfo.InvariantCulture,
                "\n{0} press_ms={1:F3} ready_ms={2:F3}",key,press,ready);
        }
        return lines.ToString();
    }
    static async Task TestVoice(AssistantDesk ui,AssistantAudioTap source){
        Check(ui.ShortcutAvailable() && !DeskField<AssistantCall>(ui,"call").Active && DeskField<CheckBox>(ui,"speak").IsChecked!=true,
            "Remote call or speaker auto-enabled");
        var mic=DeskField<CheckBox>(ui,"voice");
        mic.IsChecked=true;
        var call=DeskField<AssistantCall>(ui,"call");
        var hold=DeskField<Button>(ui,"hold");
        await call.Settled;
        byte[] pcm=File.ReadAllBytes("fixture.pcm");
        byte[] blank=new byte[640];
        source.Block(blank,0,640,40);
        KeyPress(hold,Key.Space,Keyboard.PreviewKeyDownEvent);
        Check(call.Listening,"missing press "+DeskField<TextBlock>(ui,"state").Text);
        source.Block(blank,0,640,60);
        source.Block(pcm,0,pcm.Length,60+pcm.Length/32);
        await Task.Delay(320);
        Check(call.Ready && call.Listening && DeskField<Button>(ui,"abort").IsEnabled,"ready");
        KeyPress(hold,Key.Space,Keyboard.PreviewKeyUpEvent);
        for(int j=0;j<150 && call.Active;j++)await Task.Delay(100);
        Check(!call.Active && DeskField<TextBlock>(ui,"detail").Text.StartsWith("听到"),"recognition "+DeskField<TextBlock>(ui,"state").Text);
        var timing=await TimeVoice(ui,source,hold,call,blank,60+pcm.Length/32);
        await Task.Delay(350);
        DeskField<CheckBox>(ui,"toggled").IsChecked=true;
        source.Block(blank,0,640,60+pcm.Length/32+3600+20);
        KeyPress(hold,Key.Space,Keyboard.PreviewKeyDownEvent);
        KeyPress(hold,Key.Space,Keyboard.PreviewKeyUpEvent);
        Check(call.Listening,"toggle submitted on key-up");
        KeyPress(hold,Key.Escape,Keyboard.PreviewKeyDownEvent);
        Check(!call.Active && DeskField<TextBlock>(ui,"state").Text=="已取消","toggle cancel");
        await Task.Delay(350);
        source.Block(blank,0,640,100+pcm.Length/32+3600);
        KeyPress(hold,Key.Space,Keyboard.PreviewKeyDownEvent);
        Check(call.Listening,"second toggle");
        mic.IsChecked=false;
        await call.Settled;
        Check(!call.Active && call!=DeskField<AssistantCall>(ui,"call"),"microphone was retained");
        File.WriteAllText("assistant-call.txt","PASS WPF keyboard hold, local model, toggle, Escape, release decoder"+timing);
    }
    static async Task AssistantTest(ClassroomApi api,string rid){
        DeskClick(view,"打开实时助教");
        var ui=Read<AssistantDesk>("assistant");
        Check(ui!=null && ui.IsVisible,"missing assistant");
        var edit=DeskField<TextBox>(ui,"text");
        var answer=DeskField<TextBlock>(ui,"answer");
        var permit=DeskField<CheckBox>(ui,"permit");
        var voice=DeskField<CheckBox>(ui,"voice");
        var demo=DeskField<CheckBox>(ui,"demo");
        var remote=DeskField<CheckBox>(ui,"remote");
        var list=DeskField<ComboBox>(ui,"materials");
        var step=DeskField<TextBox>(ui,"step");
        var page=DeskField<TextBox>(ui,"page");
        Check(!edit.IsVisible && voice.IsChecked!=true && remote.IsChecked!=true,"consent default");
        Render(ui,"assistant-public");
        demo.IsChecked=true;DeskClick(ui,"给当前问题一个思路");
        Check(!remote.IsEnabled && edit.IsVisible,"demo isolation");
        await TeachingTest(ui);
        demo.IsChecked=false;
        permit.IsChecked=true;permit.RaiseEvent(new RoutedEventArgs(CheckBox.ClickEvent));
        Check(edit.IsVisible && !answer.Text.Contains("路由"),"practice reset");
        DeskClick(ui,"设置话筒、字幕和材料");
        remote.IsChecked=true;
        for(int i=0;i<120 && DeskField<bool>(ui,"connecting");i++)await Task.Delay(100);
        Check(list.Items.Count==1 && list.Items[0].ToString().Contains("前缀匹配"),
              "bound material "+DeskField<TextBlock>(ui,"catalog").Text);
        list.SelectedIndex=0;page.Text="4";step.Text="比较两条路由的前缀长度";
        ui.UpdateLayout();Render(ui,"assistant-setup");
        DeskClick(ui,"只标记教师实际展示的步骤");
        Check(answer.Text.Contains("前缀"),"step not found "+answer.Text);
        edit.Text="两条路由都匹配，为什么选更长的前缀？";
        DeskClick(ui,"把输入框文字或最近的提问设为当前问题");
        Check(answer.Text.Contains("前缀"),"manual question");
        DeskClick(ui,"定位最近的课堂提问");
        Render(ui,"assistant");
        DeskClick(ui,"缩成讲台条并置顶");
        Check(ui.Topmost && !edit.IsVisible && !answer.IsVisible,"private compact");
        Render(ui,"assistant-mini");
        DeskClick(ui,"展开助教");
        Check(!ui.Topmost && edit.IsVisible,"restore view");
        ui.Width=320;ui.Height=470;
        DeskClick(ui,"给当前问题一个思路");
        Render(ui,"assistant-small");
        DeskClick(ui,"静默计时 10 秒");
        Check(DeskField<long>(ui,"due")>0,"timer missing");
        DeskClick(ui,"取消呼叫或计时  Esc");Check(DeskField<long>(ui,"due")==0,"cancel timer");
        var protectedAudio=new AssistantAudioTap(0,"合成测试",false,true);
        var empty=new byte[640];
        Check(!protectedAudio.Block(empty,0,640,20),"unexpected masking");
        protectedAudio.Narrating(true);
        Check(protectedAudio.Block(empty,0,640,40),"playback entered transcription");
        protectedAudio.Narrating(false);
        Check(protectedAudio.Block(empty,0,640,60),"playback tail entered transcription");
        protectedAudio.Close();
        var source=new AssistantAudioTap(0,"模拟麦克风",false,true);
        ui.SourceChanged(source);
        var take=DeskField<CheckBox>(ui,"speech");take.IsChecked=true;
        await Task.Delay(50);
        var blank=new byte[640];
        source.Block(blank,0,640,20);
        var data=new LessonDraft{Run=rid,Recording=Id()};
        var part=new LessonPart{Start=0,End=20,Text="网络层如何转发数据包？"};
        Check(source.TryOffer(new ClassroomLiveEvent(data,0,part,"transcript","small")),"tap dispatch");
        await Task.Delay(100);
        DeskAction(ui,"RefreshOptions");
        var recent=DeskField<ComboBox>(ui,"recent");
        Check(recent.Items.Count>0 && recent.Items[0].ToString().Contains("转发"),"speech consent");
        if(File.Exists("engine/worker.exe"))await TestVoice(ui,source);
        long stale=AssistantAudioTap.Now;
        await Task.Delay(30);
        remote.IsChecked=false;
        Check(!DeskField<AssistantContext>(ui,"context").AddSpeech(data.Recording,3,0,"撤权之后的旧字幕",stale-1,stale),"late transcript");
        Check(list.Items.Count==0 && !answer.Text.Contains("前缀"),"revoke");
        remote.IsChecked=true;remote.IsChecked=false;
        await Task.Delay(200);
        Check(list.Items.Count==0 && !DeskField<bool>(ui,"connecting"),"late material reply");
        ui.SourceChanged(new AssistantAudioTap(0,"模拟麦克风",true,true));
        Check(!voice.IsEnabled && take.IsChecked!=true &&
            !ui.ShortcutAvailable() && !DeskField<CheckBox>(ui,"speak").IsEnabled,"cloud gate");
        DeskAction(ui,"RefreshOptions");
        foreach(var item in recent.Items)Check(!item.ToString().Contains("转发"),"speech retention");
        edit.Text="private text";
        DeskAction(ui,"Recognized","临时语音文本");
        Check(DeskField<long>(ui,"hideAt")>0,"no expiry for unrecognized command");
        DeskAction(ui,"Cancel");
        Check(!DeskField<TextBlock>(ui,"detail").Text.Contains("临时语音文本"),"cancel retained private detail");
        DeskAction(ui,"DisplayChanged",ui,EventArgs.Empty);
        await Task.Delay(150);
        Check(permit.IsChecked!=true && !edit.IsVisible && edit.Text.Length==0 && !remote.IsEnabled,"display change");
        view.StopAssistant();
        Check(!ui.IsVisible && ui.Content==null && edit.Text=="" && Read<AssistantDesk>("assistant")==null,"lock cleared");
        DeskClick(view,"打开实时助教");
        var replacement=Read<AssistantDesk>("assistant");
        Check(replacement!=null && replacement!=ui,"stale desk");
        var live=Read<System.Collections.Generic.Dictionary<string,object>>("snapshot");
        Check(live.ContainsKey("assistant_allowed") && Equals(live["assistant_allowed"],true),"missing assistant grant");
        live["assistant_allowed"]=false;
        DeskAction(replacement,"Update");
        Check(!replacement.IsVisible && Read<AssistantDesk>("assistant")==null,"exam boundary");
        live.Remove("assistant_allowed");
        DeskClick(view,"打开实时助教");
        Check(Read<AssistantDesk>("assistant")==null,"old or disabled server reopened assistant");
        live["assistant_allowed"]=true;
        File.WriteAllText("assistant.txt","PASS public default, demo, authority, lesson binding, step, question, hint, timer, cancel, consent, timeline, cloud safety, retire/reopen");
    }
}
}
