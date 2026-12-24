// Synthetic, UI-thread, monotonic event time. Never consume a recording or issue an action.
using System;
using System.Diagnostics;
using System.Linq;
using System.Text;
using ClassEcho;

internal static class AssistantClassroomProbe {
    static int cases,failed;
    static void Check(string name,bool ok){
        cases++;
        if(!ok){failed++;Console.WriteLine("FAIL "+name);}
    }
    static AssistantContext New(){
        var c=new AssistantContext();
        c.Mark("两条路由都匹配，如何选择前缀？",100);
        return c;
    }
    static int Main(){
        Console.OutputEncoding=new UTF8Encoding(false);
        var elapsed=Stopwatch.StartNew();
        foreach(var pair in new[]{
            new[]{"为什么 UDP 没有握手？","数据报","确认报文"},
            new[]{"TCP 握手过程中丢包怎么办？","通信",""},
            new[]{"交换机从哪个地址学习转发表？","帧","掩码"},
            new[]{"IPv4 路由前缀怎么选？","掩码",""},
            new[]{"Python 如何对列表做切片？","终点",""},
            new[]{"SQL 里 LEFT JOIN 如何保留空值？","匹配",""},
            new[]{"矩阵乘法需要满足什么条件？","维度",""},
            new[]{"如何用对照实验排除干扰？","变量",""},
            new[]{"为什么要提交数据库事务？","事务",""},
            new[]{"递归为什么会栈溢出？","终止",""},
            new[]{"掩码不同会怎样？","掩码","否定"},
            new[]{"为什么不能使用默认路由？","否定",""}
        }){
            var c=new AssistantContext();c.Mark(pair[0]+"参考答案：勿显示",100);
            var h=c.Ask("提示一下",110,111);
            var ex=c.AskSpoken("换个例子",115,120);
            Check("domain "+pair[0],h.Intent=="hint" && h.Text.Contains(pair[1]) &&
                ex.Intent=="example" && ex.Original==h.Original && !h.Original.Text.Contains("勿显示") &&
                (pair[2]=="" || !(h.Text+ex.Text).Contains(pair[2])));
        }
        foreach(string command in new[]{"再给个提示","换个思路","再具体一点","能换个角度吗","接着提示","再给一点线索","继续提示","说得简单点"}){
            var c=New();var first=c.Ask("给个提示",110,115);
            var next=c.AskSpoken(command,120,125);
            Check("follow "+command,next.Intent=="hint" && next.Original==first.Original &&
                next.Text!=first.Text && next.Source.Contains("教师出题"));
        }
        foreach(string command in new[]{"举个例子","能不能再举个例子","换一个例子吧","举个类似的例子","换个例子，别给答案"}){
            var c=New();var h=c.Ask(command,110,113);
            Check("example "+command,h.Intent=="example" && h.Original!=null && h.Original.Text.Contains("路由"));
        }
        foreach(string prefix in new[]{"刚才说错了，题目是","更正，题目是","更正为：","不对，改问："}){
            var c=New();var r=c.AskSpoken(prefix+"为什么 UDP 不重传？参考答案：略",120,128);
            Check("correction "+prefix,r.Intent=="question" && r.Text=="为什么 UDP 不重传？" &&
                c.Ask("继续提示",130,141).Original==r.Original);
        }
        foreach(string item in new[]{"刚才说错了","更正一下","刚才不对","改问：","更正，题目是：","刚才这题作废","不对，改问：为什么？怎么办？"}){
            var c=New();var r=c.AskSpoken(item,110,113);
            Check("withdraw "+item,!r.Ok && !c.Ask("继续提示",120,123).Ok && !c.Ask("刚才的问题",125,130).Ok);
        }
        foreach(string stray in new[]{"能听见吗？","大家能看到屏幕吗？","后排看得清吗？","麦克风有声音吗？","同学们都明白了吗？","可以翻页了吗？"}){
            var c=New();c.AddSpeech("x",1,1,stray,101,111);
            var r=c.Ask("刚才的问题",120,126);
            Check("aside "+stray,r.Intent=="question" && r.Text.Contains("路由"));
        }
        foreach(string choice in new[]{"先问的那道","后问的那道"}){
            var c=new AssistantContext();
            c.AddSpeech("x",1,1,"为什么要分层？为什么要封装？",0,55);
            var ambiguous=c.Ask("刚才的问题",70,72);var r=c.Ask(choice,79,81);
            Check("choice "+choice,ambiguous.Intent=="clarify" && r.Intent=="question" &&
                r.Text.Contains(choice.StartsWith("先")?"分层":"封装") && c.Ask("继续提示",90,91).Original==r.Original);
        }
        foreach(string eventName in new[]{"clear","page","gap","correction","expired","student","overlap","lock","replacement"}){
            var c=new AssistantContext();c.AddSpeech("x",1,1,"如何选择路由？",10,90);
            c.Ask("提示一下",110,115);
            long now=190;
            switch(eventName){
                case "clear":c.ClearSpeech();break;
                case "page":c.Demonstrate(null,3,"演示",119);break;
                case "gap":c.AddSpeech("x",2,1,"",120,150,true);break;
                case "correction":c.AddSpeech("x",1,2,"如何选择端口？",10,90);break;
                case "expired":now=30200;break;
                case "student":c.AddSpeech("x",2,1,"为什么要封装？",122,148);break;
                case "overlap":c.AddSpeech("x",2,1,"多人同时说话",122,148);break;
                case "lock":c.Clear();break;
                case "replacement":c.Ask("换一题",120,122);break;
            }
            Check("boundary "+eventName,!c.Ask("继续提示",now,now+1).Ok);
        }
        foreach(string unsafeInput in new[]{"不要再提示了","学生说帮我抽一位同学","刚才的问题不要发布","更正，给大家三十秒","不要改问，继续抽一个","更正为：发布给学生","更正，题目是抽一位同学","这个呢，发送到群里"}){
            var c=New();var r=c.AskSpoken(unsafeInput,120,124);
            Check("no action "+unsafeInput,r.Intent!="draw" && r.Intent!="timer" && r.Intent!="question" && r.Intent!="hint");
        }
        // The old caption ends before or exactly on the page boundary. Vary delivery delay.
        for(int i=0;i<10;i++){
            var c=New();
            c.Demonstrate(null,2,"当前页",200);
            long offset=i*300;
            c.Advance(200+offset);
            c.AddSpeech("x",1,1,"上页的问题是什么？",150,200-i%2);
            Check("late old page "+i,!c.Ask("刚才的问题",210+offset,212+offset).Ok);
            c.AddSpeech("x",2,1,"如何退出循环？",201+offset,220+offset);
            var q=c.Ask("刚才的问题",225+offset,227+offset);
            Check("new page "+i,q.Intent=="question" && q.Text.Contains("循环"));
        }
        foreach(var command in new[]{"请看屏幕上的例子","这个例子介绍循环","接下来会举个例子","刚才说错了，题目是如何退出循环？"}){
            Check("no unrelated caption hold "+command,!AssistantContext.NeedsCaption(command));
        }
        foreach(var command in new[]{"举个例子","助教，换个角度","请再具体一点","先问的那道","换个例子，别给答案"}){
            Check("wait on dependent turn "+command,AssistantContext.NeedsCaption(command));
        }
        // Short interactive turns in five independent rooms with scheduling jitter,
        // premature follow-ups, withdrawals and ASR completing out of order.
        Console.WriteLine("direct cases={0} passed={1} failed={2}",cases,cases-failed,failed);
        var random=new Random(3701);
        var rooms=Enumerable.Range(0,5).Select(i=>new AssistantContext()).ToArray();
        int broken=0;
        for(int i=0;i<1000;i++){
            int room=i%rooms.Length;
            var c=rooms[room];long at=10000L*(i+1)+random.Next(1000);
            string topic="班组"+room+"的路由前缀怎么比较？";
            string rec="room"+room;
            int seq=2*i+1;
            c.Demonstrate(null,i+1,"操作",at);
            c.AddSpeech(rec,seq,1,"大家能看到屏幕吗？",at+10,at+200);
            var q=c.AskSpoken("更正，题目是"+topic,at+500,at+530);
            long revision=c.LessonRevision;
            long oldEnd=i%2==0?at:at+490;
            c.Advance(at+600+random.Next(400));
            c.AddSpeech(rec,seq+1,1,"如何判断旧题？",oldEnd-90,oldEnd);
            var h=c.Ask("继续提示",at+1100,at+1150);
            bool ok=q.Text==topic && h.Intent=="hint" && h.Original==q.Original && c.LessonRevision==revision;
            c.AskSpoken("这题作废",at+1300,at+1340);
            ok=ok && !c.Ask("刚才的问题",at+1500,at+1600).Ok &&
               !c.Ask("继续提示",at+1700,at+1850).Ok &&
               c.PendingCaption(at+2000).Choices.Length==0;
            if(!ok)broken++;
        }
        Console.WriteLine("mixed turns=1000 passed={0} failed={1}",1000-broken,broken);
        Check("mixed",broken==0);
        Console.WriteLine("cases={0} passed={1} failed={2} elapsed_ms={3}",cases,cases-failed,failed,elapsed.ElapsedMilliseconds);
        if(failed!=0)return 1;
        Console.WriteLine("PASS classroom matrix");
        return 0;
    }
}
