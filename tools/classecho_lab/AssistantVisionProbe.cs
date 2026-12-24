using System;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Imaging;
using System.IO;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Media.Imaging;

namespace ClassEcho
{
internal static class AssistantVisionProbe {
    static readonly CancellationToken none=CancellationToken.None;
    static void Check(bool ok,string what){if(!ok)throw new Exception(what);}
    static void Denied(Task action,string why){
        try{action.GetAwaiter().GetResult();}
        catch(InvalidOperationException e){
            if(e.Message.Contains(why) && !e.Message.Contains(Environment.CurrentDirectory))return;
            throw;
        }
        throw new Exception("accepted "+why);
    }
    static void Cancelled(Task action){
        try{action.GetAwaiter().GetResult();}catch(OperationCanceledException){return;}
        throw new Exception("ignored cancellation");
    }
    static string Read(BitmapSource image,Int32Rect crop,Int32Rect? mask){
        var time=Stopwatch.StartNew();
        string text=AssistantVision.ReadAsync(image,crop,mask,none).GetAwaiter().GetResult();
        Console.WriteLine("ocr_ms="+time.ElapsedMilliseconds+" text="+text.Replace("\n"," / "));
        return text.Replace(" ","");
    }
    [STAThread]
    static int Main(){
        Console.OutputEncoding=new UTF8Encoding(false);
        try{
            Test();
            Console.WriteLine("OK");
            return 0;
        }catch(Exception e){Console.WriteLine(e);return 1;}
    }
    static void Test(){
        using(var process=Process.GetCurrentProcess()){
            long cpus=process.ProcessorAffinity.ToInt64();
            process.ProcessorAffinity=new IntPtr(cpus & -cpus);
        }
        Check(!PresenterRemote.SlideImage(typeof(AssistantVisionProbe).Assembly.Location),"untrusted process");
        string path=Path.GetFullPath("slide.png");
        using(var bmp=new Bitmap(1280,720)){
            using(var g=Graphics.FromImage(bmp))
            using(var font=new Font("Microsoft YaHei",58)){
                g.Clear(Color.White);
                g.DrawString("课堂教学 2026",font,Brushes.Black,100,60);
                g.DrawString("秘密 98765",font,Brushes.Black,100,460);
            }
            bmp.Save(path,ImageFormat.Png);
        }
        var image=AssistantVision.LoadAsync(path,none).GetAwaiter().GetResult();
        Check(image.IsFrozen && image.PixelWidth==1280 && image.PixelHeight==720,"preview");
        File.Delete(path);
        Check(!(image is BitmapFrame) && !(image is BitmapImage),"preview retains file metadata");
        var full=Read(image,Int32Rect.Empty,null);
        Check(full.Contains("课堂") && full.Contains("98765"),"simplified Chinese");
        var hidden=Read(image,new Int32Rect(36,26,1000,600),new Int32Rect(0,440,1200,260));
        Check(hidden.Contains("课堂") && !hidden.Contains("秘密") && !hidden.Contains("98765"),"redaction");
        var safeJpeg=Convert.FromBase64String(AssistantVision.MaskedJpeg(image,new Int32Rect(36,26,1000,600),
            new Int32Rect(0,440,1200,260)));
        using(var input=new MemoryStream(safeJpeg)){
            var safe=AssistantVision.DecodeImage(input,false,none);
            var result=Read(safe,Int32Rect.Empty,null);
            Check(safeJpeg.Length<=262144 && safe.PixelWidth==1000 && safe.PixelHeight==600 && result.Contains("课堂") &&
                !result.Contains("98765") && !result.Contains("秘密"),"unsafe preview jpeg");
        }
        Console.WriteLine("PASS cropped & masked outbound JPEG; bytes="+safeJpeg.Length);
        var crop=Read(image,new Int32Rect(0,0,1000,230),null);
        Check(crop.Contains("课堂") && !crop.Contains("98765"),"crop");
        var empty=Int32Rect.Empty;
        Denied(AssistantVision.ReadAsync(image,new Int32Rect(2,10,1280,100),null,none),"框选");
        Denied(AssistantVision.ReadAsync(image,empty,new Int32Rect(0,0,1280,721),none),"遮挡");
        Denied(AssistantVision.ReadAsync(image,empty,empty,none),"遮挡");
        Denied(AssistantVision.ReadAsync(image,empty,new Int32Rect(0,0,1280,720),none),"不清晰");
        Denied(AssistantVision.ReadAsync(image,new Int32Rect(0,210,1280,100),null,none),"不清晰");
        Denied(AssistantVision.CaptureAsync(null,none),"放映窗口");
        var cancelled=new CancellationToken(true);
        Cancelled(AssistantVision.ReadAsync(image,empty,null,cancelled));
        Cancelled(AssistantVision.LoadAsync(path,cancelled));
        Cancelled(AssistantVision.CaptureAsync(null,cancelled));
        Denied(AssistantVision.LoadAsync(@"\\server.invalid\share\slide.png",none),"本机");
        Denied(AssistantVision.LoadAsync("slide.png",none),"本机");
        Denied(AssistantVision.LoadAsync(path+":name.png",none),"本机");
        Denied(AssistantVision.LoadAsync(path+".webp",none),"本机");
        File.WriteAllText(path,"broken image");
        Denied(AssistantVision.LoadAsync(path,none),"PNG");
        using(var stream=new FileStream(path,FileMode.Create))stream.SetLength(8*1024*1024+1);
        Denied(AssistantVision.LoadAsync(path,none),"8 MB");
        File.Delete(path);
        using(var bmp=new Bitmap(4097,128))bmp.Save(path,ImageFormat.Png);
        Denied(AssistantVision.LoadAsync(path,none),"4K");
        File.Delete(path);
        using(var bmp=new Bitmap(512,128)){
            for(int x=0;x<bmp.Width;x++)for(int y=0;y<bmp.Height;y++)
                bmp.SetPixel(x,y,(y&1)==0?Color.FromArgb(0,0,0,0):Color.FromArgb(0,255,255,255));
            bmp.Save(path,ImageFormat.Png);
        }
        var hiddenLayer=AssistantVision.LoadAsync(path,none).GetAwaiter().GetResult();
        File.Delete(path);
        Denied(AssistantVision.ReadAsync(hiddenLayer,empty,null,none),"不清晰");
        Console.WriteLine("OK: no hidden alpha, invalid crop/mask, cancellation, damaged/oversize image, local-only files");

        long baseline=Process.GetCurrentProcess().PrivateMemorySize64;
        string jpg=Path.GetFullPath("4k.jpg");
        using(var bmp=new Bitmap(3840,2160)){
            using(var g=Graphics.FromImage(bmp))
            using(var font=new Font("Microsoft YaHei",168)){
                g.Clear(Color.White);
                g.DrawString("课堂教学 2026",font,Brushes.Black,150,250);
            }
            bmp.Save(jpg,ImageFormat.Jpeg);
        }
        var loaded=AssistantVision.LoadAsync(jpg,none).GetAwaiter().GetResult();
        File.Delete(jpg);
        Check(loaded.PixelWidth==1280 && loaded.PixelHeight==720,"4K JPEG downsample");
        Check(Read(loaded,empty,null).Contains("课堂"),"4K OCR");
        var elapsed=new long[24];
        for(int i=0;i<elapsed.Length;i++){
            var watch=Stopwatch.StartNew();
            var text=AssistantVision.ReadAsync(image,empty,null,none).GetAwaiter().GetResult();
            elapsed[i]=watch.ElapsedMilliseconds;
            Check(text.Replace(" ","")==full,"unstable OCR");
        }
        Array.Sort(elapsed);
        GC.Collect();
        GC.WaitForPendingFinalizers();
        GC.Collect();
        long delta=Process.GetCurrentProcess().PrivateMemorySize64-baseline;
        Console.WriteLine("1 CPU, 24 OCR P50/P95/max (ms)="+elapsed[11]+"/"+elapsed[22]+"/"+elapsed[23]+
                          " retained_private_delta_KiB="+delta/1024);
        Check(delta<64L*1024*1024,"unexpected retained memory");
    }
}
}
