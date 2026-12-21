using System;
using System.Collections;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Input;
using Json=System.Collections.Generic.Dictionary<string,object>;

namespace ClassEcho {
internal partial class ClassroomProbe {
    static T TeachingField<T>(DependencyObject parent,string label) where T:FrameworkElement{
        var b=parent as T;
        if(b!=null && AutomationProperties.GetName(b)==label)return b;
        for(int i=0;i<VisualTreeHelper.GetChildrenCount(parent);i++){
            var found=TeachingField<T>(VisualTreeHelper.GetChild(parent,i),label);
            if(found!=null)return found;
        }
        return null;
    }
    static async Task TeachingTest(AssistantDesk ui){
        var answer=DeskField<TextBlock>(ui,"answer");
        var text=DeskField<TextBox>(ui,"text");
        var demo=DeskField<CheckBox>(ui,"demo");
        var pending=DeskField<IList>(ui,"pendingQuestions");
        int writes=0,requests=0;
        var originalRead=ui.FetchInsights;
        var originalSave=ui.CaptureNote;
        ui.FetchInsights=(query,token)=>{requests++;return Task.FromResult<Json>(null);};
        ui.CaptureNote=key=>note=>{writes++;return Task.FromResult(true);};
        var variant=AssistantExercise.Choose("例一 range(7, -1, -2)");
        Check(variant.A=="[7, 5, 3, 1, -1]" && variant.Prompt.Contains("-2, -2)") && variant.Key=="A","negative stride");
        Check(AssistantExercise.Choose("range(5)").B=="[0, 1, 2, 3, 4, 5]" &&
            AssistantExercise.Choose("range(1,2,0)").Prompt.Contains("1, 6, 2"),"bounded range");
        Check(AssistantDesk.TeachingIntent("请看本课代办",false)=="" &&
            AssistantDesk.TeachingIntent("请看本课代办",true)=="todos","speech correction scope");
        DeskClick(ui,"核对本课互动与作答分布");
        Check(answer.Text.Contains("示例") && requests==0,"practice sent real request");
        Render(ui,"r4-example");
        DeskClick(ui,"按本题标题准备一道检验题");
        DeskClick(ui,"核对题目与参考选项");
        Check(FindButton(ui,"打开本班互动页，不传输草稿")==null,"unconfirmed quiz");
        TeachingField<ComboBox>(ui,"参考选项").SelectedIndex=1;
        DeskClick(ui,"核对题目与参考选项");
        Check(FindButton(ui,"打开本班互动页，不传输草稿")==null,"online quiz in practice");
        DeskClick(ui,"选择课件并在本机识别");
        Check(FindButton(ui,"选择一张本机课件图片")==null,"practice disk access");
        DeskClick(ui,"打开示例课件预览");
        DeskClick(ui,"遮住不应识别的内容");
        DeskClick(ui,"仅在本机识别预览中的文字");
        Check(answer.Text=="课件识别","uncommitted mask ignored");
        var frame=TeachingField<Border>(ui,"课件预览");
        var stroke=new KeyEventArgs(Keyboard.PrimaryDevice,PresentationSource.FromVisual(frame),Environment.TickCount,Key.Right);
        stroke.RoutedEvent=Keyboard.KeyDownEvent;frame.RaiseEvent(stroke);
        Check(stroke.Handled,"keyboard mask");
        Render(ui,"r4-mask");
        DeskClick(ui,"清除裁剪和遮挡");
        DeskClick(ui,"仅在本机识别预览中的文字");
        for(int i=0;i<160 && answer.Text!="核对课件";i++)await Task.Delay(50);
        ui.UpdateLayout();
        Check(answer.Text=="核对课件" && TeachingField<TextBox>(ui,"课件正文").Text.Contains("路由"),"private OCR");
        Render(ui,"r4-ocr");
        var body=TeachingField<TextBox>(ui,"课件正文");
        body.Text="操作系统使用分页管理内存。";body.Select(6,2);
        DeskClick(ui,"先在课件正文中选中一个关键词，再生成填空检验题");
        Check(TeachingField<TextBox>(ui,"检验题题干").Text.Contains("使用____管理") &&
            TeachingField<TextBox>(ui,"选项 A").Text=="分页","cloze");
        DeskClick(ui,"选择课件并在本机识别");
        DeskClick(ui,"手动补录课件文字");
        var excerpt=TeachingField<TextBox>(ui,"选用内容");
        excerpt.Text="为什么选择这一条？答案：掩码";
        DeskClick(ui,"已展示并选为当前问题");
        Check(answer.Text=="核对课件","accepted solution");
        excerpt.Text="为什么选择前缀更长的一条？";
        DeskClick(ui,"已展示并选为当前问题");
        DeskClick(ui,"下课前回访这道题");
        Check(pending.Count==1 && writes==0 && FindButton(ui,"核对后存入本次本机实录")==null,"practice note isolation");
        DeskClick(ui,"切换这道题的回访状态");
        Check(answer.Text.EndsWith("0"),"done");
        demo.IsChecked=false;
        Check(pending.Count==0,"demo retention");
        var permit=DeskField<CheckBox>(ui,"permit");
        permit.IsChecked=true;permit.RaiseEvent(new RoutedEventArgs(CheckBox.ClickEvent));
        DeskClick(ui,"选择课件并在本机识别");
        DeskClick(ui,"手动补录课件文字");
        TeachingField<TextBox>(ui,"课件正文").Text="range(1, 5, 2) 会取到 5 吗？";
        TeachingField<TextBox>(ui,"页码").Text="123";
        DeskClick(ui,"已展示并选为当前问题");
        Check(answer.Text.Contains("range") && DeskField<TextBlock>(ui,"detail").Text.Contains("123"),"source lost");
        typeof(AssistantDesk).GetField("anchor",Flags).SetValue(ui,AssistantAudioTap.Now);
        DeskAction(ui,"Recognized","助教，请先记下这个问题");
        Check(pending.Count==1 && writes==0,"unexpected persistence "+pending.Count+" "+writes+" "+answer.Text);
        DeskClick(ui,"核对后存入本次本机实录");
        Check(writes==0,"saved without confirmation");
        DeskClick(ui,"保存到本次实录复核");
        Check(writes==1 && FindButton(ui,"核对后存入本次本机实录")==null,"saved twice");
        Render(ui,"r4-todo");
        DeskClick(ui,"准备一道检验题");
        var editor=TeachingField<TextBox>(ui,"检验题题干");
        Check(editor.Text.Contains("range"),"wrong template");
        TeachingField<ComboBox>(ui,"参考选项").SelectedIndex=2;
        DeskClick(ui,"核对题目与参考选项");
        ui.UpdateLayout();
        Check(FindButton(ui,"打开本班互动页，不传输草稿")!=null,"no review destination");
        long target=0;
        ui.VisitInteractions=id=>{target=id;return true;};
        DeskClick(ui,"打开本班互动页，不传输草稿");
        Check(target==11,"wrong classroom");
        ui.VisitInteractions=null;
        editor.Text="换题";
        Check(TeachingField<ComboBox>(ui,"参考选项").SelectedIndex==0,"stale answer key");
        ui.UpdateLayout();Check(FindButton(ui,"打开本班互动页，不传输草稿")==null,"stale quiz review");
        DeskAction(ui,"Cancel");
        Check(editor.Text=="","quiz after cancel");
        text.Text="请不要查看学情";DeskAction(ui,"SubmitText");
        Check(requests==0,"negated action");
        var bound=DeskField<Json>(ui,"bound");
        long stamp=123000;
        Func<bool,Json> make=selected=>{
            var data=new Json(bound);
            data["activities"]=new[]{new {id=7,kind="quiz",status="closed",title="最长前缀匹配"+new string('题',32)},
                                      new {id=6,kind="quiz",status="closed",title="前测"}};
            data["eligible"]=32;data["source_version"]=Id();data["server_time_ms"]=++stamp;data["expires_at_ms"]=stamp+30000;
            data["signals"]=new {hand=0,help=0,slow=0,done=0};data["questions"]=null;
            data["current"]=!selected?null:new {id=7,answered=18,correct=11,options=new[]{new {key="A",count=11,correct=true},new {key="B",count=7,correct=false}}};
            data["previous"]=!selected?null:new {id=6,answered=16,correct=9,options=new[]{new {key="A",count=9,correct=true},new {key="B",count=7,correct=false}}};
            var codec=new System.Web.Script.Serialization.JavaScriptSerializer();
            return codec.Deserialize<Json>(codec.Serialize(data));
        };
        ui.FetchInsights=(query,token)=>{
            requests++;
            return Task.FromResult(make(query=="&activity=7&compare=6"));
        };
        DeskAction(ui,"Recognized","大家主要错在哪");
        ui.UpdateLayout();
        Check(requests==1 && answer.Text.Contains("在籍 32"),"insight load "+answer.Text);
        var quiz=TeachingField<ComboBox>(ui,"本题");var before=TeachingField<ComboBox>(ui,"对照题");
        Check(quiz.SelectedIndex==0 && !before.IsEnabled,"inferred a quiz");
        quiz.SelectedIndex=1;before.SelectedIndex=1;
        await Task.Delay(850);
        DeskClick(ui,"按所选活动刷新本场统计");
        Check(requests==2 && FindButton(ui,"按本题标题准备一道检验题")!=null,"lost bindings "+answer.Text);
        Render(ui,"r4-insights");
        ui.Width=320;ui.Height=470;await Task.Delay(100);Render(ui,"r4-narrow");
        ui.Width=470;ui.Height=610;
        await Task.Delay(850);
        var late=new TaskCompletionSource<Json>();
        ui.FetchInsights=(query,token)=>late.Task;
        DeskClick(ui,"按所选活动刷新本场统计");
        DeskAction(ui,"Cancel");late.SetResult(make(true));
        await Task.Delay(100);
        Check(!answer.Text.Contains("在籍"),"late result resurfaced");
        await Task.Delay(850);
        ui.FetchInsights=async (query,token)=>{await Task.Delay(8000,token);return make(true);};
        DeskClick(ui,"核对本课互动与作答分布");
        await Task.Delay(1300);
        Check(DeskField<TextBlock>(ui,"detail").Text.Contains("等待平台"),"missing progress");
        for(int attempt=0;attempt<60 && !answer.Text.Contains("无法查看");attempt++)await Task.Delay(100);
        Check(answer.Text.Contains("无法查看"),"timeout did not clear");
        ui.FetchInsights=(query,token)=>Task.FromResult(make(false));
        DeskClick(ui,"重新核对本场活动");
        Check(answer.Text.Contains("在籍"),"failed retry");
        typeof(AssistantDesk).GetField("hideAt",Flags).SetValue(ui,AssistantAudioTap.Now-1);
        DeskAction(ui,"Update");
        Check(!answer.Text.Contains("在籍"),"expired summary");
        ui.FetchInsights=originalRead;ui.CaptureNote=originalSave;
        permit.IsChecked=false;permit.RaiseEvent(new RoutedEventArgs(CheckBox.ClickEvent));
        Check(pending.Count==0 && !text.IsVisible,"withdrawal");
    }
}
}
