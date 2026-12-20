// Compiled with the real client sources, using only a loopback fixture.
using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using Json=System.Collections.Generic.Dictionary<string,object>;
namespace ClassEcho {
internal static class CompactProbe {
    static void Check(bool ok,string reason) { if(!ok)throw new Exception(reason); }
    static async Task CheckWire(string origin) {
        var api=new ClassroomApi(origin);
        var c=new ClassroomSessionCoordinator{Compact=true,Device=new Json{{"token","synthetic"}}};
        var one=c.Refresh(api,"demo");
        var two=c.Refresh(api,"demo");
        await Task.WhenAll(one,two);
        Check(Object.ReferenceEquals(one.Result,two.Result),"single flight");
        c.Snapshot=one.Result;
        var shrunk=await c.Refresh(api,"demo");
        Check(CompactProjection.Yes(shrunk,"same") && shrunk.ContainsKey("targets"),"lost target");
        c.Snapshot=shrunk;
        var full=await c.Refresh(api,"demo");
        Check(!full.ContainsKey("targets") && Equals(full["version"],2),"reset must discard old fields");
        c.Snapshot=full;
        var stale=c.Refresh(api,"demo");
        c.Device=null;
        Check((await stale)==null && c.Snapshot==null,"late refresh on public PC");
        c.Device=new Json{{"token","synthetic"}};
        foreach(int code in new[]{429,503,304,403}) {
            try {await c.Refresh(api,code.ToString());throw new Exception("accepted error");}
            catch(ClassroomError e) {
                Check(e.Status==code,"wrong status "+code+" got "+e.Status);
                if(code!=429 && code!=503)continue;
                Check(e.RetryAfter>=38,"shortened Retry-After");
                c.Delay(e.RetryAfter);
            }
            try {await c.Refresh(api,code.ToString());throw new Exception("early retry");}
            catch(ClassroomError next) { Check(next.Status==429 && next.RetryAfter>=38,"retry guard"); }
            c.Device=new Json{{"token","synthetic"}};
        }
        c.Learning=c.InvitationDelta=true;
        for(int i=0;i<50;i++) {
            c.Device=new Json{{"token","test"+i},{"role","student"}};
            Check(c.Snapshot==null,"account change kept state");
            var first=await c.Refresh(api,"private");
            Check(first.ContainsKey("invitations"),"initial private snapshot missing");
            c.Snapshot=first;
            var next=await c.Refresh(api,"private");
            Check(Object.ReferenceEquals(first["invitations"],next["invitations"]),"same projection lost reminder");
            c.Snapshot=next;
            var revoked=await c.Refresh(api,"private");
            Check(!revoked.ContainsKey("invitations"),"revoked invitation survived reset");
            c.Snapshot=revoked;
            var old=await c.Refresh(api,"private");
            Check(old.ContainsKey("invitations"),"legacy reply lost");
        }
        c.Device=null;
        Check(c.Snapshot==null,"exit retained snapshot");
        var tag=new string('a',32);
        var rows=new[]{new Json{{"edge","a"},{"expires",99}},new Json{{"edge","b"},{"expires",99}}};
        var prior=new Json{{"node","demo"},{"items",rows},{"peers",new Json[0]},{"receipts",new Json[0]},{"projection",tag}};
        var reply=new Json{{"same",true},{"node","demo"},{"server_time",10},{"expires",28},{"projection",tag},
                           {"deadlines",new Json{{"a",12}}}};
        var copy=CompactProjection.Pulse(prior,reply);
        var remaining=(Json[])copy["items"];
        Check(remaining.Length==1 && Equals(remaining[0]["expires"],12) && CompactProjection.Tag(copy)==null &&
              Equals(rows[0]["expires"],99),"edge was revived, aliased or extended");
    }

    public static void Main(string[] args) {
        try { CheckWire(args[0]).GetAwaiter().GetResult(); }
        catch(Exception e) { Console.Error.WriteLine(e.GetType().Name+" "+e.Message);Environment.ExitCode=1;return; }
        var rounds=new List<int[]>();
        for(int r=0;r<3;r++) {
            var delays=Enumerable.Range(0,200).Select(i=>new ClassroomSessionCoordinator().Delay(3)).ToArray();
            Check(delays.Distinct().Count()>1 && delays.Min()>=3,"no jitter");
            rounds.Add(delays);
        }
        Console.WriteLine(new JavaScriptSerializer().Serialize(rounds));
    }
}
}
