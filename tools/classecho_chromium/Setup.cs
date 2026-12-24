using System;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Linq;
using System.Diagnostics;
using System.Threading;
using System.Threading.Tasks;
using System.Drawing;
using System.Windows.Forms;
using System.Collections.Generic;

internal sealed class Setup : Form {
    readonly string root=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"Programs","ClassEchoStudy");
    readonly string self=Assembly.GetExecutingAssembly().Location;
    readonly Label stage=new Label(),details=new Label(),percent=new Label();
    readonly ProgressBar progress=new ProgressBar();
    readonly Button retry=new Button();
    volatile Tuple<string,int,string> snapshot;
    bool working;
    static string Hex(Stream stream){
        using(var sha=SHA256.Create())return BitConverter.ToString(sha.ComputeHash(stream)).Replace("-","").ToLowerInvariant();
    }
    Setup(){
        Text="课声  ·  安装";Icon=Icon.ExtractAssociatedIcon(self);
        AutoScaleMode=AutoScaleMode.Dpi;AutoScaleDimensions=new SizeF(96,96);
        BackColor=Color.FromArgb(243,246,243);ForeColor=Color.FromArgb(24,41,35);
        Font=new Font("Microsoft YaHei UI",10);FormBorderStyle=FormBorderStyle.FixedSingle;
        StartPosition=FormStartPosition.CenterScreen;ClientSize=new Size(480,242);MaximizeBox=false;
        var green=Color.FromArgb(31,107,82);
        var brand=new Label{Text="课声   /   LanShare",ForeColor=green,Font=new Font(Font,FontStyle.Bold)};
        brand.SetBounds(32,25,400,28);
        stage.Font=new Font(Font.FontFamily,16,FontStyle.Bold);stage.SetBounds(30,63,320,40);
        percent.ForeColor=green;percent.TextAlign=ContentAlignment.MiddleRight;percent.SetBounds(357,63,89,36);
        progress.SetBounds(34,115,412,10);progress.Maximum=1000;progress.Style=ProgressBarStyle.Continuous;
        details.ForeColor=Color.FromArgb(67,91,81);details.SetBounds(32,141,418,53);
        retry.Text="重试";retry.BackColor=green;retry.ForeColor=Color.White;retry.FlatStyle=FlatStyle.Flat;
        retry.SetBounds(347,193,98,34);retry.Visible=false;
        Controls.AddRange(new Control[]{brand,stage,percent,progress,details,retry});
        var tick=new System.Windows.Forms.Timer{Interval=90};
        tick.Tick+=(s,e)=>{var m=snapshot;if(m!=null){
            stage.Text=m.Item1;progress.Value=m.Item2;percent.Text=(m.Item2/10)+"%";details.Text=m.Item3;
        }};
        tick.Start();Shown+=(s,e)=>Run();retry.Click+=(s,e)=>Run();
        FormClosing+=(s,e)=>{if(working && e.CloseReason==CloseReason.UserClosing)e.Cancel=true;};
    }
    async void Run(){
        if(working)return;
        working=true;retry.Visible=false;
        try{
            await Task.Run((Action)Install);
            ShowProgress("安装完成",1000,"正在打开课声浏览器…");await Task.Delay(480);
            var app=Path.Combine(root,"current","ClassEcho.exe");
            Process.Start(new ProcessStartInfo(app,"--browser"){WorkingDirectory=Path.GetDirectoryName(app),UseShellExecute=false});
            working=false;Close();
        }catch(Exception e){
            working=false;
            ShowProgress("安装未完成",0,e is ApplicationException?e.Message:"请检查磁盘空间、系统拦截记录及安装包完整性，然后重试。");
            retry.Visible=true;
        }
    }
    void ShowProgress(string text,int n,string note){snapshot=Tuple.Create(text,n,note);}
    static void Plain(string path){
        if((File.GetAttributes(path)&FileAttributes.ReparsePoint)!=0)throw new ApplicationException("安装目录存在链接，请联系机房管理员。");
    }
    static void Erase(string path){
        if(!Directory.Exists(path))return;
        Plain(path);
        if(!File.Exists(Path.Combine(path,".ce-install")))throw new ApplicationException("发现其他文件，请联系管理员核对安装目录。");
        RemoveTree(path);
    }
    static void RemoveTree(string path){
        Plain(path);
        foreach(var file in Directory.GetFiles(path)){Plain(file);File.Delete(file);}
        foreach(var dir in Directory.GetDirectories(path))RemoveTree(dir);
        Directory.Delete(path);
    }
    void Link(string folder,string title,string args){
        Directory.CreateDirectory(folder);
        var shell=Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
        var path=Path.Combine(folder,title+".lnk");
        var link=shell.GetType().InvokeMember("CreateShortcut",BindingFlags.InvokeMethod,null,shell,new object[]{path});
        string place=Path.Combine(root,"current");
        string target=args=="--classroom"?"ClassEchoRoom.exe":"ClassEcho.exe";
        foreach(var kv in new Dictionary<string,string>{{"TargetPath",Path.Combine(place,target)},
            {"WorkingDirectory",place},{"Arguments",args},{"Description",title}}){
            link.GetType().InvokeMember(kv.Key,BindingFlags.SetProperty,null,link,new object[]{kv.Value});
        }
        link.GetType().InvokeMember("Save",BindingFlags.InvokeMethod,null,link,null);
    }
    void Install(){
        ShowProgress("正在准备",10,"检查安装包与本机空间");
        Directory.CreateDirectory(root);Plain(root);
        string current=Path.Combine(root,"current"),temp=Path.Combine(root,"incoming"),old=Path.Combine(root,"previous");
        using(var guard=File.Open(Path.Combine(root,"install.lock"),FileMode.OpenOrCreate,FileAccess.ReadWrite,FileShare.None)){
            if(!Directory.Exists(current) && Directory.Exists(old))Directory.Move(old,current);
            if(Directory.Exists(current)){
                Plain(current);
                if(!File.Exists(Path.Combine(current,".ce-install")))throw new ApplicationException("安装目录已被占用，请联系机房管理员。");
            }
            if(Process.GetProcessesByName("ClassEcho").Any(p=>{try{return p.MainModule.FileName.Equals(Path.Combine(current,"ClassEcho.exe"),StringComparison.OrdinalIgnoreCase);}catch{return false;}finally{p.Dispose();}}))
                throw new ApplicationException("请先退出正在运行的课声，再点重试。");
            Erase(temp);Erase(old);
            var checks=new Dictionary<string,string>(StringComparer.OrdinalIgnoreCase);
            using(var input=Assembly.GetExecutingAssembly().GetManifestResourceStream("Manifest"))
            using(var reader=new StreamReader(input,Encoding.UTF8)){
                string line;while((line=reader.ReadLine())!=null)checks.Add(line.Substring(65),line.Substring(0,64));
            }
            using(var zip=ZipFile.OpenRead(self)){
                long total=zip.Entries.Sum(e=>e.Length),done=0;
                if(new DriveInfo(Path.GetPathRoot(root)).AvailableFreeSpace<total+256L*1024*1024)
                    throw new ApplicationException("剩余空间不足。请至少预留 2 GB 后重试。");
                Directory.CreateDirectory(temp);
                File.WriteAllText(Path.Combine(temp,".ce-install"),"ClassEcho "+typeof(Setup).Assembly.GetName().Version.ToString(3));
                ClassEcho.WindowBudget.Install(temp);
                var buffer=new byte[262144];int count=0;
                foreach(var entry in zip.Entries){
                    string key=entry.FullName;
                    string destination=Path.GetFullPath(Path.Combine(temp,key));
                    if(!checks.ContainsKey(key) || key.Contains(":") ||
                       !destination.StartsWith(temp+"\\",StringComparison.OrdinalIgnoreCase))throw new InvalidDataException();
                    Directory.CreateDirectory(Path.GetDirectoryName(destination));
                    string group=key.StartsWith("Chromium/")?"课堂浏览器":key.StartsWith("engine/")?"转录引擎":"课声组件";
                    using(var source=entry.Open())using(var target=File.Open(destination,FileMode.CreateNew,FileAccess.Write,FileShare.None)){
                        int n;
                        while((n=source.Read(buffer,0,buffer.Length))>0){
                            target.Write(buffer,0,n);done+=n;
                            ShowProgress("正在安装"+group,20+(int)(760*done/total),
                                String.Format("{0:N0} / {1:N0} MiB   ·   {2} / {3} 个文件",done/1048576,total/1048576,count+1,zip.Entries.Count));
                        }
                    }
                    count++;
                }
            }
            int verified=0;
            foreach(var pair in checks){
                using(var input=File.OpenRead(Path.Combine(temp,pair.Key))){
                    if(Hex(input)!=pair.Value)throw new InvalidDataException();
                }
                ShowProgress("核验安装文件",780+175*(++verified)/checks.Count,verified+" / "+checks.Count+" 个文件");
            }
            string chromium=Path.Combine(temp,"Chromium");
            ShowProgress("配置课堂浏览器",962,"设置浏览器沙盒权限");
            using(var acl=Process.Start(new ProcessStartInfo(Path.Combine(Environment.SystemDirectory,"icacls.exe"),
                "\""+chromium+"\" /grant *S-1-15-2-2:(OI)(CI)(RX) *S-1-15-2-1:(OI)(CI)(RX)"){
                UseShellExecute=false,CreateNoWindow=true,WorkingDirectory=Environment.SystemDirectory})){
                acl.WaitForExit();if(acl.ExitCode!=0)throw new ApplicationException("浏览器沙盒配置失败，请联系机房管理员。");
            }
            if(Directory.Exists(current))Directory.Move(current,old);
            try{
                Directory.Move(temp,current);
                ShowProgress("创建快捷方式",982,"桌面与开始菜单");
                foreach(var id in new[]{Environment.SpecialFolder.DesktopDirectory,Environment.SpecialFolder.Programs}){
                    var dir=Environment.GetFolderPath(id);
                    Link(dir,"课声浏览器","--browser");
                    Link(dir,"课声课堂","--classroom");
                }
            }catch{
                if(Directory.Exists(current))Directory.Move(current,temp);
                if(Directory.Exists(old))Directory.Move(old,current);
                throw;
            }
            try{Erase(old);}catch(IOException){}catch(UnauthorizedAccessException){}
        }
    }
    [STAThread]
    public static void Main(){Application.EnableVisualStyles();Application.Run(new Setup());}
}
