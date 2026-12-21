"""Memory-only speech and interruption checks. Never opens a playback device."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client", type=Path)
    args = parser.parse_args()
    client = args.client.resolve(strict=True)
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    # Test beside the desktop build. SAPI on Windows can reject a voice
    # when the executable is located in a synced/reparse-point directory.
    scratch = client / ".build"
    if scratch.resolve(strict=True).parent != client:
        raise ValueError("Unexpected desktop build directory")
    with tempfile.TemporaryDirectory(prefix="scratch-speaker-", dir=scratch) as directory:
        work = Path(directory)
        player = work / "NAudio.dll"
        shutil.copyfile(client / "vendor/NAudio-1.10.0/NAudio.dll", player)
        probe = work / "probe.exe"
        env = dict(os.environ, TMP=directory, TEMP=directory, CLASSECHO_HOME=directory)
        subprocess.run([
            compiler, "/nologo", "/codepage:65001", "/platform:x64", f"/out:{probe}",
            f"/r:{player}", f"/r:{compiler.parent / 'WPF/WindowsBase.dll'}",
            client / "src/AssistantSpeaker.cs", Path(__file__).resolve().with_name("AssistantSpeakerProbe.cs"),
        ], cwd=work, env=env, check=True, timeout=30)
        subprocess.run([probe], cwd=work, env=env, check=True, timeout=60)


if __name__ == "__main__":
    main()
