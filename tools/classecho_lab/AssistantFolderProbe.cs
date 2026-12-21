using System;
using System.IO;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using Drawing=System.Drawing;
using Json=System.Collections.Generic.Dictionary<string,object>;

namespace ClassEcho {
internal sealed partial class AssistantDesk {
    static void Require(bool value,string name){
        if(!value)throw new Exception(name);
    }
    static string PathTo(string value){return Path.Combine(Environment.GetEnvironmentVariable("CLASSECHO_FOLDER_FIXTURE"),value);}
    static async Task Forbidden(string path){
        bool failed=false;
        try{await AssistantFolderReader.ReadAsync(path,CancellationToken.None);}
        catch(IOException){failed=true;}
        Require(failed,"read outside scope");
    }
    static async Task ProbeFiles(){
        await ProbeVisual();
        var watch=System.Diagnostics.Stopwatch.StartNew();
        var data=await AssistantFolderReader.ReadAsync(PathTo("docs"),CancellationToken.None);
        Console.WriteLine("read {0}, skipped {1}, limited {2}, elapsed {3} ms",
            data.Loaded,data.Skipped,data.Limited,watch.ElapsedMilliseconds);
        foreach(var row in data.Rows)Console.WriteLine("{0} => {1}",row.Source,row.Text);
        Require(data.Loaded==5 && data.Limited && data.Skipped>=8,"document count");
        Require(!File.Exists(PathTo("docs/loose.txt")) && !File.Exists("loose.txt") &&
            data.Rows.All(row=>!row.Text.Contains("LEAK") && !Path.IsPathRooted(row.Source)),"scope");
        Require(data.Find("资料里的前缀长度是什么？").Text.Contains("路由") &&
            data.Find("提交截止日").Source.Contains("幻灯片 2") &&
            data.Find("仓库编号").Text.Contains("甲四") &&
            data.Find("评审时间").Text.Contains("星期三") &&
            data.Find("评审何时开始？").Text.Contains("星期三") &&
            data.Find("会议在哪儿举行？").Text.Contains("二楼") &&
            !data.Find("宇宙年龄").Ok,"query");
        data.Clear();Require(!data.Any,"clear");
        await Forbidden(Path.GetPathRoot(PathTo("docs")));
        await Forbidden(PathTo("docs")+@"\..\outside");
        await Forbidden(@"\\example.invalid\not-a-share");
        await Forbidden(PathTo("docs")+":$DATA");
        data=await AssistantFolderReader.ReadAsync(PathTo("limit"),CancellationToken.None);
        Require(data.Loaded==AssistantFolderIndex.MaxFiles && data.Limited,"file limit");
        using(var cancel=new CancellationTokenSource()){
            Task task=AssistantFolderReader.ReadAsync(PathTo("limit"),cancel.Token);
            cancel.Cancel();
            try{await task;}catch(OperationCanceledException){}
            Require(task.IsCanceled,"worker cancellation");
        }
        Console.WriteLine("PASS sorted, bounded, scoped, independent document parsing, source lookup, cancel");
    }
    static void ProbeLoad(){
        var data=new AssistantFolderIndex();
        var words=new string(Enumerable.Range(0,102).Select(n=>(char)('进'+n)).ToArray());
        for(int i=0;i<AssistantFolderIndex.MaxLines;i++)
            data.Add("班会.md · "+i,words+i);
        Require(data.Full,"maximum number of passages");
        var query=new string(Enumerable.Range(0,96).Select(n=>(char)('五'+n)).ToArray());
        var durations=new long[12];
        for(int i=0;i<durations.Length;i++){
            var watch=System.Diagnostics.Stopwatch.StartNew();
            Require(!data.Find(query,true).Ok,"false finding at high load");
            durations[i]=watch.ElapsedMilliseconds;
        }
        Console.WriteLine("PASS 2400 rows 96-character query P50={0} ms worst={1} ms",
            durations.OrderBy(x=>x).ElementAt(6),durations.Max());
    }
    static async Task ProbeVisual(){
        using(var bitmap=new Drawing.Bitmap(820,320))
        using(var g=Drawing.Graphics.FromImage(bitmap))
        using(var font=new Drawing.Font("Arial",55)){
            g.Clear(Drawing.Color.White);
            g.DrawString("Digital Library",font,Drawing.Brushes.Black,18,85);
            using(var stream=new MemoryStream()){
                bitmap.Save(stream,Drawing.Imaging.ImageFormat.Png);
                stream.Position=0;
                var image=new AssistantFolderDocument(new AssistantFolderScan(),"poster.png").Read(stream,".png");
                foreach(var row in image.Rows)Console.WriteLine("{0} => {1}",row.Source,row.Text);
                Require(image.Find("Digital").Source.Contains("poster.png"),"PNG extraction");
            }
        }
        var data=await AssistantFolderReader.ReadAsync(PathTo("ocr"),CancellationToken.None);
        foreach(var row in data.Rows)Console.WriteLine("{0} => {1}",row.Source,row.Text);
        Require(data.Loaded==1 && data.Find("Network").Source.Contains("page.pdf"),"PDF + PNG extraction");
        Console.WriteLine("PASS WinRT PDF + OCR");
    }
    async Task ReadFixture(string folder){
        ReadFolder(PathTo(folder));
        for(int i=0;i<320 && folderRequest!=null;i++)await Task.Delay(100);
        Require(folderRequest==null && folderIndex!=null && folderIndex.Any,"read UI "+folderStatus.Text);
        UpdateLayout();
    }
    void RenderFolder(string name){
        UpdateLayout();
        var image=new RenderTargetBitmap((int)Math.Ceiling(ActualWidth),(int)Math.Ceiling(ActualHeight),
            96,96,PixelFormats.Pbgra32);
        image.Render(this);
        var encoder=new PngBitmapEncoder();
        encoder.Frames.Add(BitmapFrame.Create(image));
        using(var stream=File.Create(name+".png"))encoder.Save(stream);
    }
    async Task ProbeDesk(){
        Show();
        Width=320;Height=490;
        UpdateLayout();
        Require(!folderBar.IsVisible,"pre-consent");
        ReadFolder(PathTo("docs"));
        Require(folderRequest==null,"read without permit");
        ChooseLocalMaterials();
        Require(state.Text.Contains("仅本人查看"),"privacy warning "+state.Text);
        permit.IsChecked=true;
        permit.RaiseEvent(new RoutedEventArgs(CheckBox.ClickEvent));
        await ReadFixture("docs");
        Console.WriteLine("folder row {0}x{1} @320: {2}",folderBar.ActualWidth,folderBar.ActualHeight,folderStatus.Text);
        Require(folderBar.IsVisible && folderBar.ActualWidth>0 && folderBar.ActualWidth<Width &&
            chooseFolder.IsEnabled && refreshFolder.IsVisible && releaseFolder.IsVisible,"folder controls");
        await Task.Delay(70);
        RenderFolder("narrow");
        Width=470;Height=610;
        text.Text="会议地点在哪里？";SubmitText();
        await Task.Delay(70);
        RenderFolder("answer");
        Require(answer.Text.Contains("明德楼") && detail.Text.Contains("meeting.md") && text.Text=="","implicit query");
        text.Text="查资料 自动操作";SubmitText();
        Require(answer.Text.Contains("请一位同学") && choices.Children.Count==0 && due==0,"inert command");
        text.Text="请一位同学";SubmitText();
        Require(!answer.Text.Contains("自动操作"),"draw routing");
        text.Text="给十秒";SubmitText();
        Require(due>Now,"timer routing");Cancel();
        anchor=Now;submitted=Now;Recognized("前缀长度是什么");
        Require(answer.Text.Contains("匹配范围") && detail.Text.Contains("资料.docx"),"spoken query "+answer.Text);
        locateTerm.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        Require(answer.Text.Contains("引用本课字幕"),"caption consent");
        speech.IsChecked=true;
        await Task.Delay(90);
        var sample=new byte[640];
        tap.Block(sample,0,640,20);
        var data=new LessonDraft{Run="test",Recording="rec"};
        var part=new LessonPart{Start=0,End=20,Text="同学们，今天我们来学习前缀长度这个概念。"};
        Require(tap.TryOffer(new ClassroomLiveEvent(data,0,part,"transcript","small")),"dispatch");
        await Task.Delay(100);
        locateTerm.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        Require(answer.Text.Contains("匹配范围") && detail.Text.Contains("字幕"),"term "+answer.Text);
        speech.IsChecked=false;
        var former=folderIndex;
        await ReadFixture("more");
        Require(!former.Any && !folderIndex.Find("会议地点").Ok,"rebinding");
        ReadFolder(PathTo("docs"));
        RemoveFolder();
        await Task.Delay(420);
        Require(folderIndex==null && folderPath==null && !folderStatus.Text.Contains("docs"),"late worker result");
        await ReadFixture("docs");
        demo.IsChecked=true;
        Require(!folderBar.IsVisible && folderIndex==null && folderPath==null,"practice");
        demo.IsChecked=false;permit.IsChecked=true;
        permit.RaiseEvent(new RoutedEventArgs(CheckBox.ClickEvent));
        await ReadFixture("docs");
        Console.WriteLine("PASS privacy, narrow UI, voice/text routing, local terms, rebinding, late worker result");
    }
    internal static async Task ExerciseFolder(){
        await ProbeFiles();
        ProbeLoad();
        bool valid=true,sharing=false;
        var bound=new Json{{"is_host",true},{"run_id","test"},{"assistant_allowed",true}};
        var desk=new AssistantDesk("合成临时课堂",bound,()=>valid,()=>sharing,null);
        desk.SourceChanged(new AssistantAudioTap(0,"模拟麦克风",false,true));
        desk.EnableLocalMaterials();
        await desk.ProbeDesk();
        sharing=true;desk.Update();
        Require(!desk.folderBar.IsVisible && desk.folderPath==null && desk.folderIndex==null &&
            !desk.detail.Text.Contains("docx"),"presentation");
        sharing=false;desk.permit.IsChecked=true;
        desk.permit.RaiseEvent(new RoutedEventArgs(CheckBox.ClickEvent));
        await desk.ReadFixture("docs");
        valid=false;desk.Update();
        Require(!desk.IsVisible && desk.folderIndex==null && desk.folderPath==null && desk.Content==null,"logout");
        Console.WriteLine("PASS sharing, host grant revoked, retirement");
        Console.WriteLine("PASS complete");
    }
}

internal static class AssistantFolderProbe {
    [STAThread] static int Main(string[] args){
        if(AssistantFolderReader.WorkerRequest(args))return AssistantFolderReader.Worker();
        var app=new Application{ShutdownMode=ShutdownMode.OnExplicitShutdown};
        using(var stream=typeof(AssistantFolderProbe).Assembly.GetManifestResourceStream("Theme.xaml"))
            app.Resources.MergedDictionaries.Add((ResourceDictionary)XamlReader.Load(stream));
        using(var log=new StreamWriter("result.txt"){AutoFlush=true}){
            Console.SetOut(log);
            app.Dispatcher.BeginInvoke(new Action(async ()=>{
                try{await AssistantDesk.ExerciseFolder();app.Shutdown(0);}
                catch(Exception e){Console.WriteLine(e);app.Shutdown(1);}
            }));
            return app.Run();
        }
    }
}
}
