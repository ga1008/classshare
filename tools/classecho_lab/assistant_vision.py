"""Synthetic slide fixtures, local WinRT OCR and capture boundaries.

Run python -B tools/classecho_lab/assistant_vision.py E:/Projects/ClassEcho
with the Windows simplified Chinese OCR feature installed. No Office app,
interactive display, microphone, input device or platform connection is used.
"""

import argparse
import os
import runpy
import subprocess
import tempfile
from pathlib import Path

from _paths import scratch_root


def check_private_window(client, box, sources, compile_cs):
    # The private desktop contains only a controlled pair of windows. The
    # synthetic one must be in THIS process. Do not relax the shipping guard.
    window_source = client / "src/AssistantVisionWindow.cs"
    text = window_source.read_text(encoding="utf8")
    for before, after in (
        ('name.ToString()!="screenClass"', '!AssistantVisionWindowProbe.Slide(handle)'),
        ("id==GetCurrentProcessId()", "id!=GetCurrentProcessId()"),
        ("PresenterRemote.SlideImage(", "AssistantVisionWindowProbe.Source("),
        ("PresenterDevices.GetForegroundWindow()", "AssistantVisionWindowProbe.Focus"),
        ("if(!PrintWindow(", "AssistantVisionWindowProbe.BeforePrint();if(!PrintWindow("),
    ):
        if text.count(before) != 1:
            raise ValueError("Review synthetic window fixture for " + before)
        text = text.replace(before, after)
    fixture = box / "AssistantVisionWindow.cs"
    fixture.write_text(text, encoding="utf8")
    probe = Path(__file__).resolve().with_name("AssistantVisionWindowProbe.cs")
    compile_cs(box / "private.exe", [client / "tests/PrivateDesktop.cs"])
    compile_cs(
        box / "window.exe", [*(p for p in sources if p != window_source), fixture, probe],
        "/main:ClassEcho.AssistantVisionWindowProbe", "/target:winexe",
    )
    child = subprocess.run(
        [box / "private.exe", box / "window.exe"], cwd=box,
        env=dict(os.environ, TMP=str(box), TEMP=str(box), CLASSECHO_HOME=str(box)),
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if (box / "result.txt").is_file():
        print((box / "result.txt").read_text(encoding="utf8"))
    child.check_returncode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client", type=Path)
    client = parser.parse_args().client.resolve(strict=True)
    compile_cs = runpy.run_path(str(client / "tests/run_smoke.py"))["compile_cs"]
    src = client / "src"
    sources = [src / (name + ".cs") for name in (
        "AssistantVision", "AssistantVisionOcr", "AssistantVisionWindow",
        "PresenterDevices", "PresenterMedia", "PresenterRemote",
    )]
    probe = Path(__file__).resolve().with_name("AssistantVisionProbe.cs")
    with tempfile.TemporaryDirectory(prefix="vision-", dir=scratch_root()) as work:
        box = Path(work)
        binary = box / "vision.exe"
        compile_cs(binary, [*sources, probe], "/main:ClassEcho.AssistantVisionProbe")
        subprocess.run(
            [binary], check=True, timeout=60, cwd=box,
            env=dict(os.environ, TMP=work, TEMP=work, CLASSECHO_HOME=work),
        )
        check_private_window(client, box, sources, compile_cs)


if __name__ == "__main__":
    main()
