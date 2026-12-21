using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using ClassEcho;

// Local, exact-match semantic tests. No ASR, device, speaker or server is used.
internal static class AssistantIntentProbe {
    const string Ask="助教，请帮我随机抽取一位同学来回答刚才的问题";
    const string Stem="两条路由都匹配时，为什么不能选 /24？";
    static int checks;
    static void Check(bool ok,string label){
        if(!ok)throw new InvalidOperationException(label);
        checks++;
    }
    static void Hits(){
        var times=new List<long>();
        var commands=new HashSet<string>();
        foreach(string prefix in new[]{"","助教，","助教，请","麻烦","请你","助教，请帮我","帮我","小助教，帮忙","助教，麻烦你","AI助教，请你给我"})
        foreach(string draw in new[]{"随机抽取一位同学","选一名学生","找一个同学","邀请一位同学","抽一人","点一位"})
        foreach(string ask in new[]{"来回答刚才的问题","回答一下这道题","作答刚刚的题目","回答刚才我提的那个问题","回答方才老师问的那道题"}){
            string command=prefix+draw+ask;
            var ctx=new AssistantContext();
            string text="给定编号 "+commands.Count+"。"+Stem;
            Check(ctx.AddSpeech("r",1,0,text+"参考答案：不能公开",100,500),"speech");
            long start=Stopwatch.GetTimestamp();
            Check(AssistantContext.NeedsCaption(command),"missing lookback "+command);
            var reply=ctx.AskActive(command,600,910);
            Check(reply.Intent=="draw" && reply.DrawText==text && reply.Text==text &&
                  reply.ObservedMs==500 && ctx.CanPreview(reply,920),"preview "+command);
            times.Add(Stopwatch.GetTimestamp()-start);
            Check(commands.Add(command),"duplicate command");
            Check(!ctx.Ask("再说一次",930,940).Ok,"draw replayed");
        }
        Check(commands.Count==300 && commands.Contains(Ask),"missing primary phrase");
        times.Sort();
        Console.WriteLine("PASS 300 distinct generated text commands, preview only. Lookup ms P95 {0:F3} P99 {1:F3} max {2:F3}",
            times[284]*1000.0/Stopwatch.Frequency,times[296]*1000.0/Stopwatch.Frequency,times[299]*1000.0/Stopwatch.Frequency);
    }
    static void Misses(){
        int count=0;
        for(int i=0;i<10;i++)for(int kind=0;kind<10;kind++){
            var ctx=new AssistantContext();
            string prompt="编号 "+i+"，"+Stem;
            switch(kind){
                case 0:break;
                case 1:ctx.AddSpeech("r",1,0,prompt,100,200);break;
                case 2:ctx.AddSpeech("r",1,0,prompt,49000,50500);break;
                case 3:ctx.AddSpeech("r",1,0,prompt,50010,50700);break;
                case 4:ctx.AddSpeech("r",1,0,prompt,49000,49500,true);break;
                case 5:ctx.AddSpeech("r",1,0,prompt+"为什么是 /16？",49000,49500);break;
                case 6:ctx.AddSpeech("r",1,0,prompt,48000,49000);
                    ctx.AddSpeech("r",2,0,"刚才说错了，应该是 /16。",49000,49500);break;
                case 7:ctx.Demonstrate(null,4,"举例",47000);ctx.Demonstrate(null,5,"路由",48500);
                    ctx.AddSpeech("r",1,0,prompt,48000,49000);break;
                case 8:ctx.AddSpeech("r",1,0,prompt,49000,49500);ctx.ClearSpeech();break;
                case 9:ctx.Mark(new string('甲',121)+prompt,49000);break;
            }
            var reply=ctx.AskActive(Ask,50000,51000+i);
            Check((reply.Intent=="missing" || reply.Intent=="clarify") && reply.DrawText==null &&
                  !ctx.CanPreview(reply,51100),"unsafe evidence "+kind);
            count++;
        }
        Console.WriteLine("PASS {0} absent, stale, ambiguous, revised or unusable question fixtures",count);
    }
    static void Rejections(){
        var ctx=new AssistantContext();
        ctx.Mark(Stem,100);
        int count=0;
        foreach(string prompt in new[]{"请一位同学","抽一位学生","找一个同学","请帮我选一名学生","随机抽取一个人",
            "抽一人","点一位","邀请一位同学","请一位同学回答刚才的问题","抽取一名同学来回答刚才的问题"})
        foreach(string format in new[]{"不要{0}","先别{0}","{0}，算了","{0}，不对","{0}，等一下","投影上写着「{0}」",
            "有同学说{0}","{0}然后发给全班","{0}，再给十秒","如果我说{0}会怎么样","不是{0}","{0}，改为两人"}){
            string cmd=String.Format(format,prompt);
            var reply=ctx.AskActive(cmd,120,130);
            Check((reply.Intent=="cancel" || !reply.Ok) && reply.DrawText==null && reply.Seconds==0 &&
                  !ctx.CanPreview(reply,130),"unsafe instruction "+cmd);
            count++;
        }
        foreach(string cmd in new[]{"请三位同学回答刚才的问题","随机抽两人","张三同学回答刚才的问题","点名并发送题目",
            "请一位同学来","请个","抽一个？","给1,5秒","再给大家1 .5秒","给一千秒","请一位同学，公布答案","请\u202e一位同学"}){
            var reply=ctx.AskActive(cmd,130,150);
            Check(!reply.Ok && !ctx.CanPreview(reply,150),"accepted invalid command "+cmd);
            count++;
        }
        Console.WriteLine("PASS {0} quoted, negated, multi-step and invalid text commands",count);
    }
    static void Lifetimes(){
        var ctx=new AssistantContext();
        var first=ctx.Mark("如何比较两个地址？",100);
        Check(ctx.CanPreview(first,110),"marked question");
        ctx.Advance(2200);
        Check(ctx.AddSpeech("r",1,0,Stem,1200,1600),"late caption");
        Check(ctx.CanPreview(first,2201),"later unrelated caption displaced manual preview");
        var draw=ctx.AskActive(Ask,1700,2300);
        Check(!ctx.CanPreview(first,2301),"old manual preview");
        // Two questions within the same window require a separate selection.
        Check(draw.Intent=="clarify" && draw.Choices.Length==2,"choice");
        var selected=ctx.Select(draw.Choices.First().Id,2305);
        Check(selected.Text==Stem && ctx.CanPreview(selected,2310),"select");
        ctx.AddSpeech("r",1,1,"为什么不能选 /28？",1200,1600);
        Check(!ctx.CanPreview(selected,2320),"selected revision");
        ctx.Clear();
        ctx.Advance(5000);
        ctx.AddSpeech("r",1,1,Stem,600,900);
        ctx.AddSpeech("r",2,1,"为什么选 /30？",1200,1400);
        var late=ctx.AskActive(Ask,1000,5100);
        Check(late.DrawText==Stem && ctx.CanPreview(late,5200),"pre-press delayed caption");
        Check(!new AssistantContext().CanPreview(late,5200),"cross room");
        Check(!ctx.CanPreview(new AssistantReply("draw",late.Text,drawText:late.Text),5200),"forged preview");
        ctx.AddSpeech("r",3,1,"下一句",5200,5400);
        Check(ctx.CanPreview(late,5500),"later unrelated caption");
        ctx.AddSpeech("r",1,2,"为什么选 /16？",600,900);
        Check(!ctx.CanPreview(late,5600),"stale preview survived revision");
        var replacement=ctx.AskActive(Ask,1000,5700);
        Check(replacement.DrawText=="为什么选 /16？" && ctx.CanPreview(replacement,5701),"revision unavailable");
        ctx.ClearReply();
        Check(!ctx.CanPreview(replacement,5702),"already consumed");
        var query=ctx.Ask("刚才的问题",1000,5800);
        Check(ctx.CanPreview(query,5801) && query.DrawText==query.Text,"legacy question");
        Check(ctx.CanPreview(query,20799) && !ctx.CanPreview(query,20800),"15-second preview boundary");
        Check(!ctx.AskActive(Ask,1000,5000).Ok,"clock rollback");
        var reminder=ctx.AskActive("请一位同学",20900,20910);
        Check(!AssistantContext.NeedsCaption("请一位同学") && reminder.Intent=="draw" &&
              reminder.DrawText==null && ctx.CanPreview(reminder,20920),"reminder inherited an old question");
        ctx.Clear();
        Check(!ctx.CanPreview(reminder,20930),"old scope");
        Check(!ctx.Ask("抽一位",20940,20941).Ok,"legacy path started an action");
        Console.WriteLine("PASS late captions, revision, identity, confirmation lifetime and revocation");
    }
    static void LocalCommands(){
        var ctx=new AssistantContext();
        foreach(string cmd in new[]{"再说一次","请重播","助教，再说一遍","再播一次","麻烦你重复一下"})
            Check(ctx.AskActive(cmd,100,110).Intent=="repeat" && !AssistantContext.NeedsCaption(cmd),"replay "+cmd);
        foreach(string cmd in new[]{"停播","请停止播报","助教先静音","先别说了","停止播放"})
            Check(ctx.AskActive(cmd,110,120).Intent=="mute","mute "+cmd);
        foreach(string cmd in new[]{"算了","先别发","不要抽","停","取消计时"})
            Check(ctx.AskActive(cmd,120,130).Intent=="cancel","cancel "+cmd);
        foreach(string cmd in new[]{"给大家十秒","让同学们思考十秒","倒数10秒","请给同学十秒准备时间","设置一个十秒的倒计时",
            "助教，开个十秒的计时器","开始倒计时十秒","帮我留十秒钟","给大家十秒想想","再给大家10秒"})
            Check(ctx.AskActive(cmd,130,140).Seconds==10,"timer "+cmd);
        Check(ctx.AskActive("一分钟倒计时",140,150).Seconds==60,"minute");
        Check(ctx.AskActive("助教，倒数半分钟",150,160).Seconds==30,"half");
        Check(ctx.AskActive("给大家十分钟",160,170).Seconds==600,"max");
        Check(!ctx.AskActive("倒数601秒",170,180).Ok,"too long");
        foreach(var spelling in new[]{"庭","先庭","先亭","婷","廷"}){
            Check(ctx.AskSpoken(spelling,190,200).Intent=="cancel","speech safe stop");
            Check(ctx.AskActive(spelling,190,200).Intent!="cancel","text unexpectedly rewritten");
            Check(ctx.AskSpoken("请分析庭院",190,200).Intent!="cancel","embedded character");
        }
        Console.WriteLine("PASS local replay, mute, cancellation and timer phrases");
    }
    static int Main(){
        Console.OutputEncoding=new System.Text.UTF8Encoding(false);
        try{Hits();Misses();Rejections();Lifetimes();LocalCommands();}
        catch(Exception error){Console.Error.WriteLine("FAIL after {0} checks: {1}",checks,error.Message);return 1;}
        Console.WriteLine("PASS {0} synthetic checks",checks);
        return 0;
    }
}
