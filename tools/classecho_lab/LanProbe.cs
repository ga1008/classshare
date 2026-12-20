using System;
using System.Collections.Generic;
using System.Linq;
using System.IO;
using System.Net;
using System.Threading;
using System.Diagnostics;
using System.Windows.Controls;
using System.Reflection;
using Forms=System.Windows.Forms;
using Drawing=System.Drawing;
using System.Threading.Tasks;
using Json=System.Collections.Generic.Dictionary<string,object>;

namespace ClassEcho {
internal partial class ClassroomProbe {
    static LanAdapter Lab() {
        return new LanAdapter {Address=IPAddress.Loopback,Mask=IPAddress.Parse("255.255.255.0"),Name="测试教室"};
    }
    static Json[] Items(Json obj) {return ((System.Collections.IEnumerable)obj["items"]).Cast<Json>().ToArray();}
    sealed class Endpoint : IDisposable {
        internal LanChannel c=new LanChannel(Lab());
        internal string node,token,path;
        internal ClassroomApi api;
        internal async Task<Json> Pulse() {
            long t=LanChannel.Clock;
            var state=await api.Call(path+"/lan/pulse",new {epoch=1,version=2,node=node,address=c.Address,port=c.Port,pin=c.Pin},token);
            node=(string)state["node"];
            c.Apply(state,t);
            return state;
        }
        internal Task<Json> Do(string action,string job=null,string edge=null,string source=null,string target=null) {
            return api.Call(path+"/lan/command",new {command_id=Id(),deadline=Due(),epoch=1,version=2,node=node,action=action,job=job,edge=edge,source=source,target=target},token);
        }
        public void Dispose(){c.Dispose();}
    }
    static async Task BookmarkTest() {
        string dir,pass="Synthetic book 92",key=Id(),lost=Id();
        var pcm=new byte[32000*9];
        int elapsed=-1;
        using(var vault=ClassroomVault.Create(Environment.CurrentDirectory,pass,"owner",Id(),"lab",false)){
            dir=vault.Folder;
            vault.Data.Running=true;vault.Save();
            await ClassroomAudio.Pump(vault,new MemoryStream(pcm),0,(ms,level)=>{
                elapsed=ms;
                if(ms==3700 && vault.MarkAt(key,ms,false)!=3700)throw new Exception("Clock");
            });
            if(elapsed!=9000 || vault.MarkAt(key,elapsed,false)!=3700 || vault.Bookmarks().Count!=1 ||
                vault.MarkAt(lost,0,true)!=-1)throw new Exception("Duplicate or false receipt");
            vault.Annotate(key,"never-in-plaintext");
            vault.MarkAt(lost,elapsed+1500,false);
            if(System.Text.Encoding.UTF8.GetString(File.ReadAllBytes(Path.Combine(dir,"bookmarks.ce"))).Contains("never-in-plaintext"))
                throw new Exception("Plaintext");
        }
        try{using(var other=ClassroomVault.Open(dir,pass,"wrong",false)){throw new Exception("Wrong owner");}}
        catch(System.Security.Cryptography.CryptographicException){}
        using(var vault=ClassroomVault.Open(dir,pass,"owner",false)){
            if(vault.Data.LastMs!=9000 || !vault.Bookmarks()[1].Gap || vault.Bookmarks()[0].Note!="never-in-plaintext"
                || vault.MarkAt(key,0,true)!=3700)throw new Exception("Power cut");
            vault.Data.Running=true;
            await ClassroomAudio.Pump(vault,new MemoryStream(pcm),9000,(ms,level)=>elapsed=ms);
            vault.Data.Running=false;vault.Save();
            if(!vault.Bookmarks()[1].Gap || elapsed!=18000 || vault.Data.LastMs!=18000)
                throw new Exception("Lost mark moved");
            string file=Path.Combine(dir,"bookmarks.ce");
            var bytes=File.ReadAllBytes(file);bytes[18]^=1;File.WriteAllBytes(file,bytes);
            bool rejected=false;
            try{vault.MarkAt(Id(),18000,false);}catch(Exception){rejected=true;}
            if(!rejected || !File.ReadAllBytes(file).SequenceEqual(bytes))throw new Exception("Tampering");
            vault.Verify();
        }
        File.WriteAllText("bookmarks.txt","PCM 16000Hz mono 18s / 3700ms replay 3700ms / missing 10500ms preserved after resume / owner and tamper rejected");
    }
    static async Task LanTest(ClassroomApi api,string path,string teacher,string student) {
        await BookmarkTest();
        await api.Call(path+"/policy",new {command_id=Id(),epoch=1,version=1,deadline=Due(),
            capabilities=new[]{"watch","share_request","submit","group_transfer"},seconds=1800},teacher,"PATCH");
        await Invoke("RefreshRun");
        using(var a=new Endpoint{token=teacher,path=path,api=api})
        using(var b=new Endpoint{token=student,path=path,api=api}) {
            await a.Pulse(); await b.Pulse();
            string job=(string)(await a.Do("distribute"))["job"];
            var bytes=new byte[2432354];new Random(382).NextBytes(bytes);
            File.WriteAllBytes("课程.zip",bytes);
            a.c.Files[job]=new LanPackage("课程.zip");
            var edge=(string)Items(await b.Pulse()).Single()["edge"];
            await b.Do("accept",job,edge);
            await a.Pulse();await b.Pulse();
            using(var sink=new LanSink(Environment.CurrentDirectory,edge,false)){
                await Task.Run(()=>b.c.Receive(edge,sink,null));
                if(sink.Saved==null || !File.ReadAllBytes(sink.Saved).SequenceEqual(bytes))throw new Exception("Payload invalid");
                await b.Do("received",job,edge);
            }
            if(Items(await a.Pulse()).Length!=0)throw new Exception("receipt");
        }
        File.WriteAllText("capacity.txt","Verified TLS transfer + receipt\n");
        var frame=await WindowTest();
        FilesTest();
        await Relay(api,path,teacher,student,frame);
        await StudentPanel(api,path,teacher,student,frame);
        await Panels(api,path,student,frame);
        foreach(int n in new[]{2,12,40})await Load(n,frame);
        await Load(40,frame,true);
        using(var test=new LanChannel(Lab())) {
            var grant=new Json{{"server_time",0},{"expires",1},{"items",new Json[0]}};
            test.Apply(grant,LanChannel.Clock);
            await Task.Delay(1350);
            if(!test.Closed)throw new Exception("Local lease expiry");
            try{test.Apply(grant,LanChannel.Clock);throw new Exception("Revived expired channel");}
            catch(IOException){}
        }
        File.AppendAllText("capacity.txt","Local lease expiry and refusal to resume OK\n");
        File.WriteAllText("ok.txt","Isolated app + WPF + TLS transfer, resume, relay, single-window capture, 2/12/40 concurrent viewers");

    }

    static Task RunLong(Action fn) {
        return Task.Factory.StartNew(fn,CancellationToken.None,TaskCreationOptions.LongRunning,TaskScheduler.Default);
    }
    static async Task<byte[]> WindowTest() {
        using(var lesson=new Forms.Form())
        using(var blocker=new Forms.Form()){
            foreach(var w in new[]{lesson,blocker}){
                w.FormBorderStyle=Forms.FormBorderStyle.None;w.Text="实验 "+Id();
                w.StartPosition=Forms.FormStartPosition.Manual;
                w.Bounds=new Drawing.Rectangle(40,40,1024,576);
            }
            lesson.BackColor=Drawing.Color.Teal;
            lesson.Paint+=(s,e)=>{
                using(var font=new Drawing.Font("Microsoft YaHei",30)) {
                    e.Graphics.DrawString("计算机网络    /    第 1 课",font,Drawing.Brushes.White,76,92);
                    e.Graphics.DrawString("数据如何到达另一台电脑？",font,Drawing.Brushes.White,76,210);
                }
            };
            blocker.BackColor=Drawing.Color.Magenta;
            lesson.Show();blocker.Show();blocker.BringToFront();
            var source=LanSource.Fixture(lesson.Handle);
            var frame=await Task.Run(()=>source.Capture());
            LanSource.Decode(frame);
            using(var bmp=new Drawing.Bitmap(new MemoryStream(frame))) {
                if(bmp.Width!=1024 || bmp.Height!=576)throw new Exception("Unexpected capture size");
                for(int i=0;i<bmp.Height;i+=6)for(int j=0;j<bmp.Width;j+=6) {
                    var color=bmp.GetPixel(j,i);
                    if(color.G<75)throw new Exception("Occluder or blank screen");
                }
            }
            lesson.Text="不再授权";
            try{await Task.Run(()=>source.Capture());throw new Exception("Changed source");}catch(IOException){}
            File.AppendAllText("capacity.txt","Occlusion + title change OK; JPEG bytes = "+frame.Length+"\n");
            return frame;
        }
    }
    sealed class Duplex:MemoryStream {
        internal long Offset=-1;
        internal Duplex(byte[] data):base(data){}
        public override void Write(byte[] b,int i,int n){Offset=BitConverter.ToInt64(b,i);}
    }
    static Duplex Manifest(byte[] data,int start,bool corrupt,bool partial) {
        using(var wire=new MemoryStream())
        using(var sha=System.Security.Cryptography.SHA256.Create()){
            var name=System.Text.Encoding.UTF8.GetBytes("实验.zip");
            LanChannel.WriteInt(wire,name.Length);wire.Write(name,0,name.Length);
            wire.Write(BitConverter.GetBytes((long)data.Length),0,8);
            wire.Write(sha.ComputeHash(data),0,32);
            for(int pos=start;pos<data.Length;pos+=LanPackage.Block) {
                int n=Math.Min(LanPackage.Block,data.Length-pos);
                var hash=sha.ComputeHash(data,pos,n);
                if(corrupt)hash[0]^=1;
                wire.Write(hash,0,32);wire.Write(data,pos,n);
            }
            if(partial)wire.SetLength(wire.Length-50);
            return new Duplex(wire.ToArray());
        }
    }
    static void FilesTest(){
        var data=File.ReadAllBytes("课程.zip");string edge=Id();
        File.WriteAllBytes("伪装.pdf",new byte[]{0x4d,0x5a,0,0,0});
        try{new LanPackage("伪装.pdf");throw new Exception("Renamed PE accepted");}catch(InvalidDataException){}
        foreach(var name in new[]{"../test.pdf","a.exe.pdf","COM4.pdf","a.cmd","c:\\x.pdf","a.pdf:stream.txt","x\u202etxt.pdf"})
            try{LanPackage.Validate(name,100);throw new Exception("invalid name accepted");}catch(InvalidDataException){}
        try{using(var sink=new LanSink(Environment.CurrentDirectory,Id(),true)){throw new Exception("Public device");}}
        catch(IOException){}
        using(var sink=new LanSink(Environment.CurrentDirectory,edge,false)){
            try{sink.Receive(Manifest(data,0,false,true),()=>true);throw new Exception("Missing EOF");}
            catch(EndOfStreamException){}
            int count=LanPackage.Block*2;
            if(sink.Received!=count || sink.Saved!=null)throw new Exception("Partial commit");
            try{sink.Receive(Manifest(data,count,true,false),()=>true);throw new Exception("Corrupt block");}
            catch(InvalidDataException){}
            string collision=edge.Substring(0,8)+"-实验.zip";
            File.WriteAllText(collision,"keep");
            var resume=Manifest(data,count,false,false);
            sink.Receive(resume,()=>true);
            if(resume.Offset!=count || !data.SequenceEqual(File.ReadAllBytes(sink.Saved)) || File.ReadAllText(collision)!="keep")
                throw new Exception("Wrong offset or overwrite");
        }
        using(var sink=new LanSink(Environment.CurrentDirectory,Id(),false)){
            try{sink.Receive(Manifest(data,0,false,true),()=>true);}catch(EndOfStreamException){}
        }
        if(Directory.GetFiles(Environment.CurrentDirectory,".ce-*.part").Length!=0)throw new Exception("Partial cleanup");
        File.AppendAllText("capacity.txt","Resume from byte 2097152, bad block, collision, cancellation, public PC, unsafe paths OK\n");
    }
    static async Task Relay(ClassroomApi api,string path,string teacher,string student,byte[] frame) {
        string second=(string)(await api.Call("device-login/password",new {
            label="B",role="student",identifier="n2",password="Lab-only-credential-93"}))["token"];
        await api.Call(path+"/join",new {command_id=Id(),epoch=1,version=2,deadline=Due()},second);
        using(var a=new Endpoint{token=teacher,path=path,api=api})
        using(var b=new Endpoint{token=student,path=path,api=api})
        using(var c=new Endpoint{token=second,path=path,api=api}){
            await a.Pulse();await b.Pulse();await c.Pulse();
            foreach(var type in new[]{"direct","group","collect"}) {
                Endpoint receiver=type=="collect"?a:c;
                string requested=(string)(await a.Do(type,null,null,type=="collect"?null:b.node,type=="collect"?b.node:c.node))["job"];
                string fileId=(string)Items(await b.Pulse()).Single()["edge"];
                b.c.Files[requested]=new LanPackage("课程.zip");
                await b.Do("offer",requested,fileId);
                await receiver.Do("accept",requested,fileId);
                await b.Pulse();await receiver.Pulse();
                using(var sink=new LanSink(Environment.CurrentDirectory,fileId,false)){
                    await Task.Run(()=>receiver.c.Receive(fileId,sink,null));
                    if(!File.ReadAllBytes(sink.Saved).SequenceEqual(File.ReadAllBytes("课程.zip")))throw new Exception("Mismatched package");
                    await receiver.Do("received",requested,fileId);
                }
            }
            File.AppendAllText("capacity.txt","Peer-to-peer direct, group and collection OK\n");
            string job=(string)(await a.Do("present",null,null,b.node))["job"];
            if(Items(await c.Pulse()).Length!=0 || Items(await b.Pulse()).Single().ContainsKey("secret"))
                throw new Exception("Invitation visibility");
            await b.Do("ready",job);await a.Do("show",job);
            await b.Pulse();
            string up=(string)Items(await a.Pulse()).Single(x=>(string)x["side"]=="receive")["edge"];
            string down=(string)Items(await c.Pulse()).Single()["edge"];
            b.c.Publish(job,frame);
            var got=new TaskCompletionSource<bool>();
            var first=RunLong(()=>{try{a.c.Receive(up,null,f=>a.c.Publish(job,f));}catch(IOException){}});
            for(int i=0;i<100 && a.c.Latest(job)==null;i++)await Task.Delay(10);
            if(a.c.Latest(job)==null)throw new Exception("Relay upstream");
            var last=RunLong(()=>{try{c.c.Receive(down,null,f=>got.TrySetResult(f.SequenceEqual(frame)));}catch(IOException){}});
            if(await Task.WhenAny(got.Task,Task.Delay(1500))!=got.Task || !got.Task.Result)throw new Exception("Relay downstream");
            b.c.Stop(job);await b.Do("stop",job);
            await a.Pulse();await c.Pulse();
            if(a.c.Latest(job)!=null || c.c.Live(job))throw new Exception("Revoked relay");
            await Task.WhenAny(Task.WhenAll(first,last),Task.Delay(1800));
            if(!first.IsCompleted || !last.IsCompleted)throw new Exception("Stop not applied");
        }
        File.AppendAllText("capacity.txt","3-account handover, approval, forward, student stop OK\n");
    }
    static T Field<T>(LanRoom v,string key){
        return (T)typeof(LanRoom).GetField(key,BindingFlags.Instance|BindingFlags.NonPublic).GetValue(v);
    }
    static Task CallRoom(LanRoom v,string name){
        return (Task)typeof(LanRoom).GetMethod(name,BindingFlags.Instance|BindingFlags.NonPublic).Invoke(v,null);
    }
    static async Task StudentPanel(ClassroomApi api,string path,string teacher,string student,byte[] frame) {
        using(var a=new Endpoint{token=teacher,path=path,api=api}){
            await a.Pulse();
            var session=new Json{{"token",student},{"public_device",true}};
            var id=path.Substring(5);
            var coordinator=new ClassroomSessionCoordinator{Device=session,Compact=true};
            var state=coordinator.Snapshot=await coordinator.Refresh(api,id);
            var nextState=await coordinator.Refresh(api,id);
            if(!CompactProjection.Yes(nextState,"same") || !nextState.ContainsKey("capabilities") ||
               nextState.ContainsKey("targets"))throw new Exception("Compact run");
            var room=new LanRoom(api,session,id,"计算机网络 · 学生端",nextState){Owner=view};
            room.Show();
            try {
                var nic=Field<ComboBox>(room,"adapter");
                nic.ItemsSource=new[]{Lab()};nic.SelectedIndex=0;
                await CallRoom(room,"Connect");
                for(int i=0;i<80 && (Field<LanHints>(room,"hints")==null || !Field<LanHints>(room,"hints").Live);i++)await Task.Delay(40);
                if(Field<LanHints>(room,"hints")==null || !Field<LanHints>(room,"hints").Live)throw new Exception("Hint handshake");
                File.AppendAllText("capacity.txt","Compact run, mixed clients, WS proof OK\n");
                var inbound=new Json{{"resource",new Json{{"offer",Id()},{"filename","Test-class-tool-2026-x64.zip"},
                    {"name","课堂辅助工具 · 合成测试"},{"size",58521027}}}};
                var paint=typeof(LanRoom).GetMethod("ResourceUpdate",BindingFlags.Instance|BindingFlags.NonPublic);
                paint.Invoke(room,new object[]{inbound});
                var invite=Field<StackPanel>(room,"invitation");
                room.UpdateLayout();
                Render(room,"resource-invite");
                var decline=(Button)((WrapPanel)invite.Children[1]).Children[1];
                decline.RaiseEvent(new System.Windows.RoutedEventArgs(Button.ClickEvent));
                paint.Invoke(room,new object[]{inbound});
                if(invite.Children.Count!=0)throw new Exception("Declined offer repeated");
                var time=Stopwatch.StartNew();
                var job=(string)(await a.Do("present"))["job"];
                await a.Pulse();
                var screen=Field<Image>(room,"picture");
                while(screen.Source==null && time.ElapsedMilliseconds<6000){a.c.Publish(job,frame);await Task.Delay(85);}
                long first=time.ElapsedMilliseconds;
                if(screen.Source==null || Field<StackPanel>(room,"actions").Children.Count!=0)throw new Exception("Student role or timing");
                Render(room,"student");
                if(Field<System.Windows.FrameworkElement>(room,"rail").IsVisible)
                    throw new Exception("Empty student panel during presentation");
                time.Restart();a.c.Stop(job);
                while(screen.Source!=null && time.ElapsedMilliseconds<1500)await Task.Delay(20);
                if(screen.Source!=null || time.ElapsedMilliseconds>=1000)throw new Exception("Slow stop");
                File.AppendAllText("capacity.txt","Host command through polling to WPF "+first+"ms; stop to clear "+time.ElapsedMilliseconds+"ms\n");
                await a.Do("stop",job);
                // A dead private socket must immediately restore the legacy period,
                // without stopping a still-authorized channel or silently renewing it.
                var subscription=Field<LanHints>(room,"hints");
                if(subscription==null)throw new Exception("Hint stopped early");
                subscription.Dispose();
                var fallback=Stopwatch.StartNew();
                while(Field<LanHints>(room,"hints")!=null || Field<bool>(room,"polling") ||
                      Field<long>(room,"nextPulse")<=LanChannel.Clock) {
                    if(fallback.ElapsedMilliseconds>2500)throw new Exception("No fallback");
                    await Task.Delay(35);
                }
                if(Field<long>(room,"nextPulse")-LanChannel.Clock>2*Stopwatch.Frequency)
                    throw new Exception("Slow interval without hints");
                File.AppendAllText("capacity.txt","Disconnected private WS; HTTPS fallback in "+fallback.ElapsedMilliseconds+"ms\n");
                string invited=Field<string>(room,"node");
                string next=(string)(await a.Do("present",null,null,invited))["job"];
                // A refresh from clearing the previous screen may already be in flight.
                // Wait for the real timer; no frame credential is allowed even transiently.
                var deadline=Stopwatch.StartNew();
                for(;;) {
                    if(Field<LanChannel>(room,"channel").Live(next))throw new Exception("Pre-consent credential");
                    if(Field<StackPanel>(room,"prompt").Children.Count==1)break;
                    if(deadline.ElapsedMilliseconds>3600)throw new Exception("Invitation failed to render");
                    await Task.Delay(35);
                }
                Render(room,"student-invite");
                if(!Field<System.Windows.FrameworkElement>(room,"rail").IsVisible)
                    throw new Exception("Hidden consent prompt");
                typeof(LanRoom).GetMethod("StopScreen",BindingFlags.Instance|BindingFlags.NonPublic).Invoke(room,null);
                for(int i=0;i<8 && Items(await a.Pulse()).Length!=0;i++)await Task.Delay(50);
                if(Items(await a.Pulse()).Length!=0)throw new Exception("Decline failed");
            } finally {room.Close();}
        }
    }
    static async Task Panels(ClassroomApi api,string path,string student,byte[] frame){
        await Invoke("RefreshRun");
        Read<Json>("session")["learning"]=true;
        var room=new LanRoom(api,Read<Json>("session"),path.Substring(5),"计算机网络 · 测试班 · 第 1 次",Read<Json>("snapshot"));
        room.Show();
        try{
            var nic=Field<ComboBox>(room,"adapter");
            nic.ItemsSource=new[]{Lab()};nic.SelectedIndex=0;
            await CallRoom(room,"Connect");
            using(var b=new Endpoint{token=student,path=path,api=api}) {
                await b.Pulse();await CallRoom(room,"Poll");
                var sender=Field<ComboBox>(room,"source");
                sender.SelectedItem=sender.Items.Cast<object>().Single(x=>(string)x.GetType()
                    .GetField("Id",BindingFlags.NonPublic|BindingFlags.Instance).GetValue(x)==b.node);
                var method=typeof(LanRoom).GetMethod("Remind",BindingFlags.NonPublic|BindingFlags.Instance);
                var state=new ClassroomSessionCoordinator{Device=new Json{{"token",student},{"role","student"}},Compact=true,Learning=true};
                foreach(var kind in new[]{"remind","discussion","stop","stop"}){
                    await (Task)method.Invoke(room,new object[]{kind});
                    var reply=state.Snapshot=await state.Refresh(api,path.Substring(5));
                    var cards=((System.Collections.IEnumerable)reply["invitations"]).Cast<Json>().Select(x=>(string)x["kind"]).ToArray();
                    int current=Field<Stack<string>>(room,"reminders").Count;
                    if(cards.Length!=current+2 || cards.Contains("remind")!=(current>0) || cards.Contains("discussion")!=(current>1) ||
                        !cards.Contains("poll") || !cards.Contains("quiz"))throw new Exception("Wrong reminder");
                    if(Items(await b.Pulse()).Length!=0)throw new Exception("Unexpected screen task");
                    if(current==2)Render(room,"reminders");
                }
                var c=Field<LanChannel>(room,"channel");
                var cmd=new {command_id=Id(),deadline=Due(),epoch=1,version=2,node=Field<string>(room,"node"),action="present",source=b.node};
                string job=(string)(await api.Call(path+"/lan/command",cmd,Read<Json>("session")["token"].ToString()))["job"];
                await b.Do("ready",job);
                await CallRoom(room,"Poll");
                Render(room,"invite");
                await api.Call(path+"/lan/command",new {command_id=Id(),deadline=Due(),epoch=1,version=2,node=cmd.node,
                    action="show",job=job},Read<Json>("session")["token"].ToString());
                await b.Pulse();b.c.Publish(job,frame);
                await CallRoom(room,"Poll");
                var image=Field<Image>(room,"picture");
                for(int i=0;i<40 && image.Source==null;i++)await Task.Delay(40);
                if(image.Source==null)throw new Exception("No picture in room");
                Render(room,"lan");
                var toggle=typeof(LanRoom).GetMethod("ToggleFocus",BindingFlags.NonPublic|BindingFlags.Instance);
                toggle.Invoke(room,null);
                if(Field<System.Windows.FrameworkElement>(room,"rail").Visibility!=System.Windows.Visibility.Collapsed ||
                   Field<Button>(room,"cancel").Visibility!=System.Windows.Visibility.Visible)throw new Exception("Focus mode");
                toggle.Invoke(room,null);
                room.Width=530;room.Height=600;await Task.Delay(90);Render(room,"narrow");
                b.c.Stop(job);
                for(int i=0;i<25 && image.Source!=null;i++)await Task.Delay(50);
                if(image.Source!=null)throw new Exception("Stale picture");
            }
        } finally {room.Close();}
    }
#if SOAK
    internal static void Soak(int n,int seconds) {
        var bytes=new byte[2432354];new Random(382).NextBytes(bytes);
        File.WriteAllBytes("课程.zip",bytes);
        using(var bmp=new Drawing.Bitmap(1280,720))
        using(var output=new MemoryStream()){
            using(var g=Drawing.Graphics.FromImage(bmp)){
                g.Clear(Drawing.Color.White);
                for(int i=0;i<20;i++)g.DrawString("ClassEcho · synthetic classroom 123456",Drawing.SystemFonts.CaptionFont,Drawing.Brushes.DarkGreen,100,30*i);
            }
            bmp.Save(output,Drawing.Imaging.ImageFormat.Jpeg);
            Load(n,output.ToArray(),true,seconds).GetAwaiter().GetResult();
        }
    }
#endif
    static async Task Load(int n,byte[] frame,bool mixed=false,int seconds=0) {
        using(var a=new LanChannel(Lab()))
        using(var b=new LanChannel(Lab())){
            var job=Id();
            var fileJob=Id();
            var offer=Id();
            int sendCount=mixed?12:0;
            var ids=Enumerable.Range(0,n+sendCount).Select(i=>Id()).ToArray();
            var secrets=ids.Select(x=>Id()+Id()).ToArray();
            Func<bool,Json> pulse=send=>new Json {
                {"server_time",0},{"expires",18},{"items",ids.Select((id,i)=>new Json{
                    {"edge",id},{"job",i<n?job:i==n?offer:fileJob},{"secret",secrets[i]},{"expires",18},{"kind",i<n?"present":i==n?"resource":"distribute"},
                    {"side",send?"send":"receive"},{"address",a.Address},{"port",send?b.Port:a.Port}
                }).ToArray()}};
            a.Apply(pulse(true),LanChannel.Clock);
            string actual=secrets[0];secrets[0]=Id()+Id();
            b.Apply(pulse(false),LanChannel.Clock);secrets[0]=actual;
            a.Publish(job,frame);
            int wrong=0;
            await Task.Run(()=>{try{b.Receive(ids[0],null,f=>Interlocked.Increment(ref wrong));}catch(IOException){}});
            if(wrong!=0)throw new Exception("Bad key accepted");
            b.Apply(pulse(false),LanChannel.Clock);
            var last=new long[n];var gaps=new long[n];
            var first=new long[n];var counts=new int[n];var clock=Stopwatch.StartNew();
            byte[] next;
            using(var bmp=new Drawing.Bitmap(new MemoryStream(frame)))
            using(var output=new MemoryStream()) {
                using(var g=Drawing.Graphics.FromImage(bmp))g.FillRectangle(Drawing.Brushes.Gold,48,70,16,320);
                bmp.Save(output,Drawing.Imaging.ImageFormat.Jpeg);next=output.ToArray();
            }
            var tasks=Enumerable.Range(0,n).Select(i=>RunLong(()=>{
                try{
                    b.Receive(ids[i],null,f=>{
                        if(!f.SequenceEqual(frame) && !f.SequenceEqual(next))throw new Exception("Changed frame");
                        if(Interlocked.Increment(ref counts[i])==1)Interlocked.Exchange(ref first[i],clock.ElapsedMilliseconds);
                        long stamp=clock.ElapsedMilliseconds;
                        gaps[i]=Math.Max(gaps[i],stamp-last[i]);last[i]=stamp;
                        if(i==0)Thread.Sleep(450);
                    });
                }catch(IOException){}catch(ObjectDisposedException){}
            })).ToArray();
            await Task.Delay(180);
            var content=File.ReadAllBytes("课程.zip");
            a.Files[fileJob]=new LanPackage("课程.zip");
            Json tool=null;
            if(mixed) {
                using(var sha=System.Security.Cryptography.SHA256.Create())
                    tool=new Json{{"revision",1},{"resource_id",Id()},{"size",content.Length},{"digest",LanChannel.Hex(sha.ComputeHash(content))}};
                a.Resource=new ResourceCache(tool);
                for(int i=0;i<content.Length;i+=ResourceCache.Block)
                    a.Resource.Append(content.Skip(i).Take(ResourceCache.Block).ToArray());
                a.Resource.Verify(CancellationToken.None);
                a.Offer=offer;
            }
            var files=ids.Skip(n).Select(id=>RunLong(()=>{
                if(id==ids[n]){
                    using(var bad=new LanSink(Environment.CurrentDirectory,id,false)){
                        bool blocked=false;
                        try{b.Receive(id,bad,null);}catch(IOException){blocked=true;}
                        if(!blocked)throw new Exception("Mixed protocol accepted");
                    }
                    using(var blob=new ResourceCache(tool)){
                        for(int pass=0;pass<24 && blob.Offset<blob.Size;pass++){
                            try{b.Receive(id,null,null,blob);}catch(IOException){Thread.Sleep(120);}
                        }
                        blob.Verify(CancellationToken.None);
                    }
                    return;
                }
                using(var sink=new LanSink(Environment.CurrentDirectory,id,false)){
                    for(int pass=0;pass<15 && sink.Saved==null;pass++) {
                        try {b.Receive(id,sink,null);}catch(IOException){Thread.Sleep(150);}
                    }
                    if(sink.Saved==null || !File.ReadAllBytes(sink.Saved).SequenceEqual(content))
                        throw new Exception("Mixed load failed to deliver");
                }
            })).ToArray();
            long refresh=5500;
            for(int t=0;t<17 || clock.ElapsedMilliseconds<seconds*1000L;t++){
                if(clock.ElapsedMilliseconds>=refresh){
                    a.Apply(pulse(true),LanChannel.Clock);
                    b.Apply(pulse(false),LanChannel.Clock);
                    refresh=clock.ElapsedMilliseconds+5500;
                }
                a.Publish(job,mixed && t%2==0?next:frame);await Task.Delay(240);
            }
            if(seconds>0){
                File.AppendAllText("capacity.txt",String.Format("seconds={0} first_ms={1} max_gap_ms={2} counts={3} last_ms={4}\n",
                    clock.ElapsedMilliseconds/1000,String.Join(",",first),String.Join(",",gaps),String.Join(",",counts),String.Join(",",last)));
                if(last.Min()<clock.ElapsedMilliseconds-2000)throw new Exception("Stream interrupted");
            }
            long max=first.Max(),beg=clock.ElapsedMilliseconds;
            a.Stop(job);
            await Task.WhenAny(Task.WhenAll(tasks),Task.Delay(2900));
            long end=clock.ElapsedMilliseconds-beg;
            if(counts.Min()<3 || counts.Skip(1).Min()<9 || tasks.Any(t=>!t.IsCompleted || t.IsFaulted) || end>=2900 || a.Latest(job)!=null)
                throw new Exception("Capacity "+n+" stop "+end+" counts "+String.Join(",",counts)+" "+String.Join(",",tasks.Select(t=>t.Status)));
            try {await Task.WhenAll(files);}
            finally{if(a.Resource!=null)a.Resource.Dispose();}
            if(mixed)File.AppendAllText("capacity.txt","1 managed tool + 11 temporary transfers; protocol separation OK\n");
            if(!mixed && a.Payload!=frame.Length*n)throw new Exception("Unchanged slides resent "+a.Payload);
            File.AppendAllText("capacity.txt","Mode "+(mixed?"changing":"static")+"; verified transfers = "+sendCount+"; JPEG payload bytes = "+a.Payload+"\n");
            File.AppendAllText("capacity.txt",String.Format("{0} viewers, 1 slow: last first frame {1}ms, fast min {2} frames, slow {3}, drained {4}ms\n",n,max,counts.Skip(1).Min(),counts[0],end));
        }
    }
}
#if SOAK
internal static class SoakProbe {
    static int Main(string[] args) {
        try {ClassroomProbe.Soak(int.Parse(args[0]),int.Parse(args[1]));return 0;}
        catch(Exception e){Console.Error.WriteLine(e);return 1;}
    }
}
#endif
}
