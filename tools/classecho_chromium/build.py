"""Build a self-extracting x64 Windows classroom desktop. No certificate or browser registration."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parents[1] / "extensions/classecho"
BASE_HASH = "ecbeb8d3d85a254df4140d2b2d3f74a8b4fc5e19140d82091d9fff85c9b15552"
FW = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319"
SDK = Path.home() / ".nuget/packages/microsoft.web.webview2/1.0.3537.50"
ASSEMBLY_VERSION = "1.39.0.0"
FWREF = ["System", "System.Core", "System.Drawing", "System.Security", "System.Web.Extensions",
         "System.Windows.Forms", "System.Xaml", "WPF/WindowsBase","WPF/PresentationCore","WPF/PresentationFramework"]


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_version(client, work):
    source = (client / "src/app.manifest").read_text("utf8")
    if source.count('version="1.16.0.0"') != 1:
        raise ValueError("Unexpected ClassEcho application manifest")
    (work / "app.manifest").write_text(source.replace('version="1.16.0.0"', f'version="{ASSEMBLY_VERSION}"'), encoding="utf8")
    (work / "version.cs").write_text(f'[assembly: System.Reflection.AssemblyVersion("{ASSEMBLY_VERSION}")]\n', encoding="ascii")


def compile_app(client, stage, work, offline=False, *, browser_trial=False):
    refs = [FW / (name+".dll") for name in FWREF]
    for f in ("Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.Wpf.dll","WebView2Loader.dll"):
        src = SDK / ("runtimes/win-x64/native" if f.startswith("WebView2Loader") else "lib/net462") / f
        shutil.copyfile(src, stage / f)
        if not f.startswith("WebView2Loader"):
            refs.append(stage / f)
    for src in ["NAudio-1.10.0/NAudio.dll", "BouncyCastle-2.7.0/BouncyCastle.Cryptography.dll"]:
        lib = client / "vendor" / src
        if (stage / lib.name).exists() and digest(lib) != digest(stage / lib.name):
            raise ValueError("Unexpected dependency: " + src)
        shutil.copyfile(lib,stage / lib.name)
        refs.append(stage / lib.name)
    validation=(SOURCE / "validation.js").read_text("utf8").replace("export function", "function")
    bridge=(HERE / "bridge.js").read_text("utf8").replace("/* validation.js */",validation)
    files = list(sorted((client / "src").glob("*.cs"))) + [HERE / "Station.cs", HERE / "WindowBudget.cs", *sorted(HERE.glob("Browser*.cs"))]
    if offline:
        # QA transport is compile-time only. Never accept a command-line origin override.
        for name in ["ClassroomApi.cs", "Browser.cs"]:
            original = next(f for f in files if f.name == name)
            files.remove(original)
            text = original.read_text("utf8").replace("https://guardianangel.net.cn", "http://127.0.0.1:17436")
            text = text.replace("auth.IsSecure=true","auth.IsSecure=false")
            (work / name).write_text(text, encoding="utf8")
            files.append(work/name)
        bridge=bridge.replace("https://guardianangel.net.cn","http://127.0.0.1:17436")
    main = "ClassEcho.StudyBrowser"
    if browser_trial:
        if not offline:
            raise ValueError("The desktop fixture requires loopback transport")
        station = HERE / "Station.cs"
        files.remove(station)
        code = station.read_text("utf8")
        home = 'Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"ClassEchoStation")'
        if code.count(home) != 1:
            raise ValueError("Cannot isolate browser account")
        (work / "Station.cs").write_text(code.replace(home, 'Path.GetFullPath("station")').replace(
            "Base=AppDomain.CurrentDomain.BaseDirectory", 'Base=Environment.GetEnvironmentVariable("CE_TRIAL_BASE")'), encoding="utf8")
        files.extend([work / "Station.cs", HERE.parent / "classecho_lab/BrowserTrial.cs"])
        main = "ClassEcho.BrowserTrial"
    (work / "bridge.js").write_text(bridge,encoding="utf8")
    write_version(client, work)
    subprocess.run([FW/"csc.exe","/nologo","/target:winexe","/main:"+main,
                    "/platform:x64","/optimize+","/codepage:65001","/define:CE_BROWSER;CE_CAMPUS",
                    "/win32icon:src/ClassEcho.ico","/win32manifest:"+str(work/"app.manifest"),
                    "/resource:src/Theme.xaml,Theme.xaml","/resource:Guide.md,Guide.md",
                    "/resource:"+str(HERE/"link-routing.js")+",LinkRouting","/resource:"+str(HERE/"page-reader.js")+",PageReader","/resource:"+str(work/"bridge.js")+",BrowserBridge","/out:"+str(stage/"ClassEcho.exe"),
                    *["/r:"+str(x) for x in refs],*files,work/"version.cs"],cwd=client,check=True)


RUNTIME_BASE = "81c55261fa306ec9c22384aedaa15a933b981c875dbadc75f56166d56a7a8821"


def runtime_folder(source, work):
    if source.is_dir():
        return source.resolve()
    if digest(source) != RUNTIME_BASE:
        raise ValueError("Unverified browser runtime source")
    with zipfile.ZipFile(source) as previous:
        for name in previous.namelist():
            if name.startswith("Chromium/"):
                previous.extract(name, work)
    return (work / "Chromium").resolve()


def package_model(client, root, stage):
    catalog = json.loads((client/"engine/catalog.json").read_text("utf8"))
    files = [r for r in catalog if r["group"] == "small"]
    if {r["name"] for r in files} != {"tokens.txt","model.int8.onnx"}:
        raise ValueError("Unexpected classroom model inventory")
    target = stage/"models/small"
    target.mkdir(parents=True)
    for row in files:
        source = root/"small"/row["name"]
        copied = target/row["name"]
        shutil.copyfile(source, copied)
        if copied.stat().st_size != row["size"] or digest(copied)!=row["sha256"]:
            raise ValueError("Unverified classroom model "+row["name"])
    license_file = client/".venv/Lib/site-packages/sherpa_onnx-2.0.4.dist-info/licenses/LICENSE"
    if "Apache License" not in license_file.read_text("utf8"):
        raise ValueError("Missing Apache license")
    shutil.copyfile(license_file, stage/"notices/Zipformer-Apache-2.0.txt")
    (stage/"notices/Zipformer-source.txt").write_text(
        "sherpa-onnx-zipformer-ctc-small-zh-int8-2025-07-16 (unchanged, Apache-2.0)\n"+
        "\n".join(r["url"]+" "+r["sha256"] for r in files)+"\n",encoding="utf8")


def teacher_package(args, stage, work):
    """Personal desktop. Keep personal login out of the shared classroom browser."""
    if args.out.suffix.lower() != ".zip" or args.out.exists():
        raise ValueError("Use a new personal desktop ZIP path")
    client=args.client.resolve()
    refs=[FW/(name+".dll") for name in FWREF]
    refs.extend(stage/name for name in ("NAudio.dll","BouncyCastle.Cryptography.dll"))
    for lib in refs[-2:]:
        if digest(lib)!=digest(next((client/"vendor").glob("*/"+lib.name))):
            raise ValueError("Unexpected desktop dependency: "+lib.name)
    write_version(client, work)
    manifest=work/"app.manifest"
    version=work/"version.cs"
    subprocess.run([FW/"csc.exe","/nologo","/target:winexe","/main:ClassEcho.EchoApp",
                    "/platform:x64","/optimize+","/codepage:65001","/win32icon:src/ClassEcho.ico",
                    "/win32manifest:"+str(manifest),"/resource:src/Theme.xaml,Theme.xaml",
                    "/resource:Guide.md,Guide.md","/out:"+str(stage/"ClassEcho.exe"),
                    *["/r:"+str(x) for x in refs],*sorted((client/"src").glob("*.cs")),version],
                   cwd=client,check=True)
    files={p.relative_to(stage).as_posix():p for p in stage.rglob("*") if p.is_file()}
    package=work/args.out.name
    with zipfile.ZipFile(package,"x",compression=zipfile.ZIP_DEFLATED,compresslevel=6) as z:
        for name,src in files.items():
            z.write(src,name)
    with zipfile.ZipFile(package) as z:
        for name,src in files.items():
            with z.open(name) as stream:
                if hashlib.file_digest(stream,"sha256").hexdigest()!=digest(src):
                    raise ValueError("Package mismatch: "+name)
    args.out.parent.mkdir(parents=True,exist_ok=True)
    with package.open("rb") as src, args.out.open("xb") as dest:
        shutil.copyfileobj(src,dest)
    if digest(args.out)!=digest(package):
        raise ValueError("Package copy failed")
    args.out.with_suffix(".files.txt").write_text("".join(digest(f)+" "+name+"\n" for name,f in files.items()), encoding="utf8")
    args.out.with_suffix(".sha256").write_text(digest(args.out)+"  "+args.out.name+"\n",encoding="ascii")
    print(len(files),args.out.stat().st_size,digest(args.out))


def build(args, work):
    if args.teacher and (args.compile_only or args.offline_fixture or args.runtime):
        raise ValueError("Teacher preview only accepts production sources and the M6 base")
    stage = work/"app"
    stage.mkdir()
    if not args.compile_only:
        if not args.base or digest(args.base)!=BASE_HASH:
            raise ValueError("Unverified ClassEcho M6 base")
        with zipfile.ZipFile(args.base) as z:
            for name in z.namelist():
                if name not in ["ClassEcho.exe","ClassEchoHost.exe","Register-Companion.ps1","预览版说明.txt"]:
                    z.extract(name,stage)
        package_model(args.client,args.model_root,stage)
        from voice import stage_voices
        stage_voices(args.client,stage)
        guide = HERE / "recording-quickstart.md"
        if guide.read_text("utf8").splitlines()[0].split()[-1] != ASSEMBLY_VERSION.rsplit(".", 1)[0]:
            raise ValueError("ClassEcho guide and assembly versions differ")
        shutil.copyfile(guide,stage/"新手指引.md")
        shutil.copyfile(args.client/"Guide.md" if args.teacher else HERE/"recording-quickstart.md",stage/"使用说明.md")
        if args.teacher:
            shutil.copyfile(HERE/"ClassEcho-Room.ps1",stage/"ClassEcho-Room.ps1")
            return teacher_package(args,stage,work)
        runtime=runtime_folder(args.runtime, work)
        if not (runtime/"msedgewebview2.exe").is_file():
            raise ValueError("Supply the expanded fixed runtime")
        subprocess.run(["pwsh","-NoProfile","-NonInteractive","-Command",
            "$sig=Get-AuthenticodeSignature -LiteralPath $env:CE_WV; if($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch 'O=Microsoft Corporation,'){exit 2}"],
            env=dict(os.environ,CE_WV=str(runtime/"msedgewebview2.exe")),check=True)
        for f in ["LICENSE.txt","NOTICE.txt","LICENSE"]:
            if (SDK/f).is_file():
                shutil.copyfile(SDK/f,stage/"notices"/("WebView2-"+f))
    compile_app(args.client.resolve(),stage,work,args.offline_fixture)
    if args.compile_only:
        if args.out:
            args.out.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(stage/"ClassEcho.exe",args.out/"ClassEcho.exe")
        return
    if args.offline_fixture:
        raise ValueError("Test harness must never be packaged")
    subprocess.run([FW/"csc.exe", "/nologo", "/target:winexe", "/platform:x64", "/optimize+",
                    "/codepage:65001", "/win32icon:src/ClassEcho.ico", "/r:System.Windows.Forms.dll",
                    "/win32manifest:"+str(work/"app.manifest"), "/out:"+str(stage/"ClassEchoRoom.exe"),
                    HERE/"ClassroomLauncher.cs", work/"version.cs"],cwd=args.client,check=True)
    shutil.copyfile(HERE/"TaskbarLayout.xml",stage/"TaskbarLayout.xml")
    if args.out.exists():
        raise ValueError("Use a new output file")
    entries = [(str(f.relative_to(stage).as_posix()), f) for f in stage.rglob("*") if f.is_file()]
    entries.extend(("Chromium/"+f.relative_to(runtime).as_posix(),f) for f in runtime.rglob("*") if f.is_file())
    manifest=work/"manifest.txt"
    manifest.write_text("".join(digest(f)+" "+name+"\n" for name,f in entries),encoding="utf8")
    setup=work/"ClassEcho-Setup.exe"
    subprocess.run([FW/"csc.exe","/nologo","/target:winexe","/platform:x64","/optimize+","/codepage:65001",
        "/win32icon:src/ClassEcho.ico","/win32manifest:"+str(work/"app.manifest"),"/r:System.IO.Compression.dll",
        "/r:System.IO.Compression.FileSystem.dll","/r:System.Windows.Forms.dll","/r:System.Drawing.dll",
        "/resource:"+str(manifest)+",Manifest","/out:"+str(setup),HERE/"Setup.cs",HERE/"WindowBudget.cs",work/"version.cs"],
        cwd=args.client,check=True)
    with zipfile.ZipFile(setup,"a",compression=zipfile.ZIP_DEFLATED,compresslevel=5) as z:
        for name, path in entries:
            z.write(path,name)
    with zipfile.ZipFile(setup) as z:
        if z.testzip() is not None or len(set(z.namelist()))!=len(entries):
            raise ValueError("Archive verification failed")
    args.out.parent.mkdir(exist_ok=True,parents=True)
    shutil.copyfile(setup,args.out)
    if digest(setup)!=digest(args.out):
        raise IOError("Export verification failed")
    shutil.copyfile(manifest,args.out.with_suffix(".files.txt"))
    args.out.with_suffix(".sha256").write_text(digest(args.out)+"  "+args.out.name+"\n",encoding="ascii")
    print(len(entries), args.out.stat().st_size,digest(args.out))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--client",type=Path,default=Path("E:/Projects/ClassEcho"))
    p.add_argument("--runtime", type=Path, help="Expanded fixed runtime or verified 1.18.0 setup")
    p.add_argument("--model-root",type=Path,default=Path(os.environ["LOCALAPPDATA"])/"ClassEcho/模型")
    p.add_argument("--base",type=Path)
    p.add_argument("--out",type=Path)
    p.add_argument("--teacher",action="store_true",help="Personal desktop ZIP for teacher review and archive")
    p.add_argument("--compile-only",action="store_true")
    p.add_argument("--offline-fixture",action="store_true")
    with tempfile.TemporaryDirectory(prefix="ce-station-",dir=Path(os.environ["LOCALAPPDATA"])/"Temp") as temp:
        build(p.parse_args(), Path(temp))
