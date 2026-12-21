"""Exercise both key modes through a private WPF desktop and the shipped offline ASR.

Use only a local trusted teacher ZIP. The temporary harness replaces the
microphone and playback endpoint with synthetic PCM and a capturing sink.
"""
import argparse
import hashlib
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import zipfile

from _paths import report_path, scratch_root


def run(client, package, output):
    with package.open("rb") as stream:
        if hashlib.file_digest(stream,"sha256").hexdigest()!=package.with_suffix(".sha256").read_text("ascii").split()[0]:
            raise ValueError("Unverified teacher package")
    output = report_path(output)
    output.mkdir(exist_ok=False, parents=True)
    compile_cs = runpy.run_path(str(client / "tests/run_smoke.py"))["compile_cs"]
    with tempfile.TemporaryDirectory(dir=scratch_root(), prefix="ce-keys-") as work:
        box = Path(work)
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", """
            $ErrorActionPreference='Stop'
            $v=New-Object -ComObject SAPI.SpVoice
            $v.Voice=$v.GetVoices('Language=804').Item(0)
            $f=New-Object -ComObject SAPI.SpMemoryStream
            $f.Format.Type=18
            $v.AudioOutputStream=$f
            $null=$v.Speak('给大家十秒。')
            [IO.File]::WriteAllBytes('command.pcm',$f.GetData())
        """], cwd=box, check=True)
        with zipfile.ZipFile(package) as z:
            for name in z.namelist():
                if name.startswith(("engine/", "models/small/", "voice/")) and (box/name).resolve().is_relative_to(box):
                    z.extract(name, box)
        sources = list(sorted((client/"src").glob("*.cs")))
        sources.remove(client/"src/AssistantCallInput.cs")
        player = client/"src/AssistantSpeaker.cs"
        code = player.read_text(encoding="utf8")
        if code.count("new SpeakerOutput(pcm)") != 1:
            raise RuntimeError("Review speaker isolation")
        stub = box/"probe-player.cs"
        stub.write_text(code.replace("new SpeakerOutput(pcm)", "new SampleCapture(pcm)"), encoding="utf8")
        sources[sources.index(player)] = stub
        private, probe = box/"private.exe", box/"probe.exe"
        compile_cs(private, [client/"tests/PrivateDesktop.cs"])
        compile_cs(probe, [*sources, Path(__file__).resolve().with_name("AssistantKeysProbe.cs")],
                   "/main:ClassEcho.AssistantKeysProbe", "/target:winexe", "/optimize+",
                   "/resource:src/Theme.xaml,Theme.xaml")
        child = subprocess.run([private, probe], cwd=box, creationflags=subprocess.CREATE_NO_WINDOW,
                               env=dict(os.environ, TMP=work, TEMP=work, CLASSECHO_HOME=work))
        for p in box.iterdir():
            if p.suffix == ".png" or p.name in ("result.txt","command.pcm"):
                shutil.copyfile(p, output/p.name)
        report = output/"result.txt"
        text = report.read_text(encoding="utf8") if report.is_file() else ""
        print(text)
        child.check_returncode()
        if not text.endswith("PASS shortcut tests\n"):
            raise RuntimeError("Probe exited before key and voice checks completed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client", type=Path)
    parser.add_argument("package", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    run(args.client.resolve(strict=True),args.package.resolve(strict=True),args.output)
