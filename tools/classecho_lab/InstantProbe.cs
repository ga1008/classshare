using System;
using System.Collections.Generic;
using System.IO;
using System.Reflection;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using Json=System.Collections.Generic.Dictionary<string,object>;

namespace ClassEcho {
internal partial class ClassroomProbe {
    const BindingFlags Hidden=BindingFlags.Instance|BindingFlags.NonPublic;
    static void Require(bool ok,string label){if(!ok)throw new Exception(label);}
    static async Task Tap(string tip){
        view.UpdateLayout();
        var button=FindButton(view,tip);
        Require(button!=null && button.IsEnabled,tip+" missing");
        button.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        for(int i=0;i<300 && Read<bool>("busy");i++)await Task.Delay(50);
        Require(!Read<bool>("busy"),"timed out "+tip);
    }
    static async Task Instant(ClassroomApi api){
        var session=Read<Json>("session");
        Require(session!=null && (bool)session["public_device"] && (bool)session["instant"],"instant capability or public login");
        string token=(string)session["token"], owner=(string)session["owner_key"];
        await Tap("新建或继续临时课堂");
        Save("history");
        await Tap("开始临时课堂");
        Save("host");
        string rid=Read<string>("run");
        var state=Read<Json>("snapshot");
        Require(state!=null && (bool)state["instant"] && (bool)state["is_host"],"create + compact snapshot");
        Require(FindButton(view,"为本次助教选择资料")!=null && FindButton(view,"停止入场")==null,"host scope");
        Require(CompactProjection.Tag(state)!=null,"compact mode");
        for(int i=0;i<2;++i){
            await Invoke("RefreshRun");
            var delta=Read<Json>("snapshot");
            Require(CompactProjection.Yes(delta,"same") && CompactProjection.Yes(delta,"instant") &&
                    Equals(delta["title"],state["title"]),"compact refresh retains room identity");
        }
        var frame=typeof(ClassroomWindow).GetField("lastFrame",Hidden);
        session["instant"]=false;frame.SetValue(view,null);
        await Invoke("RefreshRun");view.UpdateLayout();
        Require(FindButton(view,"课堂实录")==null && FindButton(view,"为本次助教选择资料")==null,"disabled room actions");
        typeof(ClassroomWindow).GetMethod("OpenStudio",Hidden).Invoke(view,new object[]{true,null,false,null});
        Require(Read<ClassroomStudio>("studio")==null,"no disabled studio exception");
        session["instant"]=true;frame.SetValue(view,null);
        await Invoke("RefreshRun");
        await Tap("打开实时助教");
        var desk=Read<AssistantDesk>("assistant");
        Require(desk!=null && typeof(AssistantDesk).GetField("folderBar",Hidden).GetValue(desk)!=null,"local folder enabled");
        desk.Close();
        await Tap("课堂实录");
        var studio=Read<ClassroomStudio>("studio");
        Render(studio,"instant-studio");
        Require(FindButton(studio,"打开平台归档")==null,"no general public archive");
        const string pass="fixture-only-test-password";
        string root=Directory.GetCurrentDirectory(),folder,rec;
        Func<string,object,Task<Json>> post=(path,body)=>api.Call(path,body,token);
        try{ClassroomVault.CheckFolder(root,true);throw new Exception("shared bypass");}catch(IOException){}
        using(var v=ClassroomVault.Create(root,pass,owner,rid,"临时研讨",true,true)){
            folder=v.Folder;
            var d=v.Data;rec=d.Recording;
            byte[] pcm=new byte[32000];
            d.Running=true;
            for(int i=0;i<16;i++){
                v.Commit(pcm,pcm.Length,i*1000,i==2);
                var p=d.Parts[i];if(p.Command)continue;
                p.Text="第"+(i+1)+"段，如何提高课堂质量？请大家准备材料。";p.Reviewed=true;
            }
            d.Running=false;d.Finished=true;
            v.Save();v.Verify();ClassroomSync.Queue(v);
            int batches=0;
            try{
                await ClassroomSync.Send(v,async (path,body)=>{
                    var reply=await post(path,body);
                    if(path.EndsWith("/batches") && ++batches==2)throw new IOException("lost reply");
                    return reply;
                },CancellationToken.None);
                throw new Exception("lost reply not injected");
            }catch(IOException){}
            Require(d.Pending!=null && d.Watermark==12,"durable upload progress");
        }
        try{using(var wrong=ClassroomVault.OpenInstant(folder,pass,owner,Id()))throw new Exception("different instant accepted");}
        catch(InvalidOperationException){}
        var vault=ClassroomVault.OpenInstant(folder,pass,owner,rid);
        typeof(ClassroomStudio).GetField("vault",Hidden).SetValue(studio,vault);
        typeof(ClassroomStudio).GetMethod("QueuePage",Hidden).Invoke(studio,null);
        Render(studio,"resume");
        var button=FindButton(studio,"从已确认水位继续");
        Require(button!=null,"resume action");
        button.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        for(int i=0;i<300 && (bool)typeof(ClassroomStudio).GetField("busy",Hidden).GetValue(studio);i++)await Task.Delay(50);
        Require(vault.Data.Archived && vault.Data.Watermark==15 && vault.Data.Pending==null,"sealed receipt");
        Render(studio,"instant-sealed");
        Require(FindButton(studio,"保留已核对文字，新内容复核后更新同一份定稿")!=null,"continue action");
        var receipt=await post("instant/"+rid+"/recordings/"+rec,null);
        Require(receipt.Count==4 && !receipt.ContainsKey("segments"),"write-only scope");
        studio.Close();
        await Tap("暂停");
        Require((string)Read<Json>("snapshot")["status"]=="paused","pause");
        await Tap("继续");
        state=Read<Json>("snapshot");
        Require((string)state["status"]=="live","resume");
        await post("runs/"+rid+"/end",new {command_id=Id(),epoch=state["epoch"],version=state["version"],deadline=Due()});
        typeof(ClassroomWindow).GetMethod("Forget",Hidden).Invoke(view,null);
        Read<TextBox>("identifier").Text="t1@example.invalid";
        Read<PasswordBox>("secret").Password="Lab-only-credential-93";
        await Invoke("Login");
        await Tap("新建或继续临时课堂");
        view.Width=view.MinWidth;Save("history-small");
        token=(string)Read<Json>("session")["token"];
        var prior=(Json)((System.Collections.IList)(await post("instant",null))["items"])[0];
        Require((int)prior["recordings"]==1 && (string)prior["status"]=="ended","history");
        await Tap("补传");
        studio=Read<ClassroomStudio>("studio");
        Require(studio!=null && (string)typeof(ClassroomStudio).GetField("instantRun",Hidden).GetValue(studio)==rid,"matched history");
        studio.Close();
        await post("instant/"+rid+"/delete",new {command_id=Id(),confirmed=true,deadline=Due(),epoch=prior["epoch"],version=prior["version"]});
        Require(File.Exists(Path.Combine(folder,"index.ce")),"delete touched local media");
        File.WriteAllText("ok.txt","public login, create, host, folder, encrypted fixed disk, lost reply, reopen + receipt, command isolation, pause, resume, end, re-login, history, delete");
    }
}
}
