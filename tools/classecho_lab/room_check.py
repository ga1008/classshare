"""E01-E07 isolated WPF and real bundled local decoder. No hardware capture or playback."""
import argparse
import hashlib
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import zipfile

from _paths import report_path
from room_fixture import desk_sources


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client", type=Path)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--contrast", action="store_true",
                        help="Exercise the WPF fallback branch without changing the desktop theme")
    args = parser.parse_args()
    client = args.client.resolve(strict=True)
    lab = Path(__file__).parent.resolve()
    out = report_path(args.evidence)
    out.mkdir(exist_ok=False, parents=True)
    with args.bundle.open("rb") as file:
        assert hashlib.file_digest(file, "sha256").hexdigest() == args.bundle.with_suffix(".sha256").read_text().split()[0]
    build = runpy.run_path(str(client / "tests/run_smoke.py"))["compile_cs"]
    scratch = client / ".codex-temp/scratch"
    scratch.mkdir(exist_ok=True, parents=True)
    if not scratch.resolve().is_relative_to(client):
        raise ValueError("Unsafe client scratch")
    with tempfile.TemporaryDirectory(dir=scratch, prefix="ce-room-") as temp:
        box = Path(temp)
        with zipfile.ZipFile(args.bundle) as z:
            for path in z.namelist():
                if path.startswith(("engine/", "models/small/")) and (box / path).resolve().is_relative_to(box):
                    z.extract(path, box)
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", """
            $ErrorActionPreference='Stop'
            $v=New-Object -ComObject SAPI.SpVoice
            $v.Voice=$v.GetVoices('Language=804').Item(0)
            $f=New-Object -ComObject SAPI.SpMemoryStream
            $f.Format.Type=18
            $v.AudioOutputStream=$f
            $null=$v.Speak('给大家十秒。')
            [IO.File]::WriteAllBytes('phrase.pcm',$f.GetData())
        """], cwd=box, check=True)
        assert 16000 < (box / "phrase.pcm").stat().st_size <= 96000
        build(box / "private.exe", [client / "tests/PrivateDesktop.cs"])
        build(box / "ffmpeg.exe", [lab / "RoomMic.cs"])
        files = desk_sources(client, box)
        if args.contrast:
            for name in ("AssistantDesk.cs", "RoomCheckWindow.cs"):
                source = client / "src" / name
                content = source.read_text("utf-8-sig")
                assert content.count("if(SystemParameters.HighContrast)") == 1
                files[files.index(source)] = box / name
                (box / name).write_text(content.replace("if(SystemParameters.HighContrast)", "if(true)"), "utf8")
        # Reject all physical microphone or playback requests in this build.
        for name, replacements in {
            "RoomInventory.cs": [
                ("try{r.Endpoints();}catch(Exception){}", """
                 r.Ports.Add(new RoomPort{Stack="WASAPI",Generation=generation,Label="模拟 HDMI",
                     Endpoint="speaker",Key="speaker",Format="48000 Hz"});
                 r.OutputKnown=true;"""),
            ],
            "RoomAudio.cs": [
                ("if(port.Endpoint!=null){", 'if(File.Exists("denied"))throw new UnauthorizedAccessException();\n'
                 '            if(port.Endpoint=="speaker" && File.Exists("muted"))return "系统已静音，请检查音量";\n'
                 '            if(port.Endpoint=="speaker")return "请确认声音来自预期位置";\n'
                 '            if(port.Endpoint!=null){'),
                ("return Tone(port.Endpoint,token);", 'throw new Exception("No output");'),
                ("else await WinMM(port.Command,sample,budget.Token).ConfigureAwait(false);",
                 'else throw new Exception("No input");'),
            ],
        }.items():
            source = client / "src" / name
            content = source.read_text("utf-8-sig")
            for before, after in replacements:
                assert content.count(before) == 1
                content = content.replace(before, after)
            files[files.index(source)] = box / name
            (box / name).write_text(content, "utf8")
        wpf = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/WPF"
        build(box / "probe.exe", [*files, lab / "RoomCheckProbe.cs"], "/optimize+", "/target:winexe",
              "/r:" + str(wpf / "UIAutomationProvider.dll"), "/r:" + str(wpf / "UIAutomationTypes.dll"),
              "/main:ClassEcho.RoomCheckProbe", "/resource:src/Theme.xaml,Theme.xaml")
        result = subprocess.run([box / "private.exe", box / "probe.exe"], cwd=box, timeout=175,
                                creationflags=subprocess.CREATE_NO_WINDOW,
                                env=dict(os.environ, TEMP=temp, TMP=temp, CLASSECHO_HOME=str(box / "home")))
        for file in [*box.glob("*.png"), box / "result.txt", box / "phrase.pcm"]:
            if file.is_file():
                shutil.copy2(file, out / file.name)
        log = (out / "result.txt").read_text("utf-8-sig")
        print(log)
        result.check_returncode()
        assert "PASS complete" in log


if __name__ == "__main__":
    main()
