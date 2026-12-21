"""Offline end-to-end test of the WinExe timer worker and pitch-preserving tempo.

python -B tools/classecho_lab/assistant_synthesis.py E:/Projects/ClassEcho [--idle]
No audio playback, platform, classroom content, network or user settings.
"""

import argparse
import ctypes
import os
import runpy
import subprocess
import sys
import tempfile
from pathlib import Path

from _paths import scratch_root

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "classecho_chromium"))
from voice import RUNTIME, copy_verified, stage_voices


def wait_for_child(pid):
    # Read only the PID recorded by our own scratch helper.
    dll = ctypes.WinDLL("kernel32", use_last_error=True)
    dll.OpenProcess.restype = ctypes.c_void_p
    handle = dll.OpenProcess(0x100000, False, pid)
    if not handle:
        if ctypes.get_last_error() == 87:  # PID already gone
            return
        raise ctypes.WinError(ctypes.get_last_error())
    handle = ctypes.c_void_p(handle)
    try:
        if dll.WaitForSingleObject(handle, 3000) != 0:
            raise RuntimeError("Voice worker survived its owning process")
    finally:
        dll.CloseHandle(handle)


def stage_bank(client, stage):
    runtime = Path("engine/_internal/sherpa_onnx/lib")
    for name, digest in RUNTIME.items():
        copy_verified(client / "dist" / runtime / name, stage / runtime / name, digest)
    stage_voices(client, stage)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client", type=Path)
    parser.add_argument("--idle", action="store_true")
    args = parser.parse_args()
    client = args.client.resolve(strict=True)
    compile_cs = runpy.run_path(str(client / "tests/run_smoke.py"))["compile_cs"]
    with tempfile.TemporaryDirectory(prefix="语音,probe-", dir=scratch_root()) as work:
        stage = Path(work)
        stage_bank(client, stage)
        probe = stage / "voice-test.exe"
        constrained = stage / "low-memory.exe"
        sources = [*sorted((client / "src").glob("*.cs")),
                   Path(__file__).resolve().with_name("AssistantSynthesisProbe.cs")]
        flags = ["/target:winexe", "/main:ClassEcho.AssistantSynthesisProbe", "/optimize+"]
        compile_cs(probe, sources, *flags)
        # Keep production policy and fallback intact, supply only a synthetic
        # native memory reading in a separate disposable executable.
        source = client / "src/AssistantSynthesis.cs"
        code = source.read_text(encoding="utf8")
        marker = '[DllImport("kernel32")] static extern bool GlobalMemoryStatusEx(ref Memory status);'
        if code.count(marker) != 1:
            raise RuntimeError("Review memory API fixture")
        fixture = stage / "constrained.cs"
        fixture.write_text(code.replace(marker, """static bool GlobalMemoryStatusEx(ref Memory status){
            status.available=1535UL*1024*1024;return true;
        }"""), encoding="utf8")
        sources[sources.index(source)] = fixture
        compile_cs(constrained, sources, *flags)
        env = dict(os.environ, TMP=work, TEMP=work, CLASSECHO_HOME=str(stage / "empty"))
        env.pop("CLASSECHO_VOICE_CHILD", None)
        env.pop("CLASSECHO_TEST_STALL", None)
        report = stage / "probe.txt"
        child_pid = stage / "child.pid"
        for binary, options in ((constrained, ["--limited"]), (probe, ["--idle"] if args.idle else []),
                                (probe, ["--exit-with-worker"])):
            result = subprocess.run(
                [binary, *options], cwd=stage, env=env, timeout=180,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if child_pid.exists():
                wait_for_child(int(child_pid.read_text(encoding="utf8")))
            if result.returncode:
                print(report.read_text(encoding="utf8") if report.exists() else "Probe failed")
                result.check_returncode()
        output = report.read_text(encoding="utf8")
        if "PASS local timers" not in output:
            raise RuntimeError("Incomplete test results")
        print(output)
        print("PASS no worker survived parent exit")


if __name__ == "__main__":
    main()
