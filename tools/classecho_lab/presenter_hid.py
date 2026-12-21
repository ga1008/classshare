"""Run the 3151:3020 HID descriptor check without subscribing to input.

python -B tools/classecho_lab/presenter_hid.py E:/Projects/ClassEcho
"""

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from _paths import scratch_root


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client", type=Path)
    args = parser.parse_args()
    if os.name != "nt":
        print("SKIP 3151:3020 requires Windows HID")
        return
    src = args.client.resolve(strict=True) / "src"
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    with tempfile.TemporaryDirectory(prefix="presenter-hid-", dir=scratch_root()) as work:
        probe = Path(work) / "probe.exe"

        def run(command):
            result = subprocess.run(
                command, cwd=work, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW,
                env=dict(os.environ, TMP=work, TEMP=work), stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            sys.stdout.buffer.write(result.stdout)
            if result.returncode:
                raise SystemExit(result.returncode)
            return result.stdout

        run([
            compiler, "/nologo", "/platform:x64", "/codepage:65001", f"/out:{probe}",
            *["/r:" + str(compiler.parent / "WPF" / (assembly + ".dll"))
              for assembly in ("PresentationCore", "WindowsBase")],
            src / "PresenterDevices.cs", src / "PresenterMedia.cs", src / "PresenterRemote.cs",
            Path(__file__).resolve().with_name("PresenterHidProbe.cs"),
        ])
        if not run([probe]).startswith((b"PASS ", b"SKIP ")):
            raise RuntimeError("Missing HID probe result")


if __name__ == "__main__":
    main()
