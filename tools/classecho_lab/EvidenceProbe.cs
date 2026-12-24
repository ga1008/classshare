using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Security.Cryptography;
using System.Threading;
using System.Threading.Tasks;
using Json=System.Collections.Generic.Dictionary<string,object>;

namespace ClassEcho {
internal partial class ClassroomProbe {
    const string Pass="isolated only --- 300";
    static readonly BindingFlags Flags=BindingFlags.NonPublic|BindingFlags.Instance|BindingFlags.DeclaredOnly;
    static object CallStudio(ClassroomStudio studio,string name, params object[] args) {
        return typeof(ClassroomStudio).GetMethod(name,Flags).Invoke(studio,args);
    }
    static void Check(bool test,string reason) {if(!test)throw new Exception(reason);}
    static T Control<T>(System.Windows.DependencyObject root,string name) where T:System.Windows.FrameworkElement {
        if(root is T && (name==null || System.Windows.Automation.AutomationProperties.GetName(root)==name))return (T)root;
        for(int i=0;i<System.Windows.Media.VisualTreeHelper.GetChildrenCount(root);i++){
            var result=Control<T>(System.Windows.Media.VisualTreeHelper.GetChild(root,i),name);
            if(result!=null)return result;
        }
        return null;
    }
    static void ActivateButton(ClassroomStudio ui,string tip){
        ui.UpdateLayout();
        var b=FindButton(ui,tip);
        Check(b!=null && b.IsEnabled,tip);
        b.RaiseEvent(new System.Windows.RoutedEventArgs(System.Windows.Controls.Button.ClickEvent));
    }
    static async Task LiveWindow(ClassroomApi api,Json session,string run,string lesson) {
        var ui=new ClassroomStudio(api,session,run,lesson);ui.Show();
        var v=ClassroomVault.Create(Environment.CurrentDirectory,Pass,(string)session["owner_key"],run,lesson,false);
        typeof(ClassroomStudio).GetField("vault",Flags).SetValue(ui,v);
        CallStudio(ui,"Work",new Func<Task>(()=>(Task)CallStudio(ui,"Prepare")));
        for(int i=0;i<150 && (bool)typeof(ClassroomStudio).GetField("busy",Flags).GetValue(ui);i++)await Task.Delay(100);
        ui.UpdateLayout();
        var mode=Control<System.Windows.Controls.ComboBox>(ui,"转录方式");
        Check(mode!=null,"ASR modes");
        mode.SelectedIndex=1;ui.UpdateLayout();
        Render(ui,"live-cloud");
        Check(Control<System.Windows.Controls.PasswordBox>(ui,"百炼 API Key")!=null,"ephemeral key field");
        mode.SelectedIndex=0;ui.UpdateLayout();
        // Skip the collapsed provider controls, choose only the recording consent.
        const string begin="按所选项目开始课堂实录";
        Action consent=()=>{
            var input=Control<System.Windows.Controls.ComboBox>(ui,"输入设备");
            Check(input!=null && input.Items.Count==1 && input.Items[0].ToString()=="合成输入","synthetic mic only");
            input.SelectedIndex=0;
            Check(FindButton(ui,begin).IsEnabled,"one-click start enabled");
        };
        consent();
        ActivateButton(ui,begin);
        bool transcript=false;
        for(int i=0;i<240;i++){
            await Task.Delay(100);
            var live=(ClassroomLive)typeof(ClassroomStudio).GetField("captions",Flags).GetValue(ui);
            if(live!=null && !String.IsNullOrWhiteSpace(live.Snapshot().Lines)){transcript=true;break;}
        }
        Check(transcript,"no live transcript");
        await Task.Delay(220);Render(ui,"live");
        ui.Width=650;ui.Height=485;await Task.Delay(100);Render(ui,"live-small");
        ActivateButton(ui,"在时间轴标记这个位置");
        ActivateButton(ui,"停止采集并保存余段");
        for(int i=0;i<180;i++){
            await Task.Delay(100);
            if(FindButton(ui,begin)!=null && !(bool)typeof(ClassroomStudio).GetField("busy",Flags).GetValue(ui))break;
        }
        Check(v.Data.LastMs>0 && !v.Data.Running && v.Data.Notes.Any(n=>n.kind=="mark"),"pause/mark");
        var previous=v.Data.LastMs;
        Control<System.Windows.Controls.ComboBox>(ui,"转录方式").SelectedIndex=2;
        consent();
        ActivateButton(ui,begin);
        await Task.Delay(1500);
        ActivateButton(ui,"保存后进入复核");
        for(int i=0;i<160 && !v.Data.Finished;i++)await Task.Delay(100);
        Check(v.Data.LastMs>previous && v.Data.Notes.Any(n=>n.kind=="pause"),"resume/finish");
        ActivateButton(ui,"仅处理空白、未排除且未核对的片段");
        Render(ui,"live-repair");
        ActivateButton(ui,"仅处理缺失的片段");
        for(int i=0;i<300 && (bool)typeof(ClassroomStudio).GetField("busy",Flags).GetValue(ui);i++)await Task.Delay(100);
        Check(v.Data.Parts.All(p=>p.Text!=null && !p.Reviewed),"repair gaps");
        ui.Close();
    }
    static int CrashFixture() {
        var v=ClassroomVault.Create(Directory.GetCurrentDirectory(),Pass,"sandbox",Id(),"fixture",false);
        v.Data.Running=true;v.Save();
        v.Append(new byte[32000],32000,0);
        File.WriteAllText("crash.ready",v.Folder);
        System.Threading.Thread.Sleep(20000);
        return 2;
    }
    static void CrashRecovery() {
        var info=new ProcessStartInfo(Assembly.GetExecutingAssembly().Location){UseShellExecute=false,CreateNoWindow=true};
        info.EnvironmentVariables["CE_LAB_CRASH"]="1";
        using(var process=Process.Start(info))
        using(ChildJob.Attach(process)) {
            try {
                for(int i=0;i<200 && !File.Exists("crash.ready") && !process.HasExited;i++)Thread.Sleep(100);
                Check(File.Exists("crash.ready") && !process.HasExited,"fixture startup");
            } finally {
                if(!process.HasExited)process.Kill();
                process.WaitForExit();
            }
        }
        var dir=File.ReadAllText("crash.ready");
        Check(File.Exists(Path.Combine(dir,"capture.ce")),"recovery slot");
        File.WriteAllBytes(Path.Combine(dir,"index.ce"),new byte[5]);
        using(var v=ClassroomVault.Open(dir,Pass,"sandbox",false)) {
            Check(v.Data.LastMs==1000 && v.Data.Notes.Single().kind=="interrupt","forced termination");
            v.Verify();
        }
    }
    static async Task Evidence(ClassroomApi api,string run) {
        var session=await api.Call("device-login/password",new {label="Personal",identifier="t1@example.invalid",
            password="Lab-only-credential-93",role="teacher",public_device=false});
        string owner=(string)session["owner_key"],token=(string)session["token"];
        string root=Directory.GetCurrentDirectory();
        string lesson="计算机网络   ·   教学示范班   ·   第 1 次";
        await Task.Run((Action)CrashRecovery);
        session["evidence"]=false;
        var local=new ClassroomStudio(api,session,run,lesson);
        local.Show();local.UpdateLayout();
        if(FindButton(local,"打开平台归档")!=null)throw new Exception("Feature gate ignored");
        local.Close();
        session["evidence"]=(bool)(await api.Call("capabilities"))["evidence"];
        if(File.Exists("engine/worker.exe"))await LiveWindow(api,session,run,lesson);
        var ui=new ClassroomStudio(api,session,run,lesson);
        ui.Show();
        Render(ui,"setup");
        if(FindButton(ui,"打开平台归档")==null)throw new Exception("Personal archive missing");
        using(var mic=ClassroomVault.Create(root,Pass,owner,run,lesson,false)) {
            typeof(ClassroomStudio).GetField("vault",Flags).SetValue(ui,mic);
            CallStudio(ui,"Work",new Func<Task>(()=>(Task)CallStudio(ui,"Prepare")));
            for(int spin=0;spin<200 && (bool)typeof(ClassroomStudio).GetField("busy",Flags).GetValue(ui);spin++)await Task.Delay(50);
            Render(ui,"microphone");
            Check((await Capture.Microphones()).Single()=="合成输入","input");
            Check(ClassroomAudio.TestMic("合成输入",CancellationToken.None)>450,"input level");
            mic.Data.Running=true;mic.Save();
            using(var cts=new CancellationTokenSource(10000)) {
                await ClassroomAudio.CaptureMic(mic,"合成输入",0,(duration,peak)=>{
                    if(duration>=1400)cts.Cancel();
                },cts.Token);
            }
            Check(mic.Data.LastMs>=1400 && mic.Data.Parts.Count==1,"stop flush");
            int end=mic.Data.LastMs;
            try {
                await ClassroomAudio.CaptureMic(mic,"disconnect",end,(duration,peak)=>{},CancellationToken.None);
                throw new Exception("expected disconnect");
            } catch(IOException){}
            Check(mic.Data.LastMs==end+1000,"unplug flush");
            mic.Verify();
            typeof(ClassroomStudio).GetField("vault",Flags).SetValue(ui,null);
        }
        string folder;
        string transcript="";
        byte[] audio=File.ReadAllBytes("fixture.pcm");
        Check(audio.Length>16000,"speech");
        try {ClassroomVault.CheckFolder(root,true);throw new Exception("Fixed disk on public device");}
        catch(IOException) {}
        using(var v=ClassroomVault.Create(root,Pass,owner,run,lesson,false)) {
            folder=v.Folder;
            v.Data.Running=true;v.Save();
            var before=File.ReadAllBytes(Path.Combine(folder,"index.ce"));
            using(var input=new MemoryStream(audio,0,Math.Min(191968,audio.Length)))
                await ClassroomAudio.Pump(v,input,0,(i,j)=>{});
            Check(v.Data.Parts.Count==1,"speech block count");
            // Recreate the narrow cut between write-through of the block and the index swap.
            File.WriteAllBytes(Path.Combine(folder,"index.ce"),before);
        }
        foreach(bool wrongOwner in new[]{true,false}) {
            try {using(var x=ClassroomVault.Open(folder,wrongOwner?Pass:"wrong key 200",wrongOwner?Id():owner,false))
                throw new Exception("Owner/passcode isolation");}
            catch(CryptographicException){}
        }
        using(var v=ClassroomVault.Open(folder,Pass,owner,false)) {
            var d=v.Data;
            Check(d.Parts.Count==1 && d.Notes.Single().kind=="interrupt" && !d.Running,"repair");
            v.Verify();
            try {using(var x=ClassroomVault.Open(folder,Pass,owner,false))throw new Exception("lease");}
            catch(IOException){}
            d.Finished=true;v.Save();
            string ce=Environment.GetEnvironmentVariable("CE_LAB_ROOT"),models=Environment.GetEnvironmentVariable("CE_LAB_MODELS");
            var info=ClassroomAudio.Worker(Path.Combine(root,"engine/worker.exe"),models);
            bool bundled=File.Exists(info.FileName);
            if(!bundled) {
                info.FileName=Path.Combine(ce,".venv/Scripts/python.exe");
                info.Arguments=Store.Quote(Path.Combine(ce,"engine/worker.py"))+" "+info.Arguments;
            }
            await Task.Run(()=>ClassroomAudio.Decode(v,info,i=>{},CancellationToken.None));
            transcript=d.Parts[0].Text;
            Check(!String.IsNullOrWhiteSpace(transcript) && transcript.Length>=4,"Real ASR empty");
            File.WriteAllText("evidence.txt","ASR "+(bundled?"bundle":"source")+" · "+transcript+"\n");
            d.Finished=false; d.Running=true;
            for(int i=0;i<14;i++) v.Append(audio,audio.Length/32*32,d.LastMs);
            v.Commit(audio,audio.Length/32*32,d.LastMs,true);
            d.Running=false;d.Finished=true;v.Save();
            typeof(ClassroomStudio).GetField("vault",Flags).SetValue(ui,v);
            CallStudio(ui,"Review",d.Parts.Count-1);
            ActivateButton(ui,"指令已隔离，查看下一待核对片段");
            Check(!d.Parts.Last().Reviewed && d.Parts.Last().Excluded,"command modified");
            CallStudio(ui,"Review",0);
            Render(ui,"review");
            if(FindButton(ui,"仅同步已复核的文字、来源和时间标记")!=null)throw new Exception("Early archive");
            ui.Width=650;ui.Height=485;Render(ui,"compact");
            ui.Width=930;ui.Height=660;
            CallStudio(ui,"ReadPage",0);
            Render(ui,"reader");
            foreach(var p in d.Parts.Where(x=>!x.Command)){
                p.Origin="teacher";p.Text=transcript+"  '语句' <资料> & \"示例\"\n";p.Reviewed=true;
            }
            d.Parts[1].Text="不应上传的内容";d.Parts[1].Excluded=true;
            d.Parts[2].Reviewed=false;
            try {ClassroomSync.Queue(v);throw new Exception("unconfirmed");}catch(InvalidOperationException){}
            d.Parts[2].Reviewed=true;
            ClassroomSync.Queue(v);
            try {
                await ClassroomSync.Send(v,async(path,data)=>{
                    var result=await api.Call(path,data,token);
                    if(path.EndsWith("/batches"))throw new IOException("lost ack");
                    return result;
                },CancellationToken.None);
                throw new Exception("no failure");
            } catch(IOException) {}
            Check(d.Watermark==0 && d.Pending!=null,"pending batch");
        }
        // Simulate hand-off to another root without carrying any in-memory state.
        var transferred=Path.Combine(root,"transfer",Path.GetFileName(folder));
        Directory.CreateDirectory(transferred);
        foreach(string entry in Directory.GetFiles(folder))
            File.Copy(entry,Path.Combine(transferred,Path.GetFileName(entry)));
        folder=transferred;
        using(var v=ClassroomVault.Open(folder,Pass,owner,false)) {
            try {
                await ClassroomSync.Send(v,async(path,data)=>{
                    var result=await api.Call(path,data,token);
                    if(path.EndsWith("/seal"))throw new IOException("seal receipt lost");
                    return result;
                },CancellationToken.None);
                throw new Exception("no failure");
            } catch(IOException) {}
            Check(v.Data.Watermark==14 && v.Data.Pending!=null,"seal queue");
        }
        using(var v=ClassroomVault.Open(folder,Pass,owner,false)) {
            var d=v.Data;
            await ClassroomSync.Send(v,(path,data)=>api.Call(path,data,token),CancellationToken.None);
            Check(d.Parts.Last().Command && d.Parts.Last().Text==null && !d.Parts.Last().Reviewed && d.Archived && d.Pending==null && d.Revision==1,"receipt");
            typeof(ClassroomStudio).GetField("vault",Flags).SetValue(ui,v);
            Check(!File.Exists(Path.Combine(folder,"capture.ce")),"no recovery past finalization");
            CallStudio(ui,"QueuePage");
            CallStudio(ui,"Playback",0);
            CallStudio(ui,"QueuePage");
            await (Task)CallStudio(ui,"Detail",d.Recording,1,0,0);
            Render(ui,"sealed");
            string item="recordings/"+d.Recording;
            var remote=await api.Call(item,null,token);
            Check(Convert.ToInt32(remote["total"])==14 && !(bool)remote["agent_ok"] &&
                !Store.Json.Serialize(remote).Contains("不应上传"),"scope");
            var rows=((System.Collections.IEnumerable)remote["segments"]).Cast<Json>().ToArray();
            var selected=d.Parts.Where(p=>!p.Excluded && !p.Command).ToArray();
            Check(rows.Length==selected.Length && rows.Select((r,i)=>Convert.ToInt32(r["seq"])==i+1 &&
                Convert.ToInt32(r["start_ms"])==selected[i].Start && Convert.ToInt32(r["end_ms"])==selected[i].End &&
                Equals(r["body"],selected[i].Text) && Equals(r["origin"],selected[i].Origin)).All(ok=>ok),"segment mismatch");
            await api.Call(item+"/grant-model",new {rev=1,digest=remote["digest"],grant_version=0},token);
            await api.Call(item+"/evidence/1/1",null,token);
            d.Archived=false;d.Parts[0].Text="修订示范";ClassroomSync.Queue(v);
            await ClassroomSync.Send(v,(path,data)=>api.Call(path,data,token),CancellationToken.None);
            Check(d.Revision==2 && !(bool)(await api.Call(item,null,token))["agent_ok"],"revision");
            await api.Call(item+"/withdraw",new Json(),token);
            try {await api.Call(item,null,token);throw new Exception("withdrawn record readable");}
            catch(ClassroomError err){Check(err.Status==410,"withdrawal readback");}
            try {await api.Call(item+"/evidence/1/1",null,token);throw new Exception("stale link readable");}
            catch(ClassroomError err){Check(err.Status==410 || err.Status==403 || err.Status==409 || err.Status==404,"withdrawn link");}
            var file=Path.Combine(folder,"00000.ce");
            var bytes=File.ReadAllBytes(file);
            bytes[35]^=5;File.WriteAllBytes(file,bytes);
            try {v.Audio(0);throw new Exception("tamper");}catch(CryptographicException){}
            typeof(ClassroomStudio).GetField("vault",Flags).SetValue(ui,null);
        }
        ui.Close();
        var busyView=new ClassroomStudio(api,session,run,lesson);
        busyView.Show();
        var wait=new TaskCompletionSource<bool>();
        var finished=new TaskCompletionSource<bool>();
        busyView.Closed+=(s,e)=>finished.TrySetResult(true);
        CallStudio(busyView,"Work",new Func<Task>(()=>wait.Task));
        busyView.Lock();
        wait.SetResult(true);
        Check(await Task.WhenAny(finished.Task,Task.Delay(2000))==finished.Task,"close during work");
        await api.Call("device/logout",new Json(),token);
        var timer=Stopwatch.StartNew();
        using(var v=ClassroomVault.Create(root,Pass,owner,run,lesson,false)){
            v.Data.Running=true;v.Save();
            var buf=new byte[ClassroomVault.BlockBytes];
            new Random(1).NextBytes(buf);
            await Task.Run(()=>{
                for(int i=0;i<450;i++)v.Append(buf,buf.Length,v.Data.LastMs);
                v.Verify();
            });
            Check(v.Data.LastMs==5400000,"90min");
            File.AppendAllText("evidence.txt","450 x 12 s accelerated PCM; write + verify in "+timer.ElapsedMilliseconds+" ms; bytes "+
                Directory.GetFiles(v.Folder).Sum(x=>new FileInfo(x).Length)+"; peak working set MiB "+Process.GetCurrentProcess().PeakWorkingSet64/1048576+
                "\nPASS: synthetic input list + level + stop flush + unplug flush, child process killed + truncated index recovered, orphan, interruption, owner, wrong password, unencrypted shared fixed-disk export blocked, exact approved segment readback, exclusive open, tamper, ASR, exclusion, receipt losses, transfer, revision, grant, withdraw, stale link denied\n");
        }
    }
}
}
