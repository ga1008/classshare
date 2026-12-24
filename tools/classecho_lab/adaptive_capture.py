"""R01–R07 isolated Windows probes. Only temporary source copies receive fault injection."""
import argparse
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
    parser.add_argument("evidence")
    a = parser.parse_args()
    ce = a.client.resolve(strict=True)
    out = report_path(a.evidence)
    out.mkdir(exist_ok=False, parents=True)
    base = ce / ".codex-temp/scratch"
    base.mkdir(exist_ok=True, parents=True)
    if not base.resolve().is_relative_to(ce):
        raise ValueError("Unexpected scratch directory")
    lab = Path(__file__).parent.resolve()
    build = runpy.run_path(str(ce / "tests/run_smoke.py"))["compile_cs"]
    with tempfile.TemporaryDirectory(dir=base, prefix="ce-adaptive-") as temp:
        box = Path(temp)
        with zipfile.ZipFile(a.bundle) as z:
            for name in z.namelist():
                if name.startswith(("engine/", "models/small/")) and (box/name).resolve().is_relative_to(box):
                    z.extract(name, box)
        sources = desk_sources(ce, box)

        def patch(filename, before, after):
            original = ce / "src" / filename
            source = original.read_text("utf-8-sig")
            if source.count(before) != 1:
                raise ValueError("Review fixture " + filename)
            target = box / filename
            target.write_text(source.replace(before, after), "utf8")
            sources[sources.index(original)] = target

        # No hardware input. The R3 suite separately covers the production WinMM adapter.
        patch("AssistantCallInput.cs", "if(closed.IsCompleted)return;\n        int index;", """
            if(device!="near-room")throw new InvalidOperationException();
            AdaptiveProbe.NearOpens++;
            for(int i=0;i<400 && !closed.IsCompleted;i++){
                if(AdaptiveProbe.Unplug)throw new InvalidOperationException();
                frame(new byte[960],960);await Task.Delay(30);
            }
            return;
            #pragma warning disable 0162
            int index;""")
        patch("ClassroomVault.cs", "var target=SafePath(name);", """
            if(name=="00000.ce" && AdaptiveProbe.Delay>0)System.Threading.Thread.Sleep(AdaptiveProbe.Delay);
            if(name=="00001.ce" && AdaptiveProbe.Full)throw new IOException("空间不足");
            var target=SafePath(name);""")
        build(box/"private.exe", [ce/"tests/PrivateDesktop.cs"])
        build(box/"ffmpeg.exe", [lab/"AdaptiveMic.cs"])
        build(box/"probe.exe", [*sources, lab/"AdaptiveProbe.cs"], "/main:ClassEcho.AdaptiveProbe",
              "/optimize+", "/target:winexe", "/resource:src/Theme.xaml,Theme.xaml")
        result = subprocess.run([box/"private.exe",box/"probe.exe"], cwd=box,
                                env=dict(os.environ, TMP=temp, TEMP=temp, CLASSECHO_HOME=str(box/"home")),
                                timeout=240, creationflags=subprocess.CREATE_NO_WINDOW)
        for f in [*box.glob("*.png"), box/"result.txt"]:
            if f.is_file():
                shutil.copyfile(f, out/f.name)
        log=(out/"result.txt").read_text("utf-8-sig")
        print(log)
        result.check_returncode()
        assert "PASS complete" in log


if __name__=="__main__":
    main()
