// Synthetic DirectShow with a deliberately ambiguous name, never a physical device.
using System;
using System.IO;
using System.Linq;
using System.Threading;

class RoomMic {
    static int Main(string[] args){
        if(args.Contains("-list_devices")){
            foreach(string suffix in File.Exists("reverse")?new[]{"b","a"}:new[]{"a","b"}){
                Console.Error.WriteLine("\"USB microphone\" (audio)");
                Console.Error.WriteLine("Alternative name \"@device_"+suffix+"\"");
            }
            return 0;
        }
        if(!args.Contains("pipe:1") || !args.Contains("-nostdin"))return 11;
        string port=args.Single(x=>x.StartsWith("audio="));
        bool b=port=="audio=@device_b";
        if(!b && port!="audio=@device_a")return 23;
        File.AppendAllText("opened",b?"B":"A");
        if(File.Exists("busy"))return 24;
        var bytes=new byte[128000];
        if(b)File.ReadAllBytes("phrase.pcm").CopyTo(bytes,32000);
        using(var stream=Console.OpenStandardOutput()){
            for(int i=0;i<bytes.Length;i+=3200){
                stream.Write(bytes,i,3200);stream.Flush();Thread.Sleep(100);
            }
        }
        return 0;
    }
}
