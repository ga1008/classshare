using System;
using System.IO;
using System.Reflection;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using Json=System.Collections.Generic.Dictionary<string,object>;

namespace ClassEcho {
internal partial class ClassroomProbe {
    const BindingFlags Hidden=BindingFlags.Instance|BindingFlags.NonPublic|BindingFlags.DeclaredOnly;
    static T Field<T>(object obj,string name){return (T)obj.GetType().GetField(name,Hidden).GetValue(obj);}
    static void ClickDraw(Button button){
        if(button==null || !button.IsEnabled || !button.IsVisible)throw new Exception("Button unavailable");
        button.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
    }
    static async Task Until(Func<bool> check,string stage){
        for(int i=0;i<100;i++){if(check())return;await Task.Delay(75);}
        throw new Exception("Timed out: "+stage);
    }
    static async Task Choose(Window window,string tip){
        window.UpdateLayout();
        var b=FindButton(window,tip);
        if(b==null)throw new Exception("Missing control "+tip);
        await Until(()=>b.IsEnabled && b.IsVisible,tip);
        ClickDraw(b);
        await Task.Delay(100);
    }
    static async Task<ClassroomWindow> DrawTrial(ClassroomApi api,Json login,Json entry){
        var pupil=new ClassroomWindow(api);
        pupil.Show();
        await (Task)typeof(ClassroomWindow).GetMethod("Accept",Hidden).Invoke(pupil,new object[]{login});
        await (Task)typeof(ClassroomWindow).GetMethod("Enter",Hidden).Invoke(pupil,new object[]{entry,"模拟班",true});
        Func<DrawStudentCard> card=()=>Field<DrawStudentCard>(pupil,"drawCard");
        var consent=Field<CheckBox>(pupil,"drawConsent");
        var feedback=Field<TextBlock>(pupil,"drawNote");
        if(consent==null || consent.IsChecked==true || !pupil.DrawAllowed())throw new Exception("Opt-in guard");
        consent.IsChecked=true;
        try{await Until(()=>feedback.Text.StartsWith("已开启"),"subscription");}
        catch{throw new Exception("Subscription: "+feedback.Text);}
        await Choose(view,"打开课堂抽答");
        var host=Read<DrawTeacherWindow>("drawTeacher");
        Func<Json> current=()=>Field<Json>(host,"last");
        Func<string> state=()=>current()==null?"":Convert.ToString(current()["state"]);
        Func<bool> done=()=>!Field<bool>(host,"busy");
        var permit=Field<CheckBox>(host,"permit");
        if(permit.IsChecked==true)throw new Exception("Private by default");
        Render(host,"draw-private");
        permit.IsChecked=true;
        await Choose(host,"开始在线抽答");
        await Choose(host,"核对本次抽答");
        await Choose(host,"取消本次抽答");
        if(current()!=null)throw new Exception("Preview submitted itself");
        const string question="两条路由都匹配时，为什么选更长的前缀？";
        var edit=Field<TextBox>(host,"question");
        await Choose(view,"打开实时助教");
        var desk=Read<AssistantDesk>("assistant");
        var grant=Field<CheckBox>(desk,"permit");
        grant.IsChecked=true;
        grant.RaiseEvent(new RoutedEventArgs(CheckBox.ClickEvent));
        Field<TextBox>(desk,"text").Text=question;
        await Choose(desk,"把输入框文字或最近的提问设为当前问题");
        await Choose(desk,"定位最近的课堂提问");
        await Choose(desk,"用这道题准备抽答");
        await Until(()=>edit.IsVisible && edit.Text==question,"pass question");
        if(Field<CheckBox>(host,"relay").IsChecked==true || current()!=null)throw new Exception("Implicit send");
        await Choose(host,"取消本次抽答");
        var text=Field<TextBox>(desk,"text");
        text.Text="请一位同学";
        await Choose(desk,"发送到本机  Enter");
        if(current()!=null || edit.IsVisible)throw new Exception("Voice-equivalent request changed R2");
        await Choose(desk,"打开教师确认，不自动抽取");
        await Until(()=>edit.IsVisible,"reminder review");
        if(current()!=null || edit.Text!="" || Field<CheckBox>(host,"relay").IsChecked==true)
            throw new Exception("Reminder included a stale question");
        await Choose(host,"取消本次抽答");
        text.Text="请一位同学回答刚才的问题";
        await Choose(desk,"发送到本机  Enter");
        var expired=FindButton(desk,"打开教师确认，不自动抽取");
        if(expired==null)throw new Exception("Missing assistant preview");
        typeof(AssistantDesk).GetMethod("Cancel",Hidden).Invoke(desk,null);
        expired.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        if(edit.IsVisible || current()!=null)throw new Exception("Cancelled preview survived");
        typeof(AssistantDesk).GetField("anchor",Hidden).SetValue(desk,AssistantAudioTap.Now);
        typeof(AssistantDesk).GetMethod("Recognized",Hidden).Invoke(desk,
            new object[]{"助教，请帮我随机抽取一位同学来回答刚才的问题"});
        if(edit.IsVisible || current()!=null || card()!=null)throw new Exception("Implicit voice invitation");
        Render(desk,"draw-voice");
        await Choose(desk,"打开教师确认，不自动抽取");
        await Until(()=>edit.IsVisible && edit.Text==question,"voice suggestion");
        if(Field<CheckBox>(host,"relay").IsChecked==true || current()!=null || card()!=null)
            throw new Exception("Voice operation bypassed review");
        view.StopAssistant();
        Field<CheckBox>(host,"relay").IsChecked=true;
        Render(host,"draw-confirm");
        var watch=System.Diagnostics.Stopwatch.StartNew();
        await Choose(host,"确认抽取一人");
        try{await Until(()=>card()!=null && card().Painted() && card().More.IsEnabled,"shown");}
        catch{throw new Exception("No display: "+feedback.Text+" host "+Field<TextBlock>(host,"note").Text+" "+state());}
        var rendered=watch.ElapsedMilliseconds;
        if(card().Question.Text!=question || card().ShowActivated)throw new Exception("Question delivery");
        Render(card(),"draw-student");
        ClickDraw(card().More);
        await Until(()=>state()=="more","ask for time");
        var earlier=card();
        await Choose(host,"延长十秒");
        await Until(()=>state()=="shown" && card()!=null && card()!=earlier && card().Painted() && card().Ready.IsEnabled,"extended");
        var old=card();
        ClickDraw(old.Ready);
        try{await Until(()=>state()=="ready" && card()==null && done(),"ready");}
        catch{throw new Exception("Ready: "+feedback.Text+" host "+Field<TextBlock>(host,"note").Text+" "+state());}
        if(old.Content!=null || old.Question.Text!="" || (bool)current()["confirmed"])throw new Exception("Retained text or auto credit");
        await Choose(host,"记录已口答");
        await Until(()=>done() && (bool)current()["confirmed"],"confirmed");
        Render(host,"draw-record");
        await Task.Delay(550);
        await Choose(host,"更正为未口答");
        await Until(()=>done() && !(bool)current()["confirmed"],"corrected");
        await Choose(host,"更换范围或重新开轮");
        await Choose(host,"开始在线抽答");
        await Choose(host,"核对本次抽答");
        await Choose(host,"确认抽取一人");
        await Until(()=>card()!=null && card().Painted() && card().Skip.IsEnabled,"second invite");
        await Choose(host,"撤回本次邀请");
        await Until(()=>card()==null && state()=="revoked","withdraw");
        pupil.DrawLock(true);view.DrawLock(true);
        if(consent.IsChecked==true || host.IsVisible || host.Content!=null || edit.Text.Length>0)
            throw new Exception("Lock must retire the views");
        pupil.DrawLock(false);view.DrawLock(false);
        if(consent.IsChecked==true)throw new Exception("Consent resumed automatically");
        await Invoke("RefreshRun");
        await Choose(view,"停用本场助教");
        Render(view,"pilot-confirm");
        await Choose(view,"取消停用");
        if(!view.DrawAllowed())throw new Exception("Cancel disabled the assistant");
        await Choose(view,"停用本场助教");
        await Choose(view,"确认停用");
        await Until(()=>!Read<bool>("busy") && !view.DrawAllowed(),"pilot local stop");
        if(Read<Json>("localReceipt")!=null)throw new Exception("Lost response reported success");
        Render(view,"pilot-pending");
        await Choose(view,"重试");
        await Until(()=>!Read<bool>("busy") && Read<Json>("localReceipt")!=null,"pilot retry");
        if(!Read<Json>("snapshot").ContainsKey("projection"))throw new Exception("No compact tag");
        await Invoke("RefreshRun");
        var stopped=Read<Json>("snapshot");
        if(!stopped.ContainsKey("assistant_closed") || stopped.ContainsKey("draw_allowed") ||
           Convert.ToInt32(((Json)stopped["assistant_closed"])["total"])!=2)throw new Exception("Stop receipt");
        await Invoke("RefreshRun");
        if(!Read<Json>("snapshot").ContainsKey("assistant_closed"))throw new Exception("Lost compact receipt");
        await (Task)typeof(ClassroomWindow).GetMethod("RefreshRun",Hidden).Invoke(pupil,null);
        if(pupil.DrawAllowed() || Field<DrawStudentCard>(pupil,"drawCard")!=null)
            throw new Exception("Stale student permission");
        Render(view,"pilot-closed");
        File.WriteAllText("draw.txt","PASS manual, assistant handoff, R3 reminder, stale cancellation, speech preview, review, cancel, actual WS, student opt-in, shown, more, extend, ready, oral correction, revoke, lock, pilot stop, lost response, explicit retry, compact receipt; elapsed_ms="+rendered);
        return pupil;
    }
}
}
