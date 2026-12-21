using System;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Markup;
using System.Windows.Media;
using Json=System.Collections.Generic.Dictionary<string,object>;

namespace ClassEcho {
internal static class AssistantTodoProbe {
    const BindingFlags Fields=BindingFlags.Instance|BindingFlags.NonPublic;
    const string Owner="fixture",Pass="classroom-private-test",Marker="回访浮点精度差异";
    static ClassroomStudio studio;
    static readonly string run=Id(),key=Id(),web=Id();
    static string Id(){return ClassroomVault.Key();}
    static void Check(bool ok,string why){if(!ok)throw new InvalidOperationException(why);}
    static void Set(string name,object value){typeof(ClassroomStudio).GetField(name,Fields).SetValue(studio,value);}
    static void Fresh(int ms=750){Set("mediaMs",ms);Set("mediaTick",Environment.TickCount);}
    static void Show(string name){
        typeof(ClassroomStudio).GetMethod(name,Fields).Invoke(studio,new object[]{0});
        studio.UpdateLayout();
    }
    static T Find<T>(DependencyObject node,string name) where T:FrameworkElement {
        var view=node as T;
        if(view!=null && (AutomationProperties.GetName(view)==name || Equals(view.ToolTip,name)))return view;
        for(int i=0;i<VisualTreeHelper.GetChildrenCount(node);i++){
            var item=Find<T>(VisualTreeHelper.GetChild(node,i),name);
            if(item!=null)return item;
        }
        return null;
    }
    static async Task Exercise(ClassroomVault vault){
        var d=vault.Data;
        Set("vault",vault);
        Check(studio.CaptureTodo(run,key)==null,"not recording");
        d.Running=true;
        vault.Append(new byte[32000],32000,0);
        Set("recording",true);
        using(var active=new CancellationTokenSource()){
            Set("active",active);
            Check(studio.CaptureTodo(run,key)==null,"no media");
            Fresh();Set("mediaTick",unchecked(Environment.TickCount-1001));
            Check(studio.CaptureTodo(run,key)==null,"stale media");
            Fresh();
            Check(studio.CaptureTodo(Id(),key)==null && studio.CaptureTodo(run,"bad")==null,"scope");
            d.Owner="other";
            Check(studio.CaptureTodo(run,key)==null,"identity");
            d.Owner=Owner;
            var commit=studio.CaptureTodo(run,key);
            Check(commit!=null && studio.CaptureBookmark(web,false)==null,"dependency on web marks");
            foreach(string invalid in new[]{null," ","\t\n",Marker+"\0",new string('课',161)})
                Check(!await commit(invalid),"invalid note");
            Check(vault.Bookmarks().Count==0,"empty mark left before teacher review");
            Set("webMarks",true);
            Fresh(850);
            var writeWeb=studio.CaptureBookmark(web,false);
            Check(writeWeb!=null && await writeWeb(false)==850,"web mark");
            Set("webMarks",false);Set("generation",1);
            Fresh(900);
            var commits=Enumerable.Range(0,24).Select(i=>commit(Marker)).ToArray();
            await Task.WhenAll(Task.Run(()=>vault.Append(new byte[32000],32000,1000)),Task.WhenAll(commits));
            var rows=vault.Bookmarks();
            Check(commits.All(t=>t.Result) && rows.Count==2 && d.LastMs==2000,"idempotency or audio");
            var todo=rows.Single(x=>x.Todo);
            Check(todo.Intent==key && todo.Ms==750 && todo.Note==Marker,"wrong media anchor");
            Check(vault.MarkAt(key,0,true)<0 && vault.MarkAt(web,0,true)==850,"browser visibility");
            Check(!await studio.CaptureTodo(run,web)(Marker),"cross-type overwrite");
            vault.Annotate(key,Marker+" · 已校订");
            Fresh(1700);
            Check(await commit("旧请求") && vault.Bookmarks().Single(x=>x.Todo).Note.EndsWith("已校订"),"late replay");
            string path=Path.Combine(vault.Folder,"bookmarks.ce");
            Check(!Encoding.UTF8.GetString(File.ReadAllBytes(path)).Contains(Marker),"plaintext sidecar");
            Set("closing",true);Check(!await commit(Marker),"locked");Set("closing",false);
            d.Finished=true;Check(!await commit(Marker),"finished");d.Finished=false;
            d.Pending=Id();Check(!await commit(Marker),"pending");d.Pending=null;
            var waiting=studio.CaptureTodo(run,Id());
            Task<bool> blocked;
            lock(typeof(ClassroomVault).GetField("bookmarkLock",Fields).GetValue(vault)){
                blocked=waiting(Marker);
                active.Cancel();
            }
            Check(!await blocked && vault.Bookmarks().Count==2,"revocation under write contention");
            using(var replacement=new CancellationTokenSource()){
                Set("active",replacement);Fresh(2230);
                Check(!await waiting(Marker),"previous recording epoch");
                Check(await studio.CaptureTodo(run,Id())("缺失原声待办"),"second epoch");
            }
            Set("active",null);Set("recording",false);
        }
        d.Running=false;d.Finished=true;
        foreach(var part in d.Parts){part.Reviewed=true;part.Text="录制片段";part.Origin="teacher";}
        vault.ProtectGap();
        Check(vault.Bookmarks().Single(x=>x.Ms==2230).Gap,"lost last buffer");
        Console.WriteLine("PASS scoped approval, 24 duplicate saves, independent web consent, live writer, lock, replug, gap");
        await Review(vault);
        await Sync(vault);
    }
    static async Task Review(ClassroomVault vault){
        Show("Review");
        var note=Find<TextBox>(studio,"本地备注");
        var menu=Find<ComboBox>(studio,"课堂待办与网页标记");
        var play=Find<Button>(studio,"从所选标记前一秒播放");
        var save=Find<Button>(studio,"仅保存在本机书签");
        Check(note!=null && menu!=null && play!=null && save!=null,"review controls");
        Check(note.Text.EndsWith("已校订") && !note.IsUndoEnabled && !note.AllowDrop &&
              note.ContextMenu==null && note.MaxLength==160,"sensitive editor");
        var copying=new DataObjectCopyingEventArgs(new DataObject(DataFormats.Text,"fixture"),false);
        note.RaiseEvent(copying);
        Check(copying.CommandCancelled,"copy allowed");
        string edited=Marker+new string('课',160-Marker.Length);
        note.Text=edited;
        studio.UpdateLayout();
        Check(save.IsEnabled && note.ActualWidth>200 && save.ActualWidth>=100 && note.ActualHeight<=108,"narrow review");
        menu.SelectedIndex=1;
        Check(note.Text=="" && menu.SelectedItem.ToString().Contains("网页标记"),"web note mismatch");
        menu.SelectedIndex=2;
        Check(!play.IsEnabled && menu.SelectedItem.ToString().Contains("缺口"),"gap replay");
        menu.SelectedIndex=0;
        Check(note.Text==edited && play.IsEnabled,"selection lost unsaved change");
        string file=Path.Combine(vault.Folder,"bookmarks.ce");
        byte[] original=File.ReadAllBytes(file);
        byte[] corrupt=(byte[])original.Clone();
        corrupt[19]^=7;
        File.WriteAllBytes(file,corrupt);
        for(int i=0;i<2;i++){
            save.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            Check(!save.IsEnabled && !menu.IsEnabled,"duplicate edit");
            for(int n=0;n<200 && !menu.IsEnabled;n++)await Task.Delay(10);
            Check(menu.IsEnabled && note.Text==edited,"retry state");
            if(i==0){
                Check(File.ReadAllBytes(file).SequenceEqual(corrupt) && save.IsEnabled,"unreadable file overwritten");
                File.WriteAllBytes(file,original);
            }
        }
        Check(!save.IsEnabled && vault.Bookmarks().Single(x=>x.Intent==key).Note==edited,"correction failed");
        Show("Playback");
        await Task.Delay(30);
        Check(note.Text=="" && Find<TextBox>(studio,"本地备注").Text==edited,"old view retained content");
        Console.WriteLine("PASS private WPF 640px review, 160 chars, web selection, missing media, copy block, tamper, retry and playback");
    }
    static async Task Sync(ClassroomVault vault){
        ClassroomSync.Queue(vault);
        int sent=0;
        string digest="";
        await ClassroomSync.Send(vault,(path,body)=>{
            sent++;
            string json=Store.Json.Serialize(body);
            Check(!json.Contains(Marker) && !json.Contains(key) && !json.Contains(web) &&
                  !json.Contains("缺失原声待办") && !json.Contains("bookmarks"),"note leaked");
            if(path.EndsWith("/seal"))digest=(string)Store.Json.Deserialize<Json>(json)["digest"];
            return Task.FromResult(new Json{{"rev",1},{"watermark",2},{"sealed",true},{"digest",digest}});
        },CancellationToken.None);
        Check(sent==4 && vault.Data.Archived && vault.Data.Notes.Count==0,"archive");
        Console.WriteLine("PASS four intercepted sync requests, no to-do, key or web bookmark");
    }
    static async Task Run(){
        var auth=new Json{{"owner_key",Owner},{"token","fake"},{"name","模拟教师"},{"public_device",false}};
        studio=new ClassroomStudio(null,auth,run,"测试"){ShowActivated=false,ShowInTaskbar=false,Opacity=0,Width=640,Height=465};
        studio.Show();
        string folder;
        using(var vault=ClassroomVault.Create(Environment.CurrentDirectory,Pass,Owner,run,"fixture",false)){
            folder=vault.Folder;
            await Exercise(vault);
            studio.Close();
        }
        using(var reopened=ClassroomVault.Open(folder,Pass,Owner,false)){
            var rows=reopened.Bookmarks();
            Check(rows.Count==3 && rows.Single(x=>x.Intent==key).Todo && rows.Single(x=>x.Intent==key).Note.Length==160,"reopen");
        }
        Console.WriteLine("PASS encrypted reopen after archive");
    }
    [STAThread] static int Main(){
        var app=new Application{ShutdownMode=ShutdownMode.OnExplicitShutdown};
        using(var stream=typeof(AssistantTodoProbe).Assembly.GetManifestResourceStream("Theme.xaml"))
            app.Resources.MergedDictionaries.Add((ResourceDictionary)XamlReader.Load(stream));
        using(var log=new StreamWriter("todo-results.txt"){AutoFlush=true}){
            Console.SetOut(log);
            app.Dispatcher.BeginInvoke(new Action(async ()=>{
                try{await Run();app.Shutdown(0);}
                catch(Exception e){Console.WriteLine(e);app.Shutdown(1);}
            }));
            return app.Run();
        }
    }
}
}
