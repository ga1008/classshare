"""Exercise the desktop presenter indicator on a private Windows desktop.

Run with python -B tools/classecho_lab/presenter.py E:/Projects/ClassEcho.
No account or server is required. Only discovery uses the actual USB stack.
Button sequences, media binding and hot-plug events are synthetic, local to
the test process. These checks never press a real volume key or open a mic.
"""

import argparse
import hashlib
import zipfile
import os
import runpy
import shutil
import subprocess
import tempfile
from pathlib import Path

from _paths import report_path, scratch_root


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client", type=Path)
    parser.add_argument("--out", default=".codex-temp/evidence/ce-r3-20261221/wpf")
    parser.add_argument("--bundle", type=Path, help="Local teacher build for synthetic two-tap ASR")
    args = parser.parse_args()
    client = args.client.resolve(strict=True)
    evidence = report_path(args.out)
    evidence.mkdir(exist_ok=True, parents=True)
    if (client / "src/AssistantKeys.cs").is_file():
        # Since 1.24 there is no presenter pairing UI. Keep the old test
        # executable available for archived clients without exercising USB on new ones.
        if args.bundle:
            from assistant_keys import run
            run(client,args.bundle.resolve(strict=True),evidence / ("keys-" + os.urandom(5).hex()))
        else:
            from window_lifecycle import run
            run(client,False)
        return
    compile_cs = runpy.run_path(str(client / "tests/run_smoke.py"))["compile_cs"]
    with tempfile.TemporaryDirectory(prefix="presenter-", dir=scratch_root()) as work:
        box = Path(work)
        compile_cs(box / "private.exe", [client / "tests/PrivateDesktop.cs"])
        sources = sorted((client / "src").glob("*.cs"))
        if args.bundle:
            # WinSta0 private desktops do not own the interactive foreground.
            # Test the native denial first, then model our own HWND as foreground
            # in the scratch executable only. No test branch in shipped code.
            source = client / "src/PresenterRemote.cs"
            marker = "    IntPtr Target(){"
            content = source.read_text(encoding="utf8")
            if content.count(marker) != 1:
                raise RuntimeError("Review private desktop foreground fixture")
            copy = box / "PresenterRemote.cs"
            copy.write_text(content.replace(marker, """
    bool modelFocus=false;
    IntPtr Target(){return modelFocus && !closed && !source.IsDisposed ? window : NativeTarget();}
    IntPtr NativeTarget(){"""), encoding="utf8")
            sources[sources.index(source)] = copy
        compile_cs(
            box / "probe.exe",
            [*sources, Path(__file__).resolve().with_name("PresenterProbe.cs")],
            "/main:ClassEcho.PresenterProbe",
            "/target:winexe",
            "/resource:src/Theme.xaml,Theme.xaml",
        )
        if args.bundle:
            package = args.bundle.resolve(strict=True)
            with package.open("rb") as handle:
                if hashlib.file_digest(handle, "sha256").hexdigest() != package.with_suffix(".sha256").read_text().split()[0]:
                    raise ValueError("Unexpected teacher archive")
            with zipfile.ZipFile(package) as archive:
                for name in archive.namelist():
                    if name.startswith(("engine/", "models/small/")) and (box/name).resolve().is_relative_to(box):
                        archive.extract(name, box)
            shutil.copyfile(report_path(evidence.parent / "fixture.pcm"), box / "fixture.pcm")
        home = box / "empty"
        home.mkdir()
        result = subprocess.run(
            [box / "private.exe", box / "probe.exe"],
            cwd=box,
            creationflags=subprocess.CREATE_NO_WINDOW,
            env=dict(os.environ, CLASSECHO_HOME=str(home), TMP=str(box), TEMP=str(box)),
        )
        # PrivateDesktop waits for or stops its own child before returning.
        target = Path(tempfile.mkdtemp(prefix="trial-", dir=evidence))
        print("Evidence", target)
        for item in box.glob("presenter-*"):
            if item.suffix in {".png", ".txt"}:
                shutil.copy2(item, target)
        if result.returncode:
            failure = target / "presenter-failed.txt"
            raise RuntimeError(failure.read_text(encoding="utf8") if failure.exists() else result.returncode)
        print((target / "presenter-ok.txt").read_text(encoding="utf8"))


if __name__ == "__main__":
    main()
