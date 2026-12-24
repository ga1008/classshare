using System;
using System.Linq;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using Microsoft.Web.WebView2.Core;

namespace ClassEcho {
internal sealed partial class StudyBrowser {
    bool Front(Sheet t){
        return Ready && Displayed(t) && (t.Float==null?IsActive:t.Float.Host.IsActive) && !t.Loading && !t.Failed;
    }
    static bool ClassPage(string url){
        Uri uri;
        return Uri.TryCreate(url,UriKind.Absolute,out uri) && Official(url) &&
            Regex.IsMatch(uri.AbsolutePath,@"^/classroom/[1-9][0-9]*$");
    }
    static bool ScopeMatches(Uri uri,object lesson){
        var parts=uri.Query.TrimStart('?').Split('&').Select(p=>p.Split(new[]{'='},2))
            .Where(p=>Uri.UnescapeDataString(p[0])=="session_id").ToArray();
        return parts.Length==0 || parts.Length==1 && parts[0].Length==2 &&
            Uri.UnescapeDataString(parts[0][1])==Convert.ToString(lesson);
    }
    static async Task<bool> Editing(Sheet t){
        var web=t.View.CoreWebView2;
        if(web==null || !ClassPage(web.Source))return false;
        try{
            var result=await web.ExecuteScriptAsync("Boolean(window.classEchoBridge?.editing)");
            return result!="false";
        }catch{return true;}
    }
    async Task<bool> MayDiscard(Sheet t,string action){
        if(!ContainsPage(t) || !Ready || t.Checking)return false;
        t.Checking=true;
        int generation=t.Generation;
        try{
            bool dirty=await Editing(t);
            if(!Ready || !ContainsPage(t) || t.Generation!=generation)return false;
            if(dirty && MessageBox.Show(t.Float==null?(Window)this:t.Float.Host,
                "此页可能有未提交的输入。取消可保留当前内容。","确认"+action,
                MessageBoxButton.OKCancel,MessageBoxImage.Question,MessageBoxResult.Cancel)!=MessageBoxResult.OK)return false;
            return Ready && ContainsPage(t) && t.Generation==generation;
        }finally{t.Checking=false;}
    }
    async void ReloadPage(Sheet t){
        if(t!=null && await MayDiscard(t,"刷新") && Displayed(t) && t.View.CoreWebView2!=null)t.View.CoreWebView2.Reload();
    }
    async Task<string> ReturnInteraction(ClassroomWindow owner,long offering,long lesson){
        const string stopped="已取消交接 · 请核对登录和课次";
        int stamp=epoch;
        Func<bool> valid=()=>Ready && owner==room && stamp==epoch && ClassroomSurface.Enabled;
        if(!valid())return stopped;
        string path="/classroom/"+offering;
        foreach(var t in Pages().OrderByDescending(x=>x==active).ToArray()){
            if(!valid())return stopped;
            if(!ContainsPage(t) || t.Loading || t.Failed || !ClassPage(t.Url) || new Uri(t.Url).AbsolutePath!=path)continue;
            var web=t.View.CoreWebView2;
            if(web==null || !ScopeMatches(new Uri(web.Source),lesson))continue;
            int generation=t.Generation;
            string result;
            try{
                result=await web.ExecuteScriptAsync(
                    "(()=>{const b=window.classEchoBridge;return b?.surface===2 && b.lesson==="+lesson+
                    " ? (b.editing?'editing':'match') : 'other'})()");
            }catch{continue;}
            if(!valid())return stopped;
            if(!ContainsPage(t) || generation!=t.Generation || !ClassPage(web.Source) || new Uri(web.Source).AbsolutePath!=path)continue;
            if(result=="\"editing\""){
                var choice=MessageBox.Show(owner,"当前课次有未提交输入。选「是」保留原页并另开，选「否」回到原页继续编辑。",
                    "回到课堂",MessageBoxButton.YesNoCancel,MessageBoxImage.Question,MessageBoxResult.Cancel);
                if(!valid() || !ContainsPage(t) || generation!=t.Generation || choice==MessageBoxResult.Cancel)return stopped;
                if(choice==MessageBoxResult.Yes)break;
            }else if(result!="\"match\"")continue;
            if(!ScopeMatches(new Uri(web.Source),lesson))continue;
            if(t.Float!=null){t.Float.Host.Activate();t.View.Focus();}
            else {SelectTab(t);Raise();}
            // Windows can restore the dialog owner before activating the chosen
            // browser. Focus once, never repeatedly steal focus from another app.
            for(int i=0;i<6 && valid() && Displayed(t) && generation==t.Generation && !Front(t);i++)
                await Task.Delay(40);
            if(!valid() || !ContainsPage(t) || !Displayed(t) || generation!=t.Generation ||
                web!=t.View.CoreWebView2 || t.Loading || t.Failed || !ClassPage(web.Source) ||
                new Uri(web.Source).AbsolutePath!=path || !ScopeMatches(new Uri(web.Source),lesson))return stopped;
            if(Front(t))t.View.Focus();
            // A navigation hint only. The page waits for focus before consuming
            // a pending return using its own active web session.
            web.PostWebMessageAsJson("{\"ceReturn\":"+lesson+"}");
            return Front(t)?"已回到原页 · 在网页核对本课":"已保留原页 · 切回课堂窗口继续核对";
        }
        if(!valid())return stopped;
        if(tabs.Count>=TabLimit){Raise();ShowTabs();return "标签已满 · 请保留或关闭一页后重试";}
        var sheet=await OpenTab(Platform+path+"?tab=interaction&session_id="+lesson+"&ce_return=1");
        if(!valid() || sheet==null || active!=sheet)return stopped;
        Raise();return "已请求打开互动页 · 网页将核对本课";
    }
    static void FitTools(Border panel,double width,double height){
        bool narrow=width<760;
        DockPanel.SetDock(panel,narrow?Dock.Bottom:Dock.Right);
        panel.Width=narrow?Double.NaN:Math.Min(400,Math.Max(320,width*.34));
        panel.Height=narrow?Math.Max(100,Math.Min(height-142,height<570?height-142:height*.58)):Double.NaN;
    }
}
}
