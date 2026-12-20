// Loopback only. Actual resource cache, HTTP stream, LAN permits and TLS implementation.
using System;
using System.IO;
using System.Net;
using System.Linq;
using System.Diagnostics;
using System.Threading;
using System.Threading.Tasks;
using System.Security.Cryptography;
using System.Web.Script.Serialization;
using Json=System.Collections.Generic.Dictionary<string,object>;

namespace ClassEcho {
class ResourceProbe {
    static ClassroomApi api;
    static string run,offer;
    static int active,peak;
    static long bytes;
    static readonly CancellationTokenSource stop=new CancellationTokenSource();
    class Seat : IDisposable {
        readonly string token;
        string node;
        internal volatile string id;
        internal readonly LanChannel channel=new LanChannel(new LanAdapter{Address=IPAddress.Loopback});
        internal ResourceCache cache;
        internal Task monitor;
        internal Seat(string value){token=value;}
        internal async Task Pulse() {
            long start=LanChannel.Clock;
            var pulse=await api.Call("runs/"+run+"/lan/pulse",new {epoch=1,version=2,node,
                address=channel.Address,port=channel.Port,pin=channel.Pin,resource_client=true,resource_grant=id},token);
            channel.Apply(pulse,start);
            node=(string)pulse["node"];
        }
        internal async Task Watch() {
            while(!stop.IsCancellationRequested) {
                await Task.Delay(id==null?4100:1450);
                if(!stop.IsCancellationRequested)await Pulse();
            }
        }
        async Task<Json> Action(string action,string source=null) {
            return await api.ResourceAction(token,id,action,cache.Digest,source);
        }
        internal async Task Start(string intent) {
            await Pulse();
            var grant=await api.Call("resource-grants",new {run_id=run,epoch=1,version=2,node,intent},token);
            id=(string)grant["grant_id"];cache=new ResourceCache(grant);
            monitor=Watch();
            await api.ResourceOrigin(token,id,cache,stop.Token);
            cache.Verify(stop.Token);await Action("share","origin");
            channel.Resource=cache;channel.Offer=offer=id;
            Console.WriteLine("origin verified: "+cache.Offset);
        }
        internal async Task Student(int seat) {
            await Pulse();
            var grant=await api.Call("resource-grants",new {run_id=run,epoch=1,version=2,node,offer},token);
            id=(string)grant["grant_id"];cache=new ResourceCache(grant);
            await Action("queue");
            monitor=Watch();
            var timer=Stopwatch.StartNew();int failures=0;
            while(cache.Offset<cache.Size) {
                if(monitor.IsFaulted)await monitor;
                if(timer.Elapsed.TotalMinutes>4)throw new TimeoutException();
                if(channel.Allowed(id)){
                    try{
                        var count=Interlocked.Increment(ref active);
                        lock(stop)peak=Math.Max(count,peak);
                        await Task.Run(()=>channel.Receive(id,null,null,cache));
                    }catch(Exception){if(++failures>8)throw;}
                    finally{Interlocked.Decrement(ref active);}
                }
                if(cache.Offset<cache.Size)await Task.Delay(700);
            }
            Interlocked.Add(ref bytes,cache.Offset);
            string dir=Directory.CreateDirectory("seat-"+seat).FullName;
            await Action("check");
            await Task.Run(()=>cache.Export(dir,"lesson.zip",false,stop.Token,()=>Action("release","lan").GetAwaiter().GetResult()));
            using(var sha=SHA256.Create())using(var f=File.OpenRead(Path.Combine(dir,"lesson.zip")))
                if(LanChannel.Hex(sha.ComputeHash(f))!=cache.Digest)throw new InvalidDataException();
            await Action("saved","lan");
            if((string)(await Action("status"))["state"]!="saved")throw new InvalidDataException();
            id=null;
            Console.WriteLine("verified seat "+seat+" in "+timer.ElapsedMilliseconds+"ms");
        }
        internal async Task Warm(int seat) {
            var grant=await api.Call("resource-grants",new {run_id=run,epoch=1,version=2,node,offer},token);
            if(!cache.Matches(grant))throw new InvalidDataException();
            id=(string)grant["grant_id"];
            await Action("check");
            string dir=Directory.CreateDirectory("warm-"+seat).FullName;
            await Task.Run(()=>cache.Export(dir,"lesson.zip",false,stop.Token,()=>Action("release","cache").GetAwaiter().GetResult()));
            await Action("saved","cache");id=null;
        }
        public void Dispose(){channel.Dispose();if(cache!=null)cache.Dispose();}
    }
    static void Boundaries() {
        foreach(int n in new[]{1,ResourceCache.Block-1,ResourceCache.Block,ResourceCache.Block+1,512*ResourceCache.Block}) {
            byte[] block=new byte[ResourceCache.Block];
            var data=new Json{{"revision",1},{"size",n},{"resource_id","lab"}};
            using(var sha=SHA256.Create()){
                for(int i=0;i<n;i+=block.Length)sha.TransformBlock(block,0,Math.Min(n-i,block.Length),block,0);
                sha.TransformFinalBlock(block,0,0);
                data.Add("digest",LanChannel.Hex(sha.Hash));
            }
            using(var file=new ResourceCache(data)){
                for(int i=0;i<n;i+=block.Length)file.Append(i+block.Length>n?new byte[n-i]:block);
                file.Verify(stop.Token);
                if(n>1)continue;
                foreach(var name in new[]{"../bad.zip","bad.html","CON.zip","a.exe:evil.zip","a\u202E.exe"}) {
                    try {file.Export(Environment.CurrentDirectory,name,false,stop.Token,()=>{});}
                    catch(InvalidDataException){continue;}
                    throw new Exception("invalid name accepted");
                }
                file.Export(Environment.CurrentDirectory,"test.zip",false,stop.Token,()=>{});
                bool rejected=false;
                try {file.Export(Environment.CurrentDirectory,"test.zip",false,stop.Token,()=>{});}
                catch(IOException){rejected=true;}
                if(!rejected)throw new Exception("overwrite");
            }
        }
        var invalid=new Json{{"revision",1},{"resource_id","x"},{"size",0},{"digest",new string('0',64)}};
        foreach(var n in new[]{0,-1,512*ResourceCache.Block+1}) {
            invalid["size"]=n;
            try {using(new ResourceCache(invalid)){}}
            catch(InvalidDataException){continue;}
            throw new Exception("invalid size accepted");
        }
        invalid["size"]=1;
        using(var cache=new ResourceCache(invalid)){
            cache.Append(new byte[]{88});
            bool rejected=false;
            try {cache.Export(Environment.CurrentDirectory,"corrupt.zip",false,stop.Token,()=>{});}
            catch(InvalidDataException){rejected=true;}
            if(!rejected || !cache.Broken || File.Exists("corrupt.zip"))throw new Exception("corrupt export");
        }
        string dir=Directory.GetDirectories(Environment.CurrentDirectory,"ClassEcho-Resources-v1-*").Single();
        string orphan=Path.Combine(dir,"ce-"+Guid.NewGuid().ToString("N")+".sealed");
        string other=Path.Combine(dir,"ce-"+Guid.NewGuid().ToString("N")+".sealed");
        File.WriteAllBytes(orphan,System.Text.Encoding.ASCII.GetBytes("ClassEcho.ResourceCache.v1\n..."));
        File.WriteAllText(other,"unrelated");
        using(new ResourceCache(invalid)){}
        if(File.Exists(orphan) || File.ReadAllText(other)!="unrelated")throw new Exception("orphan cleanup");
        File.Delete(other);
        Console.WriteLine("boundaries passed");
    }
    static async Task Run() {
        ServicePointManager.DefaultConnectionLimit=64;
        ThreadPool.SetMinThreads(64,64);
        var codec=new JavaScriptSerializer();
        var settings=codec.Deserialize<Json>(File.ReadAllText("input.json"));
        api=new ClassroomApi((string)settings["origin"]);
        run=(string)settings["run"];
        var tokens=((System.Collections.IEnumerable)settings["tokens"]).Cast<string>().ToArray();
        using(var teacher=new Seat(tokens[0])){
            await teacher.Start((string)settings["intent"]);
            var students=tokens.Skip(1).Select(v=>new Seat(v)).ToArray();
            try {
                var timer=Stopwatch.StartNew();
                await Task.WhenAll(students.Select((s,i)=>s.Student(i)));
                long cold=timer.ElapsedMilliseconds;
                for(int i=0;i<students.Length;i+=4)
                    await Task.WhenAll(students.Skip(i).Take(4).Select((s,j)=>s.Warm(i+j)));
                File.WriteAllText("result.json",codec.Serialize(new{students=students.Length,peak,bytes,cold,total=timer.ElapsedMilliseconds}));
                stop.Cancel();
                await Task.WhenAll(students.Select(x=>x.monitor).Concat(new[]{teacher.monitor}));
            }finally{foreach(var seat in students)seat.Dispose();}
        }
    }
    public static int Main(){
        try {Boundaries();Run().GetAwaiter().GetResult();return 0;}
        catch(Exception ex){Console.Error.WriteLine(ex);return 1;}
    }
}
}
