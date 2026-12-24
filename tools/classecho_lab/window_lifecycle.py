"""Exercise AssistantDesk, teacher draw and student cards on a private desktop.

python -B tools/classecho_lab/window_lifecycle.py E:/Projects/ClassEcho [--lock]
Only synthetic content. No account, USB input, microphone, server or global keys.
"""

import argparse
import os
import runpy
import subprocess
import tempfile
from pathlib import Path

from _paths import scratch_root


def run(client, lock):
    compile_cs = runpy.run_path(str(client / "tests/run_smoke.py"))["compile_cs"]
    scratch = client / ".codex-temp/scratch" if lock else scratch_root()
    if lock:
        scratch.mkdir(parents=True, exist_ok=True)
        if not scratch.resolve().is_relative_to(client):
            raise ValueError("Unsafe local work directory")
    with tempfile.TemporaryDirectory(prefix="ce-window-", dir=scratch) as work:
        box = Path(work)
        if lock:
            from assistant_synthesis import stage_bank
            stage_bank(client, box)
        sources = sorted((client / "src").glob("*.cs"))
        # Replace hardware and interactive-foreground discovery only in this
        # scratch executable. WPF hooks and ordinary teardown still run.
        for name, marker, replacement in (
            ("AssistantCall.cs", "return AssistantCallInput.Devices();", "return new string[0];"),
            ("AssistantKeys.cs", "PresenterRemote.PresentationTarget(source.Handle)", "IntPtr.Zero"),
        ):
            source = client / "src" / name
            code = source.read_text(encoding="utf8")
            if code.count(marker) != 1:
                raise RuntimeError("Review lifecycle isolation for " + name)
            stub = box / name
            stub.write_text(code.replace(marker, replacement), encoding="utf8")
            sources[sources.index(source)] = stub
        usb = client / "src/PresenterDevices.cs"
        if usb in sources:
            code = usb.read_text(encoding="utf8")
            marker = "internal static Dictionary<IntPtr,string> Scan() {"
            if code.count(marker) != 1:
                raise RuntimeError("Review test isolation for presenter endpoints")
            stub = box / "PresenterDevices.cs"
            stub.write_text(code.replace(marker, marker + """
                return new Dictionary<IntPtr,string>();
            }
            static Dictionary<IntPtr,string> UnusedNativeScan() {"""), encoding="utf8")
            sources[sources.index(usb)] = stub
        private = box / "private.exe"
        probe = box / "windows.exe"
        compile_cs(private, [client / "tests/PrivateDesktop.cs"])
        compile_cs(
            probe, [*sources, Path(__file__).resolve().with_name("WindowLifecycleProbe.cs")],
            "/main:ClassEcho.WindowLifecycleProbe", "/target:winexe", "/optimize+",
            "/resource:src/Theme.xaml,Theme.xaml",
        )
        # PrivateDesktop waits for its own child and enforces the UI deadline.
        child = subprocess.run(
            [private, probe], cwd=box, creationflags=subprocess.CREATE_NO_WINDOW,
            env=dict(os.environ, TMP=work, TEMP=work, CLASSECHO_HOME=work,
                     CLASSECHO_VOICE_CHILD="1", CLASSECHO_TEST_LOCK="1" if lock else "0"),
        )
        report = box / "window-state.txt"
        result = report.read_text(encoding="utf8") if report.is_file() else ""
        print(result)
        child.check_returncode()
        if lock and "lock: private trial cleared and native worker exited" not in result:
            raise RuntimeError("Lock simulation did not complete")
        if not result.splitlines() or not result.splitlines()[-1].startswith("PASS 24 child lifecycles;"):
            raise RuntimeError("Probe exited without completing window lifecycle checks")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client", type=Path)
    parser.add_argument("--lock", action="store_true", help="Prewarm and verify release during private window hide")
    args = parser.parse_args()
    run(args.client.resolve(strict=True), args.lock)
