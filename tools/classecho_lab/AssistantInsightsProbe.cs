using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using System.Web.Script.Serialization;
using ClassEcho;
using Json=System.Collections.Generic.Dictionary<string,object>;

// Real FastAPI payloads, deserialized exactly as in ClassroomApi.Send.
internal static class AssistantInsightsProbe {
    static readonly JavaScriptSerializer Codec=new JavaScriptSerializer { MaxJsonLength=524288 };
    static Json frames,bound;
    static long activity,compare,qna;
    static int rejected;
    static Json Frame(string name){return Codec.Deserialize<Json>((string)frames[name]);}
    static Json Current(Json data){return (Json)data["current"];}
    static IList Options(Json data){return (IList)Current(data)["options"];}
    static IList Candidates(Json data){return (IList)data["activities"];}
    static void Check(bool ok,string why){if(!ok)throw new Exception(why);}

    static void Reject(string label,Action<Json> change,long start=100,long now=150,long last=0,
                       string frame="complete"){
        var data=Frame(frame);
        change(data);
        try {
            AssistantInsights.Read(data,bound,activity,compare,qna,start,now,last);
            throw new Exception("Accepted invalid frame: "+label);
        } catch(InvalidDataException) {}
          catch(KeyNotFoundException) {}
          catch(InvalidCastException) {}
          catch(InvalidOperationException) {}
        rejected++;
    }

    static void VerifyFrames(){
        Check((bool)bound["is_host"] && (bool)bound["assistant_allowed"],"Host lease missing");
        var discovery=AssistantInsights.Read(Frame("discovery"),bound,0,0,0,100,150,0);
        Check(discovery.Activities.Count==3 && discovery.Current==null && discovery.Previous==null
            && discovery.Open==0 && discovery.Eligible==2,"Discovery guessed a sample");
        var empty=AssistantInsights.Read(Frame("empty"),bound,activity,0,0,100,150,0);
        Check(empty.Current.Answered==0 && empty.Current.Correct==0 && empty.Current.Issue==null
            && !empty.Current.Summary(2).Contains("0/0"),"Empty sample");
        var questions=AssistantInsights.Read(Frame("questions"),bound,0,0,qna,100,150,0);
        Check(questions.Open==2 && questions.Anonymous==1 && questions.Current==null,"Anonymous totals");
        var pair=AssistantInsights.Read(Frame("pair"),bound,activity,compare,0,100,150,0);
        Check(pair.Current.Activity.Title=="第二问" && pair.Previous.Activity.Title=="第一问"
            && pair.Current.Answered==2 && pair.Current.Correct==1 && pair.Previous.Answered==1
            && pair.Previous.Correct==1 && pair.Current.Distribution.Contains("A 1")
            && pair.Current.Distribution.Contains("B 1") && pair.Current.Issue.Contains("A")
            && pair.Current.Summary(2).Contains("1/2") && pair.Previous.Summary(2).Contains("1/1"),
            "Mixed denominators or duplicate vote");
        var complete=AssistantInsights.Read(Frame("complete"),bound,activity,compare,qna,100,150,0);
        Check(complete.Qna==qna && complete.Current.Activity.Id==activity && complete.Previous.Activity.Id==compare
            && complete.Help==0 && complete.Anonymous==1 && complete.Until==30100,"Combined frame");
        var help=AssistantInsights.Read(Frame("help"),bound,activity,compare,qna,100,150,0);
        Check(help.Help==1 && help.Advice()!=complete.Advice(),"Outstanding help should change advice");
        var unkeyed=AssistantInsights.Read(Frame("unkeyed"),bound,activity,0,0,100,150,0);
        Check(unkeyed.Current.Answered==2 && unkeyed.Current.Correct<0 && unkeyed.Current.Issue==null
            && unkeyed.Current.Summary(2).Contains("无标准答案")
            && !unkeyed.Current.Summary(2).Contains("答对"),"Invented answer key");
    }

    static void VerifyRejections(){
        long stamp=Convert.ToInt64(Frame("complete")["server_time_ms"]);
        Reject("legacy context",x=>{},frame:"context");
        Reject("foreign run",x=>x["run_id"]=new string('f',32));
        foreach(string key in new[]{"epoch","version","lesson","offering"})
            Reject("mixed "+key,x=>x[key]=Convert.ToInt32(x[key])+1);
        Reject("replay",x=>{},last:stamp);
        Reject("late response",x=>{},last:stamp+1);
        Reject("clock reversal",x=>{},now:99);
        Reject("expired in transit",x=>{},now:30100);
        Reject("already expired",x=>x["expires_at_ms"]=stamp);
        Reject("long lease",x=>x["expires_at_ms"]=stamp+30001);
        Reject("bad version",x=>x["source_version"]="no");
        Reject("negative roster",x=>x["eligible"]=-1);
        Reject("noninteger",x=>x["eligible"]=2.0m);
        Reject("outside roster",x=>x["eligible"]=1);
        Reject("signal overlap",x=>{var s=(Json)x["signals"];s["help"]=2;s["hand"]=1;});
        Reject("anonymous overflow",x=>((Json)x["questions"])["anonymous"]=3);
        Reject("different qna",x=>((Json)x["questions"])["id"]=activity);
        Reject("archived",x=>((Json)Candidates(x)[1])["status"]="archived");
        Reject("draft",x=>((Json)Candidates(x)[2])["status"]="draft");
        Reject("not a quiz",x=>((Json)Candidates(x)[1])["kind"]="qna");
        Reject("duplicate activity",x=>Candidates(x)[2]=Candidates(x)[1]);
        Reject("comparison newer than current",x=>{
            var items=Candidates(x);
            object old=items[2];items[2]=items[1];items[1]=old;
        });
        Reject("changed activity",x=>Current(x)["id"]=compare);
        Reject("unbound previous",x=>((Json)x["previous"])["id"]=activity);
        Reject("missing respondent",x=>Current(x)["answered"]=1);
        Reject("too many respondents",x=>Current(x)["answered"]=3);
        Reject("invalid option",x=>((Json)Options(x)[1])["key"]="A");
        Reject("missing option",x=>Current(x)["options"]=new object[]{Options(x)[0]});
        Reject("negative option",x=>((Json)Options(x)[0])["count"]=-1);
        Reject("histogram mismatch",x=>((Json)Options(x)[0])["count"]=2);
        Reject("answer count mismatch",x=>Current(x)["correct"]=0);
        Reject("missing key count",x=>Current(x)["correct"]=null);
        Reject("invented key",x=>((Json)Options(x)[1])["correct"]=false);
        Reject("nonboolean key",x=>((Json)Options(x)[0])["correct"]=0);
    }

    static void Main(){
        frames=Codec.Deserialize<Json>(Console.In.ReadToEnd());
        bound=Frame("bound");
        activity=Convert.ToInt64(frames["activity"]);
        compare=Convert.ToInt64(frames["compare"]);
        qna=Convert.ToInt64(frames["qna"]);
        VerifyFrames();
        VerifyRejections();
        Console.WriteLine("PASS R4 AssistantInsights.Read 7 live synthetic frames, {0} rejected",rejected);
    }
}
