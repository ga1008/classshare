// Isolated process double: no sound device, no actual FFmpeg invocation.
using System;
using System.IO;
using System.Linq;
using System.Threading;

class PhaseCMic
{
    static int Main(string[] args)
    {
        if(args.Contains("-list_devices")) {
            Console.Error.WriteLine("\"合成输入\" (audio)");
            return 0;
        }
        if(!args.Contains("pipe:1") || !args.Contains("s16le") || !args.Contains("16000") ||
           !args.Contains("-vn") || !args.Contains("-nostdin"))return 42;
        var data=File.ReadAllBytes("fixture.pcm");
        using(var stream=Console.OpenStandardOutput()) {
            if(args.Contains("-t")){stream.Write(data,0,64000);return 0;}
            if(args.Contains("audio=disconnect")){stream.Write(data,0,32000);return 3;}
            int pos=0;
            for(int i=0;i<1400;i++) {
                int n=Math.Min(3200,data.Length-pos);
                stream.Write(data,pos,n);
                pos=(pos+n)%data.Length;
                stream.Flush();
                Thread.Sleep(25);
            }
        }
        return 0;
    }
}
