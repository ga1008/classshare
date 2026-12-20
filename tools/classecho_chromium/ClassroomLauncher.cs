using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

// Separate shortcut target so the two launcher pins have distinct shell identities.
internal static class ClassroomLauncher {
    [STAThread] public static int Main(){
        string folder=AppDomain.CurrentDomain.BaseDirectory;
        try{
            using(var child=Process.Start(new ProcessStartInfo(Path.Combine(folder,"ClassEcho.exe"),"--classroom"){
                UseShellExecute=false,WorkingDirectory=folder}))return child==null?1:0;
        }catch(Exception){
            MessageBox.Show("请重新运行课声安装包修复。","课声课堂");
            return 1;
        }
    }
}
