"""Windows R3 regression lab. No real audio I/O, Office launch or key injection.

python -B tools/classecho_lab/assistant_r3.py E:/Projects/ClassEcho
"""

import argparse
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile

from _paths import scratch_root


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client", type=Path)
    parser.add_argument("--legacy", type=Path, help="1.19 teacher ZIP with adjacent .sha256, before protected C2 recordings")
    parser.add_argument("--passive-pcm", type=Path, help="Existing isolated 16 kHz mono fixture, replayed in memory only")
    args = parser.parse_args()
    if os.name != "nt":
        raise SystemExit("Windows .NET Framework x64 required")
    root = args.client.resolve(strict=True)
    src, tests = root / "src", root / "tests"
    lab = Path(__file__).resolve().parent
    build = runpy.run_path(str(tests / "run_smoke.py"))["compile_cs"]
    fw = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319"
    # Framework Assembly.LoadFile rejects some sync-provider roots. Stage
    # verified old releases only in the client's local build scratch.
    scratch = scratch_root()
    if args.legacy:
        scratch = (root / ".build").resolve(strict=True)
        if scratch.parent != root:
            raise RuntimeError("Unexpected local build location")
    with tempfile.TemporaryDirectory(prefix="scratch-r3-", dir=scratch) as temp:
        work = Path(temp)
        private = work / "private.exe"
        env = dict(os.environ, CLASSECHO_HOME=str(work / "empty"), TMP=temp, TEMP=temp)

        def run(*command):
            result = subprocess.run(
                command, cwd=work, env=env, timeout=200,
                creationflags=subprocess.CREATE_NO_WINDOW, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            )
            sys.stdout.buffer.write(result.stdout)
            sys.stdout.buffer.flush()
            result.check_returncode()

        build(private, [tests / "PrivateDesktop.cs"])
        # Only the scratch WinMM adapter gets a synthetic endpoint table. The
        # production access checks, close callback and mapping logic run intact.
        adapter = (src / "AssistantCallInput.cs").read_text(encoding="utf-8-sig")
        at = "static string At(int index)"
        if adapter.count(at) != 1:
            raise RuntimeError("Review synthetic endpoint fixture")
        adapter = adapter.replace(at, at + "{return WaveInEvent.At(index);} static string NativeAt(int index)")
        (work / "Adapter.cs").write_text(adapter, encoding="utf-8")
        inputs = work / "inputs.exe"
        run(fw / "csc.exe", "/nologo", "/codepage:65001", "/platform:x64", "/optimize+",
            f"/out:{inputs}", f"/r:{fw / 'WPF/WindowsBase.dll'}", f"/r:{fw / 'WPF/PresentationCore.dll'}",
            work / "Adapter.cs", src / "PresenterRemote.cs", lab / "R3InputProbe.cs")
        try:
            run(private, inputs)
        finally:
            report = work / "input-results.txt"
            if report.exists():
                print(report.read_text(encoding="utf-8-sig"), flush=True)
        if not report.is_file():
            raise RuntimeError("Missing private window result")

        # The second build uses all production source files without adapters.
        safety = work / "safety.exe"
        build(safety, [
            *sorted(src.glob("*.cs")), tests / "AssistantCallChecks.cs",
            tests / "AssistantTapChecks.cs", tests / "AssistantMicChecks.cs",
            lab / "AssistantR3Probe.cs", lab / "NearChannelProbe.cs",
        ], "/main:ClassEcho.AssistantR3Probe", "/optimize+", "/resource:src/Theme.xaml,Theme.xaml")
        if args.legacy:
            stage = runpy.run_path(str(tests / "test_assistant_call.py"))["stage_package"]
            stage(work, args.legacy.resolve(strict=True), legacy=True)
        run(safety, *([args.passive_pcm.resolve(strict=True)] if args.passive_pcm else []))
        # Existing WPF/DShow probe executes only behind PrivateDesktop and
        # uses its own mock ffmpeg. Never open the caller's actual microphone.
        shutil.copyfile(safety, work / "ffmpeg.exe")
        shutil.copyfile(safety, work / "mic.exe")
        run(private, work / "mic.exe")
        print("PASS private desktop DShow selection, reorder, disconnect, recovery")


if __name__ == "__main__":
    main()
