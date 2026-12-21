// Compile the controller only. ClassEcho UI, API, vault, ASR and synchronisation all run from the pinned teacher ZIP.
using System;
using System.Collections;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using Json=System.Collections.Generic.Dictionary<string,object>;

internal static class ReleaseInstant
{
    const BindingFlags Any=BindingFlags.Public|BindingFlags.NonPublic|BindingFlags.Instance|BindingFlags.Static;
    static readonly JavaScriptSerializer Codec=new JavaScriptSerializer {MaxJsonLength=32768};
    static Assembly client;
    static object api;
    static Json session;
    static string phase="desktop", title, rid, recording;
    static int segments;
    static bool attempted;

    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    static extern IntPtr CreateDesktop(string name,IntPtr device,IntPtr mode,uint flags,uint access,IntPtr security);
    [DllImport("user32.dll")]
    static extern bool CloseDesktop(IntPtr desktop);
    [StructLayout(LayoutKind.Sequential, CharSet=CharSet.Unicode)]
    struct Startup {
        public int cb;
        public string reserved,desktop,title;
        public int x,y,xs,ys,xc,yc,attr,flags;
        public short show,cb2;
        public IntPtr res,input,output,error;
    }
    [StructLayout(LayoutKind.Sequential)]
    struct Proc {
        public IntPtr process,thread;
        public int pid,tid;
    }
    [DllImport("kernel32.dll",CharSet=CharSet.Unicode)]
    static extern bool CreateProcess(string app,string cmd,IntPtr ps,IntPtr ts,bool inherit,int flags,
        IntPtr env,string dir,ref Startup s,out Proc p);
    [DllImport("kernel32.dll")] static extern IntPtr GetStdHandle(int number);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr h);
    [DllImport("kernel32.dll")] static extern uint WaitForSingleObject(IntPtr h,uint timeout);
    [DllImport("kernel32.dll")] static extern bool GetExitCodeProcess(IntPtr h,out int code);
    [DllImport("kernel32.dll")] static extern bool TerminateProcess(IntPtr h,uint code);

    // A WPF STA can already own hidden windows by the time Main executes.
    // Attach the test child to a new non-input desktop before .NET starts.
    static int Launch(string origin){
        Require(System.Text.RegularExpressions.Regex.IsMatch(origin,@"\Ahttp://127\.0\.0\.1:[1-9][0-9]{0,4}\z"));
        string name="CE"+Id(), exe=Assembly.GetExecutingAssembly().Location;
        IntPtr desktop=CreateDesktop(name,IntPtr.Zero,IntPtr.Zero,0,0x1ff,IntPtr.Zero);
        Require(desktop!=IntPtr.Zero);
        try{
            var start=new Startup{desktop=@"WinSta0\"+name,flags=0x100,
                input=GetStdHandle(-10),output=GetStdHandle(-11),error=GetStdHandle(-12)};
            start.cb=Marshal.SizeOf(start);
            Proc child;
            Require(CreateProcess(exe,"\""+exe+"\" "+origin+" "+name,IntPtr.Zero,IntPtr.Zero,true,
                0x08000000,IntPtr.Zero,Directory.GetCurrentDirectory(),ref start,out child));
            CloseHandle(child.thread);
            try{
                if(WaitForSingleObject(child.process,650000)!=0){
                    TerminateProcess(child.process,4);
                    WaitForSingleObject(child.process,5000);
                    throw new TimeoutException();
                }
                int code;
                Require(GetExitCodeProcess(child.process,out code));
                return code;
            }finally{CloseHandle(child.process);}
        }finally{CloseDesktop(desktop);}
    }

    static Type Class(string name){return client.GetType("ClassEcho."+name,true);}
    static object New(string name,params object[] args){
        return Activator.CreateInstance(Class(name),Any,null,args,null);
    }
    static object Call(object o,string method,params object[] args){
        Type type=o is string?Class((string)o):o.GetType();
        var m=type.GetMethods(Any).Single(x=>x.Name==method && x.GetParameters().Length==args.Length);
        return m.Invoke(o is string?null:o,args);
    }
    static object Get(object o,string name){
        var field=o.GetType().GetField(name,Any);
        if(field!=null)return field.GetValue(o);
        return o.GetType().GetProperty(name,Any).GetValue(o,null);
    }
    static void Put(object o,string name,object value){
        var field=o.GetType().GetField(name,Any);
        if(field!=null)field.SetValue(o,value);
        else o.GetType().GetProperty(name,Any).SetValue(o,value,null);
    }
    static void Require(bool ok){if(!ok)throw new InvalidDataException();}
    static string Id(){return Guid.NewGuid().ToString("N");}
    static void Report(object data){
        string line=Codec.Serialize(data);
        File.AppendAllText("probe.jsonl",line+"\n",new UTF8Encoding(false));
        try{Console.WriteLine(line);}catch(IOException){}  // A lost pipe still needs cleanup.
    }
    static void Error(Exception e){
        e=e.GetBaseException();
        var status=e.GetType().GetField("Status",Any);
        Report(new {stage="error",phase,kind=e.GetType().Name,status=status==null?0:Convert.ToInt32(status.GetValue(e))});
    }
    static async Task<string> Read(int seconds){
        var task=Task.Run(()=>Console.ReadLine());
        if(await Task.WhenAny(task,Task.Delay(seconds*1000))!=task)throw new TimeoutException();
        return await task;
    }
    static Task<Json> Api(string route,object body){
        return (Task<Json>)Call(api,"Call",route,body,session["token"],null);
    }
    static long Deadline(Json value){return Convert.ToInt64(value["server_time"])+90;}
    static Json Command(Json row){
        return new Json{{"command_id",Id()},{"deadline",Deadline(row)},{"epoch",row["epoch"]},{"version",row["version"]}};
    }
    static async Task<Json> OwnHistory(){
        Json history=await Api("instant?page=0",null);
        return ((IEnumerable)history["items"]).Cast<Json>().SingleOrDefault(
            x=>Equals(x["title"],title) && (rid==null || Equals(x["run_id"],rid)));
    }
    static void Render(Window window,string name){
        window.UpdateLayout();
        var image=new RenderTargetBitmap((int)Math.Ceiling(window.ActualWidth),
            (int)Math.Ceiling(window.ActualHeight),96,96,PixelFormats.Pbgra32);
        image.Render(window);
        var encoder=new PngBitmapEncoder();
        encoder.Frames.Add(BitmapFrame.Create(image));
        using(var stream=File.Create(name+".png"))encoder.Save(stream);
    }
    static Button FindButton(DependencyObject root,string tip){
        Button button=root as Button;
        if(button!=null && Equals(button.ToolTip,tip))return button;
        for(int i=0;i<VisualTreeHelper.GetChildrenCount(root);i++){
            var result=FindButton(VisualTreeHelper.GetChild(root,i),tip);
            if(result!=null)return result;
        }
        return null;
    }
    static async Task Assistant(Json snapshot){
        phase="assistant";
        using(var shelf=(IDisposable)New("ClassroomMaterials")){
        var desk=(Window)New("AssistantDesk",title,snapshot,(Func<bool>)(()=>true),(Func<bool>)(()=>false),null);
        try{
            Call(desk,"SourceChanged",New("AssistantAudioTap",0,"合成音频",false,true));
            Call(desk,"EnableLocalMaterials");
            Put(shelf,"Allowed",(Func<bool>)(()=>true));
            Put(shelf,"Private",true);
            Call(desk,"BindMaterials",shelf);
            desk.Show();
            await Task.Delay(100);
            var permit=(CheckBox)Get(desk,"permit");
            permit.IsChecked=true;
            permit.RaiseEvent(new RoutedEventArgs(CheckBox.ClickEvent));
            phase="folder-permission";
            Require((bool)Call(desk,"FolderAllowed"));
            phase="folder";
            Call(shelf,"Add",new[]{Path.GetFullPath("docs")},null);
            for(int i=0;i<320 && (bool)Get(shelf,"Busy");i++)await Task.Delay(100);
            Require(!(bool)Get(shelf,"Busy") && Get(desk,"folderIndex")!=null);
            phase="answer";
            const string question="会议地点在哪里？";
            ((TextBox)Get(desk,"text")).Text=question;
            Call(desk,"SubmitText");
            await Task.Delay(120);
            Render(desk,"assistant");
            var answer=((TextBlock)Get(desk,"answer")).Text;
            var source=((TextBlock)Get(desk,"detail")).Text;
            Require(answer.Contains("明德楼") && source.Contains("meeting.md"));
            Report(new {stage="assistant",question,answer,source});
        }finally{desk.Close();}
        }
    }
    static async Task Record(){
        phase="vault";
        string folder;
        string pass=Id();
        string parent=Directory.CreateDirectory("records").FullName;
        // Feed a known, bounded speech signal instead of activating a physical microphone.
        // Trim only trailing digital silence so the fixture stays in one reviewable segment.
        byte[] audio=File.ReadAllBytes("fixture.pcm").Take(6500*32).ToArray();
        using(var vault=(IDisposable)NewVault(parent,pass)){
            folder=(string)Get(vault,"Folder");
            var draft=Get(vault,"Data");
            recording=(string)Get(draft,"Recording");
            phase="audio";
            Put(draft,"Running",true);
            Call(vault,"Save");
            using(var source=new MemoryStream(audio))
                await (Task)Call("ClassroomAudio","Pump",vault,source,0,(Action<int,int>)((i,j)=>{}),null,null);
            Put(draft,"Running",false);
            Put(draft,"Finished",true);
            Call(vault,"Save");
            Call(vault,"Verify");
        }
        phase="reopen";
        using(var vault=(IDisposable)Call("ClassroomVault","OpenInstant",folder,pass,session["owner_key"],rid)){
            var draft=Get(vault,"Data");
            var parts=(IList)Get(draft,"Parts");
            segments=parts.Count;
            Require(segments==1 && (bool)Get(draft,"Instant") && ((byte[])Call(vault,"Audio",0)).SequenceEqual(audio));
            phase="recognition";
            var info=Call("ClassroomAudio","Worker",Path.GetFullPath("engine/worker.exe"),Path.GetFullPath("models"));
            await (Task)Call("ClassroomAudio","Decode",vault,info,(Action<int>)(i=>{}),CancellationToken.None);
            var transcript=(string)Get(parts[0],"Text");
            Require(transcript!=null && transcript.Contains("计算机网络"));
            Report(new {stage="transcribed",segments,transcript,duration_ms=Get(draft,"LastMs"),reopened=true});
            phase="review";
            var studio=(Window)New("ClassroomStudio",api,session,rid,title,rid);
            studio.Show();
            try{
                Put(studio,"vault",vault);
                Call(studio,"Review",0);
                await Task.Delay(120);
                Render(studio,"review");
                var review=FindButton(studio,"保存复核结果并跳到下一处待核对片段");
                Require(review!=null && review.IsEnabled);
                review.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                studio.UpdateLayout();
                Require((bool)Get(parts[0],"Reviewed"));
                var upload=FindButton(studio,"仅同步已复核的文字、来源和时间标记");
                Require(upload!=null && upload.IsEnabled);
                phase="queue";
                Call(vault,"Verify");
                Call("ClassroomSync","Queue",vault);
                phase="upload";
                await (Task)Call("ClassroomSync","Send",vault,(Func<string,object,Task<Json>>)Api,CancellationToken.None);
                Require((bool)Get(draft,"Archived") && (int)Get(draft,"Watermark")==segments &&
                        (int)Get(draft,"Revision")==1 && Get(draft,"Pending")==null);
                Report(new {stage="sealed",segments,recording_id=recording,rev=1,digest=Get(draft,"SealDigest"),reviewed=true});
            }finally{
                Put(studio,"vault",null);
                studio.Close();
            }
        }
    }
    static object NewVault(string parent,string pass){
        return Call("ClassroomVault","Create",parent,pass,session["owner_key"],rid,title,false,true);
    }
    static async Task Exercise(string origin){
        phase="origin";
        Uri uri=new Uri(origin);
        Require(uri.Scheme=="http" && uri.Host=="127.0.0.1" && uri.AbsolutePath=="/");
        api=New("ClassroomApi",origin);
        Report(new {stage="ready",version=client.GetName().Version.ToString()});
        phase="session";
        session=Codec.Deserialize<Json>(await Read(120));
        Require(Equals(session["role"],"teacher") && Equals(session["public_device"],false) &&
                !String.IsNullOrWhiteSpace((string)session["owner_key"]) && !String.IsNullOrWhiteSpace((string)session["token"]));
        phase="capabilities";
        var caps=await Api("capabilities",null);
        Require(Equals(caps["instant"],1) && Equals(caps["assistant"],1) && Equals(caps["evidence"],true));
        session["instant"]=true;
        session["evidence"]=true;
        session["name"]="合成教师";
        phase="empty-history";
        var before=await Api("instant?page=0",null);
        Require(!((IEnumerable)before["items"]).Cast<Json>().Any() && Equals(before["has_more"],false));
        title="课声 "+client.GetName().Version.ToString(3)+" 合成验收 · "+Id();
        phase="create";
        attempted=true;
        var created=await Api("instant/create",new {command_id=Id(),deadline=Deadline(before),title});
        Require(Equals(created["title"],title) && Equals(created["instant"],true) && Equals(created["is_host"],true));
        rid=(string)created["run_id"];
        Report(new {stage="created",run_id=rid,title,offering=created["offering"],lesson=created["lesson"],course_id=created["course_id"]});
        phase="snapshot";
        var state=await Api("runs/"+rid+"?after=0",null);
        Require(Equals(state["instant"],true) && Equals(state["is_host"],true) && Equals(state["host_valid"],true)
                && Equals(state["status"],"live") && Equals(state["assistant_allowed"],true));
        await Assistant(state);
        await Record();
        phase="end";
        var row=await OwnHistory();
        Require(row!=null && Equals(row["is_host"],true));
        await Api("runs/"+rid+"/end",Command(row));
        row=await OwnHistory();
        Require(row!=null && Equals(row["status"],"ended") && Equals(row["recordings"],1) && Equals(row["drafts"],0));
        Report(new {stage="archived",run_id=rid,title,offering=row["offering"],lesson=row["lesson"],course_id=row["course_id"],
            recording_id=recording,rev=1,segments,status=row["status"]});
        phase="web-ack";
        Require(await Read(300)=="delete");
    }
    static async Task<bool> Cleanup(){
        phase="delete";
        for(int i=0;i<3;i++){
            try{
                var row=await OwnHistory();
                if(row!=null){
                    rid=(string)row["run_id"];
                    var command=Command(row);
                    command["confirmed"]=true;
                    var receipt=await Api("instant/"+rid+"/delete",command);
                    Require(Equals(receipt["deleted"],true) && Equals(receipt["run_id"],rid));
                }
                Require(await OwnHistory()==null);
                if(rid!=null)Report(new {stage="deleted",run_id=rid,segments});
                return true;
            }catch(Exception e){Error(e);}
            await Task.Delay(500);
        }
        return false;
    }
    [STAThread]
    static int Main(string[] args){
        Console.SetIn(new StreamReader(Console.OpenStandardInput(),new UTF8Encoding(false)));
        Console.SetOut(new StreamWriter(Console.OpenStandardOutput(),new UTF8Encoding(false)){AutoFlush=true});
        try{
            if(args.Length==1)return Launch(args[0]);
            phase="assembly";
            client=Assembly.LoadFrom(Path.GetFullPath("ClassEcho.exe"));
            Require(client.GetName().Version.ToString()==Environment.GetEnvironmentVariable("CE_PROBE_VERSION")+".0" && client.EntryPoint.DeclaringType.Name=="EchoApp");
            var app=new Application{ShutdownMode=ShutdownMode.OnExplicitShutdown};
            using(var stream=client.GetManifestResourceStream("Theme.xaml"))
                app.Resources.MergedDictionaries.Add((ResourceDictionary)XamlReader.Load(stream));
            app.Dispatcher.BeginInvoke(new Action(async ()=>{
                bool ok=false;
                try{await Exercise(args[0]);ok=true;}
                catch(Exception e){Error(e);}
                bool cleaned=!attempted || await Cleanup();
                ok=ok && cleaned;
                Report(new {stage="done",ok,segments,cleaned});
                app.Shutdown(ok?0:1);
            }));
            return app.Run();
        }catch(Exception e){
            Error(e);
            Report(new {stage="done",ok=false,segments,cleaned=!attempted});
            return 1;
        }
    }
}
