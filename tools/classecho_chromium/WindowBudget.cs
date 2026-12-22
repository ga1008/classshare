using System;
using System.IO;
using System.Runtime.InteropServices;

namespace ClassEcho {
internal static class WindowBudget {
    // Reserve 20% of physical RAM. Include DOM, renderer, raster and media buffers.
    internal const int PerWindowMiB=384;
    [StructLayout(LayoutKind.Sequential)]
    struct MemoryStatus {
        public uint Length,Load;
        public ulong Physical,Free,PageFile,FreePageFile,Virtual,FreeVirtual,Extended;
    }
    [DllImport("kernel32.dll")] static extern bool GlobalMemoryStatusEx(ref MemoryStatus data);
    internal static int ForMiB(ulong mib){
        return (int)Math.Min((ulong)Int32.MaxValue,Math.Max(5UL,(mib/5*4+mib%5*4/5)/PerWindowMiB));
    }
    internal static int Detect(){
        var info=new MemoryStatus{Length=(uint)Marshal.SizeOf(typeof(MemoryStatus))};
        return GlobalMemoryStatusEx(ref info)?ForMiB(info.Physical>>20):5;
    }
    internal static void Install(string directory){
        File.WriteAllText(Path.Combine(directory,"window-budget"),Detect().ToString(System.Globalization.CultureInfo.InvariantCulture));
    }
    internal static int Initial(string directory,int ceiling){
        try{
            int n;
            if(Int32.TryParse(File.ReadAllText(Path.Combine(directory,"window-budget")),out n) && n>=5)return Math.Min(ceiling,n);
        }catch(IOException){}catch(UnauthorizedAccessException){}
        return ceiling;
    }
}
}
