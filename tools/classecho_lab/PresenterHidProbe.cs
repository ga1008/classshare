using System;
using System.Linq;
using System.IO;
using Edge = ClassEcho.PresenterClicks.Result;
using System.Reflection;
using ClassEcho;

internal static class PresenterHidProbe
{
    const string Product = "3151:3020";

    static void Check(bool ok, string message)
    {
        if (!ok) throw new InvalidOperationException(message);
    }

    static void ClickTests()
    {
        // Each run starts at a different tick with a new input owner. This
        // exercises the actual transition logic without opening a window or
        // requesting a single input message from Windows.
        for (int i = 0; i < 50; ++i)
        {
            ushort key = (ushort)(i % 2 == 0 ? 0xE9 : 0xEA);
            ushort other = (ushort)(key == 0xE9 ? 0xEA : 0xE9);
            var edges = new PresenterClicks(key);
            long t = i * 23768L;
            Check(edges.Edge(0,t)==Edge.Ignore, "unpaired up");
            Check(edges.Edge(key,t)==Edge.Ignore && edges.Edge(key,t+20)==Edge.Ignore &&
                  edges.Edge(0,t+30)==Edge.Click, "minimum tap or duplicate down");
            Check(edges.Edge(0,t+34)==Edge.Ignore, "duplicate up");
            Check(edges.Edge(key,t+529)==Edge.Ignore && edges.Edge(0,t+612)==Edge.Ignore, "burst tap");
            Check(edges.Edge(key,t+1112)==Edge.Ignore && edges.Edge(0,t+1762)==Edge.Click, "second tap");
            Check(edges.Edge(key,t+2300)==Edge.Ignore && edges.Edge(0,t+2329)==Edge.Cancel, "too short");
            Check(edges.Edge(key,t+3000)==Edge.Ignore && edges.Edge(0,t+3651)==Edge.Cancel, "too long");
            Check(edges.Edge(key,t+4300)==Edge.Ignore && edges.Expire(t+4950)==Edge.Ignore &&
                  edges.Expire(t+4951)==Edge.Cancel && edges.Edge(0,t+5000)==Edge.Ignore, "lost release");
            Check(edges.Edge(key,t+5600)==Edge.Ignore && edges.Edge(other,t+5700)==Edge.Cancel &&
                  edges.Edge(0,t+5750)==Edge.Ignore, "wrong key layer");
            Check(edges.Edge(key,t+6400)==Edge.Ignore && edges.Edge(0xFFFF,t+6500)==Edge.Cancel &&
                  edges.Edge(key,t+6600)==Edge.Ignore && edges.Edge(0,t+6700)==Edge.Ignore, "unknown set");
            Check(edges.Edge(key,t+7300)==Edge.Ignore && edges.Edge(0,t+7299)==Edge.Cancel &&
                  edges.Edge(0,t+7500)==Edge.Ignore, "message reversal");
            Check(edges.Edge(key,t+8100)==Edge.Ignore, "new gesture after cancellation");
            edges.Reset();
            Check(edges.Edge(0,t+8200)==Edge.Ignore, "old window release");
            Check(edges.Edge(key,t+9100)==Edge.Ignore && edges.Edge(0,t+9200)==Edge.Click, "recovery");
            long now = (1L << 32) + i;
            Check(PresenterRemote.EventTime(now,unchecked((uint)(now-80)),now-81)==now-80, "tick wrap");
            Check(PresenterRemote.EventTime(now,unchecked((uint)(now-80)),now-80)<0, "pre-arm input");
            Check(PresenterRemote.EventTime(now,unchecked((uint)(now-251)),now-500)<0, "stale frame");
            Check(PresenterRemote.EventTime(now,unchecked((uint)(now+1)),now-500)<0, "future frame");
        }
        var office = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
        Check(PresenterRemote.SlideImage(Path.Combine(office,@"Microsoft Office\root\Office16\POWERPNT.EXE")),
              "known Office layout");
        foreach (var path in new[] { null, "", "POWERPNT.EXE", @"C:\Temp\POWERPNT.EXE",
                Path.Combine(office,@"Microsoft Office\root\Office16\POWERPNT.EXE.bak"),
                Path.Combine(office,@"Microsoft Office\root\Office16\..\Downloads\POWERPNT.EXE"),
                Path.Combine(office,@"Microsoft Office\root\Office16\WINWORD.EXE") })
            Check(!PresenterRemote.SlideImage(path), "unexpected foreground image");
        Check(PresenterRemote.Open(IntPtr.Zero,IntPtr.Zero,null,IntPtr.Zero,0,null,null,null)==null,
              "unbound session armed");
        Console.WriteLine("PASS 50 synthetic media gesture suites, gap, cancel, reset, message age and Office path");
    }

    static int Main()
    {
        try
        {
            ClickTests();
            var devices = PresenterDevices.Scan();
            Check(devices != null, "Raw Input enumeration failed");
            var keys = devices.Where(d => d.Value == Product).Select(d => d.Key).ToArray();
            if (keys.Length != 1)
            {
                foreach (var key in keys)
                    Check(PresenterMedia.Find(key, Product) == IntPtr.Zero, "ambiguous pairing accepted");
                Console.WriteLine("SKIP " + Product + (keys.Length == 0
                    ? " receiver not detected" : " multiple receivers, ambiguous pairing rejected"));
                return 0;
            }
            var keyboard = keys[0];
            var media = PresenterMedia.Find(keyboard, Product);
            Check(media != IntPtr.Zero && media != keyboard &&
                PresenterDevices.Product(PresenterDevices.PathOf(media)) == Product, "pairing failed");

            // Exercise the real decoder directly. No window, listener or key injection.
            var field = typeof(PresenterMedia).GetField("bound", BindingFlags.Static | BindingFlags.NonPublic);
            var decoder = field.GetValue(null);
            var method = decoder.GetType().GetMethod("Decode", BindingFlags.Instance | BindingFlags.NonPublic);
            Func<byte[], ushort> decode = data => (ushort)method.Invoke(decoder, new object[] { data });
            Check(decode(new byte[] { 3, 0xE9, 0 }) == 0xE9, "volume up");
            Check(decode(new byte[] { 3, 0xEA, 0 }) == 0xEA, "volume down");
            Check(decode(new byte[] { 3, 0, 0 }) == 0, "release");
            Check(decode(new byte[] { 3, 0xE2, 0 }) == 0xFFFF, "mute accepted");
            Check(decode(new byte[] { 3, 255, 255 }) == 0xFFFF, "unknown usage accepted");
            Check(decode(new byte[] { 3, 0xE9 }) == 0xFFFF, "short report accepted");
            Check(decode(new byte[] { 0, 0, 0 }) == 0xFFFF, "wrong report ID accepted");
            PresenterMedia.Read(IntPtr.Zero, IntPtr.Zero, media, value => Check(false, "inactive read"));
            Check(PresenterMedia.Find(keyboard, Product) == media && field.GetValue(null) == decoder, "cache");
            Check(PresenterMedia.Find(media, Product) == IntPtr.Zero && field.GetValue(null) == null,
                "wrong endpoint retained");
            Check(PresenterMedia.Find(keyboard, "0000:0000") == IntPtr.Zero, "wrong product accepted");
            Check(PresenterMedia.Find(keyboard, Product) == media, "rebind failed");
            var channel = PresenterMedia.Channel.Pair(keyboard,Product,media);
            Check(channel!=null && channel.Present(), "remote pairing");
            Check(PresenterMedia.Channel.Pair(keyboard,Product,keyboard)==null &&
                  PresenterMedia.Channel.Pair(media,Product,media)==null &&
                  PresenterMedia.Channel.Pair(keyboard,"0000:0000",media)==null, "remote pair mismatch");
            PresenterMedia.Find(IntPtr.Zero,null);
            Check(channel.Present(), "status scan stole the paired decoder");
            PresenterMedia.Stop(IntPtr.Zero);
            Check(field.GetValue(null) == null, "descriptor retained after stop");
            Console.WriteLine("PASS " + Product + " pairing, synthetic volume +/- and release, filtering, rebind, stop");
            return 0;
        }
        catch (Exception error)
        {
            Console.Error.WriteLine("FAIL " + Product + " " + error.Message);
            return 1;
        }
    }
}
