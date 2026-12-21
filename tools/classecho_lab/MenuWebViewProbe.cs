using System;
using System.Collections.Generic;
using System.IO;
using System.Threading.Tasks;
using System.Windows;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.Wpf;

// Installed WebView2 runtime, fresh temporary profile and local virtual hostnames.
// No platform requests, account or installed browser profile.
internal static partial class MenuWebViewProbe {
    static async Task Resize(Window window,CoreWebView2 web,string name){
        var readings=new List<string>();
        foreach(int width in new[]{1366,1360,1358,1280,1278,1080,1026,1024,1022,900,1022,1024,1026,1278,1280,1337}){
            int current=Int32.Parse(await web.ExecuteScriptAsync("innerWidth"));
            window.Width+=width-current;
            await Task.Delay(100);
            readings.Add(await web.ExecuteScriptAsync("window.menuBounds()"));
        }
        File.WriteAllText(name+"-resize.json","["+String.Join(",",readings)+"]");
    }
    [STAThread]
    static int Main(){
        var app=new Application();
        var view=new WebView2{CreationProperties=new CoreWebView2CreationProperties{
            BrowserExecutableFolder=Environment.GetEnvironmentVariable("CE_PROBE_ENGINE"),
            UserDataFolder=Path.GetFullPath("profile"),
            ProfileName="synthetic",IsInPrivateModeEnabled=true
        }};
        var window=new Window{Width=1350,Height=735,Content=view,ShowActivated=false,
            ShowInTaskbar=false,WindowStyle=WindowStyle.None,Title="ClassEcho · 菜单回归测试"};
        bool started=false;
        window.ContentRendered+=async (s,e)=>{
            if(started)return;
            started=true;
            var stopped=new TaskCompletionSource<bool>();
            try{
                await view.EnsureCoreWebView2Async(null);
                var web=view.CoreWebView2;
                File.WriteAllText("engine.txt",web.Environment.BrowserVersionString);
                web.Environment.BrowserProcessExited+=(sender,eventArgs)=>stopped.TrySetResult(true);
                web.Settings.AreHostObjectsAllowed=false;
                web.Settings.AreDevToolsEnabled=false;
                web.Settings.IsStatusBarEnabled=false;
                foreach(string host in new[]{"ce-probe.invalid","outside.invalid"})
                    web.SetVirtualHostNameToFolderMapping(host,Path.GetFullPath("www"),CoreWebView2HostResourceAccessKind.Deny);
                web.NavigationStarting+=(sender,nav)=>{
                    if(!nav.Uri.StartsWith(Platform+"/") && !nav.Uri.StartsWith("https://outside.invalid/"))nav.Cancel=true;
                };
                foreach(string name in new[]{"before","compat","current","outside"}){
                    if(name=="compat")await web.AddScriptToExecuteOnDocumentCreatedAsync(LegacySidebar);
                    string url=(name=="outside"?"https://outside.invalid":Platform)+"/"+name+".html";
                    var finished=new TaskCompletionSource<string>();
                    EventHandler<CoreWebView2WebMessageReceivedEventArgs> receive=(sender,message)=>{
                        if(message.Source==url)finished.TrySetResult(message.WebMessageAsJson);
                    };
                    web.WebMessageReceived+=receive;
                    web.Navigate(url);
                    if(await Task.WhenAny(finished.Task,Task.Delay(15000))!=finished.Task)
                        throw new TimeoutException("Menu test timed out: "+name);
                    web.WebMessageReceived-=receive;
                    File.WriteAllText(name+".json",await finished.Task);
                    if(name!="outside")await Resize(window,web,name);
                }
            }catch(Exception ex){File.WriteAllText("error.txt",ex.ToString());Environment.ExitCode=1;}
            view.Dispose();
            if(Environment.ExitCode==0 && await Task.WhenAny(stopped.Task,Task.Delay(6000))!=stopped.Task)
                Environment.ExitCode=2;
            app.Shutdown(Environment.ExitCode);
        };
        return app.Run(window);
    }
}
