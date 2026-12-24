using System;
using System.IO;
using System.Linq;
using System.Threading;
class AdaptiveMic {
    static int Main(string[] args){
        if(args.Contains("-list_devices")){
            if(File.Exists("absent"))return 1;
            Console.Error.WriteLine("\"Class Mic\" (audio)");
            Console.Error.WriteLine("Alternative name \"@device_room\"");
            if(File.Exists("multiple")){
                Console.Error.WriteLine("\"Class Mic\" (audio)");
                Console.Error.WriteLine("Alternative name \"@device_other\"");
            }
            return 1;
        }
        if(!args.Contains("audio=@device_room") || !args.Contains("pipe:1"))return 23;
        File.AppendAllText("opens","A");
        if(File.Exists("busy"))return 3;
        using(var output=Console.OpenStandardOutput()){
            var block=Enumerable.Repeat((byte)12,3200).ToArray();
            for(int i=0;i<1200;i++){
                output.Write(block,0,block.Length);output.Flush();
                if(File.Exists("unplug"))return 1;
                Thread.Sleep(25);
            }
        }
        return 0;
    }
}
