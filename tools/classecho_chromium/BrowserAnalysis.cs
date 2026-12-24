using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Net;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Media.Imaging;
using Microsoft.Web.WebView2.Core;
using Json=System.Collections.Generic.Dictionary<string,object>;

namespace ClassEcho {
internal sealed partial class ClassroomApi {
    internal Task<Json> StudyPage(Json payload,string token,CancellationToken stop){
        return Task.Run(()=>{
            var codec=new JavaScriptSerializer{MaxJsonLength=524288,RecursionLimit=16};
            var data=Encoding.UTF8.GetBytes(codec.Serialize(payload));
            if(data.Length>393216)throw new InvalidDataException("页面内容太大，请取消附图后重试");
            var req=(HttpWebRequest)WebRequest.Create(root+"browser/analyze");
            req.Method="POST";req.AllowAutoRedirect=false;req.Timeout=85000;req.ReadWriteTimeout=85000;
            req.ContentType="application/json";req.ContentLength=data.Length;
            req.Headers[HttpRequestHeader.Authorization]="Bearer "+token;
            req.CachePolicy=new System.Net.Cache.RequestCachePolicy(System.Net.Cache.RequestCacheLevel.NoCacheNoStore);
            using(stop.Register(req.Abort)){
                try{
                    stop.ThrowIfCancellationRequested();
                    using(var s=req.GetRequestStream())s.Write(data,0,data.Length);
                    using(var response=(HttpWebResponse)req.GetResponse()){
                        if(response.StatusCode!=HttpStatusCode.OK || !response.ContentType.StartsWith("application/json"))
                            throw new InvalidDataException("平台响应异常，请重试");
                        using(var reader=new StreamReader(response.GetResponseStream(),Encoding.UTF8)){
                            var buffer=new char[131073];
                            int count=reader.ReadBlock(buffer,0,buffer.Length);
                            if(count>=buffer.Length)throw new InvalidDataException("回复过长，请缩小提问范围");
                            return codec.Deserialize<Json>(new string(buffer,0,count));
                        }
                    }
                }catch(WebException e){
                    stop.ThrowIfCancellationRequested();
                    using(var response=e.Response as HttpWebResponse){
                        int code=response==null?0:(int)response.StatusCode;
                        throw new ClassroomError(code,code==401?"登录已过期，请重新登录":code==403?"本页或当前考试不允许使用助手":
                            code==404?"平台尚未开放网页分析":code==409?"分析已失效，请重新提问":code==429?"请求较多，请稍后重试":
                            code==413?"页面过大，请取消附图后重试":code==422?"页面无法分析，请刷新后重试":"连接中断，请稍后重试");
                    }
                }finally{Array.Clear(data,0,data.Length);}
            }
        },stop);
    }
}

internal sealed partial class StudyBrowser {
    const int MaxRounds=3;
    sealed class Turn {
        internal string Question,Answer;
        internal readonly List<string> Steps=new List<string>();
    }
    sealed class PageStudy {
        internal readonly List<Turn> Dialog=new List<Turn>();
        internal CancellationTokenSource Work;
        internal TaskCompletionSource<bool> Confirm;
        internal string Stage="",ReloadUrl;
        internal bool Picture,ClearCache;
        internal void Cancel(){
            var pending=Work;var prompt=Confirm;
            Work=null;Confirm=null;ReloadUrl=null;Picture=false;ClearCache=false;
            if(pending!=null){Stage="已停止，问题已保留";pending.Cancel();}
            if(prompt!=null)prompt.TrySetResult(false);
        }
    }
    void CancelQuestions(){foreach(var t in Pages())t.Study.Cancel();}
    void ResetQuestion(Sheet t){
        t.Study.Cancel();t.Study.Stage="";t.Study.Dialog.Clear();t.Draft="";
        if(Displayed(t) && t.Mode=="chat")RenderTools(t);
    }
    void BeforeNavigation(Sheet t,CoreWebView2NavigationStartingEventArgs e){
        var a=t.Study;
        if(a.Work!=null && a.ReloadUrl==e.Uri && !e.IsRedirected){
            a.ReloadUrl=null;return;
        }
        ResetQuestion(t);
    }
    static string Slice(string text,int n){
        if(text.Length<=n)return text;
        return text.Substring(0,Char.IsHighSurrogate(text[n-1])?n-1:n);
    }
    static string Redact(string s){
        s=Regex.Replace(s,@"(?i)(?:bearer\s+|ce1_|sk-)[\w.~-]+|[A-Za-z0-9_-]{32,}","[隐藏]");
        return Regex.Replace(s,@"(?i)(password|token|secret|session|authorization|cookie|验证码|密码)\s*[:=：]\s*\S+","[隐藏]");
    }
    static string PageLabel(Uri uri){
        // Only the platform path is needed for the student assessment policy.
        string path=Official(uri.AbsoluteUri)?uri.AbsolutePath:"/";
        if(path.StartsWith("/materials/render-content/"))path="/materials/render-content/";
        if(path.Length>850 || Regex.IsMatch(path,@"(?i)token|activate|reset|callback|oauth|magic-link|verify"))
            throw new InvalidDataException("验证页面不支持分析");
        return uri.GetLeftPart(UriPartial.Authority)+Redact(path);
    }
    static string Reader(){
        using(var stream=typeof(StudyBrowser).Assembly.GetManifestResourceStream("PageReader"))
        using(var r=new StreamReader(stream))return r.ReadToEnd();
    }
    static async Task<Json> Dev(CoreWebView2 web,string method,object args,CancellationToken stop){
        var codec=new JavaScriptSerializer{MaxJsonLength=800000,RecursionLimit=44};
        var call=web.CallDevToolsProtocolMethodAsync(method,codec.Serialize(args));
        if(await Task.WhenAny(call,Task.Delay(5000,stop))!=call){
            stop.ThrowIfCancellationRequested();throw new InvalidDataException("页面没有响应，请刷新后重试");
        }
        stop.ThrowIfCancellationRequested();
        return codec.Deserialize<Json>(await call);
    }
    async Task<Json> ReadPage(CoreWebView2 web,string mode,CancellationToken stop){
        if(!new[]{"visible","ready","document","source","network","cache","refresh"}.Contains(mode))
            throw new InvalidDataException("无法识别分析方式");
        var owner=Pages().FirstOrDefault(t=>Displayed(t) && t.View.CoreWebView2==web);
        if(owner==null)throw new OperationCanceledException();
        if(Official(web.Source) && new Uri(web.Source).AbsolutePath.StartsWith("/materials/render-view/")){
            // Sandboxed courseware can live in a separate renderer. Never read unrelated frames.
            var slide=owner.Slide;
            if(slide==null)throw new InvalidDataException("课件尚未就绪，请稍后重试");
            var script="(location.origin==='"+
                Platform+"' && /^[/]materials[/](render-content|render)[/]/.test(location.pathname)) ? ("+
                Reader().Replace("__MODE__",mode)+"\n) : null";
            var task=slide.ExecuteScriptAsync(script);
            if(await Task.WhenAny(task,Task.Delay(4000,stop))!=task){
                stop.ThrowIfCancellationRequested();throw new InvalidDataException("课件未响应，请重试");
            }
            var raw=await task;stop.ThrowIfCancellationRequested();
            if(slide!=owner.Slide || raw==null || raw.Length>500000)throw new InvalidDataException("课件已更新，请重试");
            var doc=new JavaScriptSerializer{MaxJsonLength=500000,RecursionLimit=12}.Deserialize<Json>(raw);
            if(doc==null || (doc.ContainsKey("blocked") && Equals(doc["blocked"],true)))
                throw new InvalidDataException("此课件暂不支持读取");
            doc["fields"]=true;
            return doc;
        }
        var tree=await Dev(web,"Page.getFrameTree",new {},stop);
        object frame=((Json)((Json)tree["frameTree"])["frame"])["id"];
        var world=await Dev(web,"Page.createIsolatedWorld",new{frameId=frame,worldName="ClassEcho.read"},stop);
        var data=await Dev(web,"Runtime.evaluate",new{expression=Reader().Replace("__MODE__",mode),
            contextId=world["executionContextId"],returnByValue=true,timeout=1800},stop);
        if(data.ContainsKey("exceptionDetails"))throw new InvalidDataException("无法读取此页面，请等待加载完成");
        var content=(Json)((Json)data["result"])["value"];
        if(content.ContainsKey("blocked") && (bool)content["blocked"])throw new InvalidDataException("为保护账号，验证或密码页面不支持分析");
        return content;
    }
    static string Visible(Json page){
        string all=page["title"]+"\n"+String.Join("\n",((IEnumerable)page["rows"]).Cast<Json>().Select(x=>(string)x["text"]));
        if(all.Trim().Length==0)all="页面没有可读正文";
        return Slice(all,17700)+(all.Length>17700 || (bool)page["truncated"]?"\n[内容已截取]":"");
    }
    static string Filter(Json data,Json plan){
        int limit=Math.Max(1,Math.Min(80,Convert.ToInt32(plan["limit"])));
        string group=(string)plan["group"],text=(string)plan["contains"],check=(string)plan["verify"];
        if(text.Length>64)throw new InvalidDataException("筛选条件过长");
        var rows=((IEnumerable)data["rows"]).Cast<Json>().Where(x=>(group=="all" || group==(string)x["type"]) &&
            ((string)x["text"]).IndexOf(text,StringComparison.OrdinalIgnoreCase)>=0).ToArray();
        string stats="命中 "+rows.Length+" 项"+((bool)data["truncated"]?"（已截取）":"");
        if(new[]{"network","cache","refresh"}.Contains(plan["action"])){
            var matched=rows.Where(x=>x.ContainsKey("bytes")).ToArray();
            stats+="。资源记录 "+data["total"]+" 项，最近 "+data["sampled"]+" 项传输 "+data["bytes"]+" B，明确缓存 "+data["cached"]+" 项，零传输未明 "+data["unknown"]+" 项";
            if(check=="sizes"){
                stats+="\n筛选后合计 "+matched.Sum(x=>Convert.ToInt64(x["bytes"]))+" B，解码 "+matched.Sum(x=>Convert.ToInt64(x["decoded"]))+" B";
                rows=matched.OrderByDescending(x=>Convert.ToInt64(x["bytes"])).ToArray();
            }
        }
        if(check=="count")return stats;
        var parts=rows.Take(limit).Select(x=>(string)x["text"]);
        string result=stats+"\n"+String.Join("\n",parts);
        return Slice(result,5900)+(result.Length>5900 || rows.Length>limit?"\n[已截取]":"");
    }
    static async Task<string> Screenshot(CoreWebView2 web,CancellationToken stop){
        using(var buffer=new MemoryStream()){
            await web.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Jpeg,buffer);
            stop.ThrowIfCancellationRequested();
            if(buffer.Length>16000000)throw new InvalidDataException("画面过大，请取消附图");
            return await Task.Run(()=>{
                buffer.Position=0;
                var meta=BitmapFrame.Create(buffer,BitmapCreateOptions.DelayCreation,BitmapCacheOption.None);
                int maxWidth=Math.Min(1280,Math.Min(meta.PixelWidth,1440*meta.PixelWidth/Math.Max(1,meta.PixelHeight)));
                foreach(int width in new[]{maxWidth,maxWidth*3/4,maxWidth/2}){
                    if(width<1)break;
                    buffer.Position=0;
                    var src=new BitmapImage();src.BeginInit();src.CacheOption=BitmapCacheOption.OnLoad;
                    src.StreamSource=buffer;src.DecodePixelWidth=width;src.EndInit();
                    if(src.PixelHeight>1440)continue;
                    var enc=new JpegBitmapEncoder{QualityLevel=72};enc.Frames.Add(BitmapFrame.Create(src));
                    using(var output=new MemoryStream()){
                        enc.Save(output);if(output.Length<145000)return Convert.ToBase64String(output.ToArray());
                    }
                }
                throw new InvalidDataException("画面过大，请取消附图");
            },stop);
        }
    }
    void ProgressFor(Sheet t,string message){
        t.Study.Stage=message;
        if(Displayed(t) && t.Mode=="chat")RenderTools(t);
    }
    static string StepName(string type){
        switch(type){
            case "document":return "读取整页";
            case "source":return "整理页面结构";
            case "network":return "统计资源请求";
            case "cache":return "核对传输和缓存";
            case "refresh":return "刷新后核对";
            default:throw new InvalidDataException("不支持的分析步骤");
        }
    }
    async Task<bool> ReloadForStudy(Sheet t,CoreWebView2 web,string url,CancellationToken stop){
        var a=t.Study;
        a.ClearCache=false;
        a.Confirm=new TaskCompletionSource<bool>();
        var choice=a.Confirm.Task;
        ProgressFor(t,"需要绕过缓存刷新本页，未保存内容可能丢失。");
        bool yes=await Task.WhenAny(choice,Task.Delay(45000,stop))==choice && await choice;
        stop.ThrowIfCancellationRequested();a.Confirm=null;
        if(!yes)return false;
        if(await Editing(t)){ProgressFor(t,"页面有未提交的输入，已保留原页");return false;}
        stop.ThrowIfCancellationRequested();
        if(a.ClearCache){
            ProgressFor(t,"正在清理本次浏览缓存…");
            var clear=web.Profile.ClearBrowsingDataAsync(CoreWebView2BrowsingDataKinds.DiskCache);
            if(await Task.WhenAny(clear,Task.Delay(8000,stop))!=clear){
                stop.ThrowIfCancellationRequested();
                throw new InvalidDataException("清理缓存超时，未刷新页面");
            }
            await clear;stop.ThrowIfCancellationRequested();
        }
        ProgressFor(t,"正在刷新并等待页面稳定…");
        ulong previous=t.Navigation;
        a.ReloadUrl=url;
        await Dev(web,"Page.reload",new{ignoreCache=true},stop);
        string last="";int stable=0;
        for(int i=0;i<45;i++){
            await Task.Delay(300,stop);
            if(t.Navigation==previous || t.Loading)continue;
            if(t.Failed || web.Source!=url)break;
            var info=await ReadPage(web,"ready",stop);
            string now=info["count"]+"/"+info["length"]+"/"+info["height"];
            stable=now==last && (bool)info["ready"]?stable+1:0;last=now;
            if(stable>=3)return true;
        }
        throw new InvalidDataException("页面未稳定，已停止分析，请稍后重试");
    }
    async void QuoteLesson(Sheet t){
        if(!Ready || !Displayed(t) || t.Study.Work!=null || t.Loading || t.Failed ||
           room==null || !room.CanQuotePage || t.View.CoreWebView2==null)return;
        var owner=room;var web=t.View.CoreWebView2;var address=web.Source;
        int generation=t.Generation,login=epoch;
        var slide=t.Slide;
        Func<bool> live=()=>Ready && room==owner && login==epoch && Displayed(t) && !t.Loading && !t.Failed &&
            t.Generation==generation && t.View.CoreWebView2==web && t.Slide==slide && Material(address) && web.Source==address;
        Func<Json,string> excerpt=doc=>Slice(String.Join("\n",((IEnumerable)doc["rows"])
            .Cast<Json>().Select(r=>(string)r["text"])).Trim(),600);
        try{
            if(!live())return;
            string text=excerpt(await ReadPage(web,"visible",CancellationToken.None));
            if(!live())return;
            if(text.Length<2)throw new InvalidDataException();
            bool opened=owner.QuotePage(text,live,async stop=>{
                if(!live())return false;
                var now=await ReadPage(web,"visible",stop);
                return live() && excerpt(now)==text;
            });
            if(live())ProgressFor(t,opened?"请在助教核对本页节选":"请在助教确认仅本人查看，再引用");
        }catch{if(live())ProgressFor(t,"本页无法引用，可在助教手动补录");}
    }
    async void Ask(Sheet t){
        var a=t.Study;
        if(!Ready || !Displayed(t) || a.Work!=null || t.Loading || t.Failed || t.View.CoreWebView2==null || String.IsNullOrWhiteSpace(t.Draft))return;
        var web=t.View.CoreWebView2;string url=web.Source,question=t.Draft.Trim();
        var session=a.Work=new CancellationTokenSource(TimeSpan.FromMinutes(6));
        var stop=session.Token;
        var turn=new Turn{Question=question};
        var snapshots=new List<Json>();
        string past=String.Join("\n",a.Dialog.Where(x=>x.Answer!=null).Reverse().Take(3).Reverse()
            .Select(x=>Slice(x.Question,320)+"\n"+Slice(x.Answer,970)));
        a.Dialog.RemoveAll(x=>x.Answer==null);
        a.Dialog.Add(turn);if(a.Dialog.Count>10)a.Dialog.RemoveAt(0);
        Action guard=()=>{
            stop.ThrowIfCancellationRequested();
            if(!Displayed(t) || !Ready || web!=t.View.CoreWebView2 || web.Source!=url || a.Work!=session)throw new OperationCanceledException();
        };
        try{
            var uri=new Uri(url);
            if(!Allowed(uri))throw new InvalidDataException("此页无法分析");
            string label=PageLabel(uri);
            ProgressFor(t,"正在连接网页助手…");
            var capabilities=await api.AssistantRead("capabilities",null,stop);guard();
            if(!capabilities.ContainsKey("browser_ai") || !Equals(capabilities["browser_ai"],1))
                throw new InvalidDataException("平台尚未开放网页分析，未发送页面内容");
            ProgressFor(t,"正在读取本页…");
            var visible=await ReadPage(web,"visible",stop);guard();
            string image="";
            if(a.Picture){
                if((bool)visible["fields"])throw new InvalidDataException("此页含表单或嵌入内容，请取消附图");
                image=await Screenshot(web,stop);guard();
            }
            var body=new Json{{"chain",Guid.NewGuid().ToString("N")},{"question",question},{"page",label},
                {"visible",Visible(visible)},{"history",past},{"image",image},{"steps",snapshots}};
            var used=new HashSet<string>();
            for(int step=0;step<=MaxRounds;step++){
                guard();
                ProgressFor(t,step==0?"正在分析…":step==MaxRounds || body.ContainsKey("finish")?"正在汇总答案…":"正在核对 · "+step+"/3");
                var result=await api.StudyPage(body,deviceToken,stop);guard();
                body.Remove("image");
                if(result.ContainsKey("answer")){
                    turn.Answer=(string)result["answer"];
                    if(String.IsNullOrWhiteSpace(turn.Answer))throw new InvalidDataException("回复为空，请重试");
                    t.Draft="";a.Picture=false;a.Stage="";return;
                }
                if(step>=MaxRounds || body.ContainsKey("finish"))throw new InvalidDataException("已达分析上限，请重新提问");
                var plan=(Json)result["plan"];
                string action=(string)plan["action"],name=StepName(action);
                string value;
                if(AdaptiveCapture.Level>=2){
                    value="课堂录制优先，已暂停补查，请仅使用已有内容";body["finish"]=true;
                }else if((result.ContainsKey("skip") && Equals(result["skip"],true)) ||
                    !used.Add(new JavaScriptSerializer().Serialize(plan)) || (action=="refresh" && !used.Add("refresh"))){
                    value="重复请求已跳过，请使用已有资料";body["finish"]=true;
                }else if(action=="refresh" && !await ReloadForStudy(t,web,url,stop)){
                    guard();value="未获准刷新，请使用已有资料";body["finish"]=true;
                }else{
                    guard();ProgressFor(t,name+" · "+(step+1)+"/3");
                    var detail=await ReadPage(web,action,stop);guard();
                    value=Filter(detail,plan);
                    if(action=="refresh")value=(a.ClearCache?"已清理本次浏览缓存，":"已绕过缓存，")+value;
                }
                turn.Steps.Add(name+" · "+Slice(value.Split('\n')[0],120));
                snapshots.Add(new Json{{"plan",plan},{"result",value}});
                body["ticket"]=result["ticket"];
            }
        }catch(OperationCanceledException){if(a.Work==session)a.Stage="分析超时或页面已改变，请重试";}
        catch(InvalidDataException ex){if(a.Work==session)a.Stage=ex.Message;}
        catch(ClassroomError ex){if(a.Work==session)a.Stage=ex.Message;}
        catch(Exception){if(a.Work==session)a.Stage="网页分析中断，请重新发送";}
        finally{
            session.Dispose();
            if(a.Work==session){
                a.Work=null;a.Confirm=null;a.ReloadUrl=null;a.ClearCache=false;
                if(Displayed(t) && t.Mode=="chat")RenderTools(t);
            }
        }
    }
}
}
