"""Compare two trusted local builds and run the shipped recognizer without opening a classroom."""
import argparse
import hashlib
import os
from pathlib import Path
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
    static void Main(string[] args) {
        var asm=Assembly.LoadFrom("ClassEcho.exe");
        const BindingFlags flags=BindingFlags.NonPublic|BindingFlags.Instance;
        var version=asm.GetName().Version.ToString();
        if((version!="1.20.0.0" && version!="1.21.0.0" && version!="1.21.1.0" && version!="1.21.2.0" && version!="1.22.0.0" && version!="1.23.0.0") ||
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
        if(version=="1.22.0.0" || version=="1.23.0.0"){
            foreach(string name in new[]{"PresenterRemote","AssistantSpeaker","AssistantPhrase"})
                asm.GetType("ClassEcho."+name,true);
            if(asm.GetType("ClassEcho.AssistantContext",true).GetMethod("AskActive",flags)==null)
                throw new InvalidDataException("Missing active command interpreter");
        }
        if(version=="1.23.0.0"){
            foreach(string name in new[]{"AssistantInsights","AssistantVision","AssistantExercise"})
                asm.GetType("ClassEcho."+name,true);
            foreach(string method in new[]{"OpenVisual","VisualReview","LoadInsights","ShowTodos","PrepareCheck"})
                if(asm.GetType("ClassEcho.AssistantDesk",true).GetMethod(method,flags)==null)
                    throw new InvalidDataException("Missing teacher function "+method);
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


def check(pkg, entrypoint, speech, stress=False):
    manifest=dict(row.split(" ",1)[::-1] for row in pkg.with_suffix(".files.txt").read_text("utf8").splitlines())
    with pkg.open("rb") as src:
        if hashlib.file_digest(src,"sha256").hexdigest()!=pkg.with_suffix(".sha256").read_text("ascii").split()[0]:
            raise ValueError("Package digest failed")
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
            if name.startswith(("engine/","models/small/")) or ("/" not in name and (name.endswith(".dll") or name=="ClassEcho.exe")):
                if not (root/name).resolve().is_relative_to(root):
                    raise ValueError(name)
                z.extract(name,root)
        app=z.read("ClassEcho.exe")
        for release in ("1.21.0", "1.21.1", "1.21.2", "1.22.0", "1.23.0"):
            if release in pkg.name:
                guide = z.read("新手指引.md").decode("utf8")
                if (release + ".0").encode("utf-16le") not in app or "课堂抽答" not in guide:
                    raise ValueError(f"Expected {release} draw edition")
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
        subprocess.run([root/"Check.exe",entrypoint,speech,"stress" if stress else "short"],
                       check=True,cwd=root,timeout=420 if stress else 150,
                       env=dict(os.environ,TEMP=tmp,TMP=tmp,CLASSECHO_HOME=str(root/"home")))
        print("PASS",entrypoint,len(manifest))
    return manifest


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("station",type=Path)
    parser.add_argument("teacher",type=Path)
    parser.add_argument("speech",type=Path)
    parser.add_argument("--stress",action="store_true",help="Run 60 variable-length clips per edition and trace worker memory")
    args=parser.parse_args()
    fixture=report_path(args.speech)
    station=check(args.station,"StudyBrowser",fixture,args.stress)
    teacher=check(args.teacher,"EchoApp",fixture,args.stress)
    for file in ("models/small/model.int8.onnx","models/small/tokens.txt","engine/worker.exe","ffmpeg.exe","新手指引.md"):
        if teacher[file]!=station[file]:
            raise ValueError("Mismatched "+file)
    print("PASS shared audio runtime, bundled model and guide")
