using System;
using System.Net.WebSockets;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Collections.Generic;

namespace ClassEcho {
// Only the transport is simulated: run the original receiver and its timeout/one-use checks.
internal sealed class NearChannelProbe:WebSocket {
    readonly Queue<object> wire=new Queue<object>();
    readonly List<string> replies=new List<string>();
    public override WebSocketCloseStatus? CloseStatus {get{return null;}}
    public override string CloseStatusDescription {get{return null;}}
    public override string SubProtocol {get{return null;}}
    public override WebSocketState State {get{return WebSocketState.Open;}}
    public override void Abort(){}
    public override void Dispose(){}
    public override Task CloseAsync(WebSocketCloseStatus status,string why,CancellationToken token){return Task.FromResult(0);}
    public override Task CloseOutputAsync(WebSocketCloseStatus status,string why,CancellationToken token){return Task.FromResult(0);}
    public override Task SendAsync(ArraySegment<byte> bytes,WebSocketMessageType type,bool end,CancellationToken token){
        replies.Add(Encoding.ASCII.GetString(bytes.Array,bytes.Offset,bytes.Count));
        return Task.FromResult(0);
    }
    public override async Task<WebSocketReceiveResult> ReceiveAsync(ArraySegment<byte> dst,CancellationToken token){
        if(wire.Count==0)return new WebSocketReceiveResult(0,WebSocketMessageType.Close,true);
        var next=wire.Dequeue();
        if(next is int){
            await Task.Delay((int)next,token).ConfigureAwait(false);
            next=wire.Dequeue();
        }
        var data=next as byte[] ?? Encoding.ASCII.GetBytes((string)next);
        Buffer.BlockCopy(data,0,dst.Array,dst.Offset,data.Length);
        return new WebSocketReceiveResult(data.Length,next is byte[]?WebSocketMessageType.Binary:WebSocketMessageType.Text,true);
    }
    internal static void Run(){
        foreach(var mode in new[]{"valid","record","cloud","busy","no-key","no-down","lost","cancel","replay","odd","oversize"}){
            using(var server=new NearPhone())
            using(var link=new NearChannelProbe()){
                if(mode=="record" || mode=="cloud" || mode=="busy"){
                    var tap=server.Recording=new AssistantAudioTap(0,"synthetic",mode=="cloud",true);
                    System.Threading.Thread.Sleep(3);
                    tap.Block(new byte[320],0,320,10);
                    if(mode=="busy" && !tap.Begin((a,b,c)=>{}))throw new Exception("mic fixture");
                }
                link.wire.Enqueue(mode=="no-key"?"bad":server.Secret);
                if(mode!="no-down")link.wire.Enqueue("down");
                link.wire.Enqueue(mode=="lost"?850:270);
                link.wire.Enqueue("hold/1");
                if(mode=="replay")link.wire.Enqueue("hold/1");
                if(mode=="cancel")link.wire.Enqueue("cancel");
                link.wire.Enqueue(new byte[mode=="odd"?9101:mode=="oversize"?470000:9000]);
                var collect=typeof(NearPhone).GetMethod("Collect",BindingFlags.Instance|BindingFlags.NonPublic);
                try{
                    ((Task)collect.Invoke(server,new object[]{link})).GetAwaiter().GetResult();
                }catch(OperationCanceledException){if(mode!="lost")throw;}
                if(server.Take("bad")!=null)throw new Exception("wrong grant");
                var pcm=server.Take(server.Secret);
                if((mode=="valid" || mode=="record")!=(pcm!=null) || (pcm!=null)!=link.replies.Contains("received") ||
                    server.Take(server.Secret)!=null)throw new Exception(mode);
                if(mode=="record" && (!server.Recording.Block(new byte[320],0,320,20) ||
                    server.Holding || !server.Recording.Begin((a,b,c)=>{})))throw new Exception("record tail");
            }
        }
        Console.WriteLine("PASS direct media receiver: released once, wrong grant, no down, 750 ms loss, cancel, replay, odd or oversized");
    }
}
}
