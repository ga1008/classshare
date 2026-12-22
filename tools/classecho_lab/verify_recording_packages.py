"""Compare two trusted local builds and run the shipped recognizer without opening a classroom."""
import argparse
import hashlib
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import zipfile

from _paths import report_path

PROBE = r"""
using System;
using System.IO;
using System.Reflection;
using System.Threading;
using System.Threading.Tasks;

class Check {
    static int Main(string[] args) {
        try { Test(args);return 0; }
        catch(Exception error) {
            for(Exception ex=error;ex!=null;ex=ex.InnerException){
                Console.Error.WriteLine(ex.GetType().FullName+" hr="+ex.HResult.ToString("X"));
                try{Console.Error.WriteLine(ex.Message);Console.Error.WriteLine(ex.StackTrace);}catch(Exception){}
            }
            return 1;
        }
    }
    static void Test(string[] args) {
        var asm=Assembly.LoadFrom("ClassEcho.exe");
        const BindingFlags flags=BindingFlags.NonPublic|BindingFlags.Instance;
        var release=asm.GetName().Version;
        var version=release.ToString();
        if((version!="1.20.0.0" && version!="1.21.0.0" && version!="1.21.1.0" && version!="1.21.2.0" && version!="1.22.0.0" && version!="1.23.0.0" && version!="1.24.0.0" && version!="1.25.0.0" && version!="1.26.0.0" && version!="1.26.1.0" && version!="1.26.2.0" && version!="1.27.0.0" && version!="1.28.0.0" && version!="1.29.0.0") ||
           asm.EntryPoint.DeclaringType.FullName!="ClassEcho."+args[0]) throw new InvalidDataException();
        bool teacher=args[0]=="EchoApp";
        if(teacher!=(asm.GetType("ClassEcho.StudyBrowser")==null)) throw new InvalidDataException();
        foreach(string name in new[]{"AssistantDesk","AssistantCall","AssistantCallInput","AssistantAudioTap","AssistantContext"})
            asm.GetType("ClassEcho."+name,true);
        if(version!="1.20.0.0")foreach(string name in new[]{"DrawTeacherWindow","DrawChannel","DrawStudentCard"})
            asm.GetType("ClassEcho."+name,true);
        if(version=="1.21.1.0" || version=="1.21.2.0" || version=="1.22.0.0" || version=="1.23.0.0")foreach(string name in new[]{"PresenterDevices","PresenterDialog"})
            asm.GetType("ClassEcho."+name,true);
        if(version=="1.21.2.0" || version=="1.22.0.0" || version=="1.23.0.0")foreach(string name in new[]{"PresenterBinding","PresenterMedia"})
            asm.GetType("ClassEcho."+name,true);
        if(release.Minor>=26)foreach(string name in new[]{"ClassroomMaterials","MaterialWindow","ClassroomScreen","ScreenTake"})
            asm.GetType("ClassEcho."+name,true);
        if(release.Minor>=25){
            foreach(string name in new[]{"LocalPersistence","RememberedAccount","AssistantFolderReader","AssistantFolderIndex"})
                asm.GetType("ClassEcho."+name,true);
            if(asm.GetType("ClassEcho.ClassroomWindow",true).GetMethod("StartInstant",flags)==null)
                throw new InvalidDataException("Missing instant classroom");
        }
        if(release.Minor>=24)
            foreach(string name in new[]{"AssistantKeys","AssistantKeySettings","AssistantOptionsPanel","AssistantTrial",
                "AssistantSynthesis","NeuralVoice","AssistantPreferences","ClassroomTransient"})
                asm.GetType("ClassEcho."+name,true);
        if(release.Minor>=22){
            foreach(string name in new[]{"PresenterRemote","AssistantSpeaker","AssistantPhrase"})
                asm.GetType("ClassEcho."+name,true);
            if(asm.GetType("ClassEcho.AssistantContext",true).GetMethod("AskActive",flags)==null)
                throw new InvalidDataException("Missing active command interpreter");
        }
        if(release.Minor>=23){
            foreach(string name in new[]{"AssistantInsights","AssistantVision","AssistantExercise"})
                asm.GetType("ClassEcho."+name,true);
            foreach(string method in new[]{"OpenVisual","VisualReview","LoadInsights","ShowTodos","PrepareCheck"})
                if(asm.GetType("ClassEcho.AssistantDesk",true).GetMethod(method,flags)==null)
                    throw new InvalidDataException("Missing teacher function "+method);
        }
        if(release.Minor>=27){
            foreach(string method in new[]{"StopForClass","StopEntry","PilotActions","PresentRun"})
                if(asm.GetType("ClassEcho.ClassroomWindow",true).GetMethod(method,flags)==null)
                    throw new InvalidDataException("Missing pilot control "+method);
        }
        if(release>=new Version(1,26,1,0) || args.Length>3){
            // Exercise the shipped parser even on a headless build host. The optional
            // hardware pass only lists inputs. Never capture PCM or log device names.
            var capture=asm.GetType("ClassEcho.Capture",true);
            const BindingFlags methods=BindingFlags.Static|BindingFlags.NonPublic;
            var sample="[in#0 @ 000001ac23224340] \"Built-in\" (audio)\r\n"+
                       "[in#0 @ 000001ac23224340]   Alternative name \"@device_cm_audio_1\"\r\n"+
                       "[dshow @ 000000a] \"USB\" (audio)\r\n"+
                       "[dshow @ 000000a] Alternative name \"@device_cm_audio_2\"\r\n";
            var parsed=capture.GetMethod("ParseClassroomMics",methods).Invoke(null,new object[]{sample});
            var items=parsed.GetType().GetField("Items",flags);
            if(((Array)items.GetValue(parsed)).Length!=2)
                throw new InvalidDataException("FFmpeg input prefix regression");
            if(args.Length>3 && args[3]=="--require-microphone"){
                var task=(Task)capture.GetMethod("ClassroomMics",methods).Invoke(null,new object[]{CancellationToken.None});
                task.GetAwaiter().GetResult();
                var list=task.GetType().GetProperty("Result").GetValue(task,null);
                int count=((Array)items.GetValue(list)).Length;
                if(count==0)throw new InvalidDataException("No usable microphone in the packaged client");
                Console.WriteLine("PASS {0} DShow input devices={1} (enumeration only)",args[0],count);
            }
        }
        var t=asm.GetType("ClassEcho.ClassroomRecognizer",true);
        var ctor=t.GetConstructor(flags,null,new Type[]{typeof(string),typeof(string),typeof(string),typeof(string)},null);
        using(var model=(IDisposable)ctor.Invoke(new object[]{"small",null,null,null})){
            var recognize=t.GetMethod("Recognize",flags);
            byte[] input=File.ReadAllBytes(args[1]);
            if(input.Length>256000 || input.Length<32)throw new InvalidDataException();
            bool stress=args[2]=="stress";
            var sizes=new[]{153600,input.Length,479680};
            int pid=0;
            for(int i=0;i<(stress?60:2);i++){
                byte[] sample=input;
                if(stress) {
                    sample=new byte[sizes[i%sizes.Length]];
                    for(int j=0;j<sample.Length;j+=input.Length)
                        Buffer.BlockCopy(input,0,sample,j,Math.Min(input.Length,sample.Length-j));
                }
                var call=(Task<string>)recognize.Invoke(model,new object[]{ sample,CancellationToken.None });
                var words=call.GetAwaiter().GetResult();
                if(String.IsNullOrWhiteSpace(words)) throw new InvalidDataException("No transcript");
                if(stress){
                    var clear=(Task<string>)recognize.Invoke(model,new object[]{new byte[2],CancellationToken.None});
                    if(!String.IsNullOrEmpty(clear.GetAwaiter().GetResult())) throw new InvalidDataException("Unexpected text");
                    var worker=(System.Diagnostics.Process)t.GetField("worker",flags).GetValue(model);
                    if(i!=0 && pid!=worker.Id)throw new InvalidDataException("Unexpected worker restart");
                    pid=worker.Id;
                    worker.Refresh();
                    Console.WriteLine("{0} pass={1} bytes={2} private={3} rss={4}",
                        args[0],i+1,sample.Length,worker.PrivateMemorySize64,worker.WorkingSet64);
                    Array.Clear(sample,0,sample.Length);
                }else Console.WriteLine(args[0]+" #"+i+" text length="+words.Length);
            }
        }
    }
}
"""


def voice_probe(root, entrypoint):
    command = [root/"ClassEcho.exe","--assistant-voice-worker"]
    env = dict(os.environ, TEMP=str(root), TMP=str(root), CLASSECHO_HOME=str(root/"private"),
               CLASSECHO_VOICE_CHILD="1")
    durations = []
    for speaker in (0,1):
        response = subprocess.run(command, input=struct.pack("<BBHBH",speaker,0,10,1,15),
                                  cwd=root, env=env, capture_output=True, check=True,
                                  creationflags=subprocess.CREATE_NO_WINDOW, timeout=45)
        data = response.stdout
        if data[:4] != struct.pack("<I",16000):
            raise ValueError("Bad sample rate")
        data = data[4:]
        for language in ("zh","en"):
            count, = struct.unpack_from("<I",data)
            chunk = data[4:4+count]
            if count % 2 or not 6400 < count <= 9*32000 or len(chunk)!=count or not any(chunk):
                raise ValueError((speaker,language,"Missing voice"))
            durations.append(round(count/32000,2))
            data = data[4+count:]
        if data:
            raise ValueError("Unexpected speech payload")
    print("PASS",entrypoint,"real voice worker, jade and pine, zh/en seconds",durations)


def check(pkg, entrypoint, speech, stress=False, require_microphone=False):
    manifest=dict(row.split(" ",1)[::-1] for row in pkg.with_suffix(".files.txt").read_text("utf8").splitlines())
    with pkg.open("rb") as src:
        if hashlib.file_digest(src,"sha256").hexdigest()!=pkg.with_suffix(".sha256").read_text("ascii").split()[0]:
            raise ValueError("Package digest failed")
    # Assembly.LoadFrom rejects files in some sync roots (0x80131515).
    # Use the local disposable extraction path, matching a real installation.
    temp=Path(os.environ["LOCALAPPDATA"])/"Temp"
    with tempfile.TemporaryDirectory(dir=temp,prefix="ce-assembly-") as tmp, zipfile.ZipFile(pkg) as z:
        root=Path(tmp)
        if len(z.infolist())!=len(manifest) or set(z.namelist())!=manifest.keys():
            raise ValueError("Inventory mismatch")
        if ("Chromium/msedgewebview2.exe" in manifest)!=(entrypoint=="StudyBrowser"):
            raise ValueError("Wrong edition")
        for name,digest in manifest.items():
            with z.open(name) as src:
                if hashlib.file_digest(src,"sha256").hexdigest()!=digest:
                    raise ValueError(name)
            if ((require_microphone and name == "ffmpeg.exe") or
                    name.startswith(("engine/", "models/small/", "voice/")) or
                    ("/" not in name and (name.endswith(".dll") or name=="ClassEcho.exe"))):
                if not (root/name).resolve().is_relative_to(root):
                    raise ValueError(name)
                z.extract(name,root)
        app=z.read("ClassEcho.exe")
        for release in ("1.21.0", "1.21.1", "1.21.2", "1.22.0", "1.23.0", "1.24.0","1.25.0","1.26.0","1.26.1","1.26.2","1.27.0","1.28.0","1.29.0"):
            if release in pkg.name:
                guide = z.read("新手指引.md").decode("utf8")
                if (release + ".0").encode("utf-16le") not in app or "课堂抽答" not in guide:
                    raise ValueError(f"Expected {release} draw edition")
                if release in ("1.28.0","1.29.0") and entrypoint == "StudyBrowser":
                    if not all(word in guide for word in ("新标签页", "书写板", "网页助手", "附当前画面")):
                        raise ValueError("Missing multi-tab guidance")
                    for required in ("PageReader", "browser/analyze", "Page.reload", "browser_ai"):
                        if required.encode("utf-16le") not in app:
                            raise ValueError("Missing browser feature: " + required)
                    if release == "1.29.0":
                        if "自由浮窗" not in guide or not all(marker in app for marker in (
                                b"LinkRouting", b"ce-material", b"GlobalMemoryStatusEx", b"ActivateShortcut")):
                            raise ValueError("Missing floating windows or single-instance recovery")
                    if b"BrowserTrial" in app:
                        raise ValueError("Desktop fixture in production build")
                if release in ("1.27.0","1.28.0","1.29.0") and not all(word in guide for word in ("确认停用", "平台尚未确认", "本场助教已停用")):
                    raise ValueError("Missing pilot shutdown guidance")
                if release in ("1.24.0","1.25.0","1.26.0","1.26.1","1.26.2","1.27.0","1.28.0","1.29.0"):
                    required = ["AI 助手快捷键","更改","F1","试音","测试 AI 助手","本机播报","学情","看课件","带到复核","不上传"]
                    if release in ("1.26.0","1.26.1","1.26.2","1.27.0","1.28.0","1.29.0"):
                        required += ["课堂资料","快录","导出录屏","实时转录"]
                    if release in ("1.25.0","1.26.0","1.26.1","1.26.2","1.27.0","1.28.0","1.29.0"):
                        required += ["临时课堂","记住用户","资料文件夹","上传至此","实录与纪要","补传"]
                    for doc in (guide,z.read("使用说明.md").decode("utf8")):
                        if "确认绑定" in doc or any(label not in doc for label in required):
                            raise ValueError("Missing assistant instructions")
                    if not any(path.startswith("voice/") for path in manifest):
                        raise ValueError("Missing bilingual voices")
                if release in ("1.21.1", "1.21.2", "1.22.0", "1.23.0"):
                    required = ["翻页笔"]
                    if release in ("1.21.2", "1.22.0", "1.23.0"):
                        required += ["绑定按键", "确认绑定", "系统音量", "模拟"]
                    if release in ("1.22.0", "1.23.0"):
                        required += ["翻页笔呼叫", "本机播报", "核对抽答", "不自动抽取"]
                    if release == "1.23.0":
                        required += ["学情", "看课件", "带到复核", "检验题", "不上传"]
                    for doc in (guide, z.read("使用说明.md").decode("utf8")):
                        if any(label not in doc for label in required):
                            raise ValueError("Missing presenter instructions")
        if "https://guardianangel.net.cn".encode("utf-16le") not in app or "127.0.0.1:17436".encode("utf-16le") in app:
            raise ValueError("Bad platform URL")
        (root/"Check.cs").write_text(PROBE,encoding="utf8")
        csc=Path(os.environ["WINDIR"])/"Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        subprocess.run([csc,"/nologo","/platform:x64","Check.cs"],check=True,cwd=root)
        subprocess.run([root/"Check.exe",entrypoint,speech,"stress" if stress else "short",
                        *(["--require-microphone"] if require_microphone else [])],
                       check=True,cwd=root,timeout=420 if stress else 150,
                       env=dict(os.environ,TEMP=tmp,TMP=tmp,CLASSECHO_HOME=str(root/"home")))
        if "1.24.0" in pkg.name or "1.25.0" in pkg.name or "1.26.0" in pkg.name or "1.26.1" in pkg.name or "1.26.2" in pkg.name or "1.27.0" in pkg.name or "1.28.0" in pkg.name or "1.29.0" in pkg.name:
            voice_probe(root,entrypoint)
        print("PASS",entrypoint,len(manifest))
    return manifest


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("station",type=Path)
    parser.add_argument("teacher",type=Path)
    parser.add_argument("speech",type=Path)
    parser.add_argument("--stress",action="store_true",help="Run 60 variable-length clips per edition and trace worker memory")
    parser.add_argument("--require-microphone", action="store_true",
                        help="Require a usable local DirectShow input in both packages (list only, no recording)")
    args=parser.parse_args()
    fixture=report_path(args.speech)
    station=check(args.station,"StudyBrowser",fixture,args.stress,args.require_microphone)
    teacher=check(args.teacher,"EchoApp",fixture,args.stress,args.require_microphone)
    for file in ("models/small/model.int8.onnx","models/small/tokens.txt","engine/worker.exe","ffmpeg.exe","新手指引.md"):
        if teacher[file]!=station[file]:
            raise ValueError("Mismatched "+file)
    for name in set(station).union(teacher):
        if name.startswith(("voice/","notices/Kokoro")) and teacher.get(name)!=station.get(name):
            raise ValueError("Mismatched "+name)
    print("PASS shared audio runtime, bundled model and guide")
