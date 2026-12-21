"""Exercise the encrypted local to-do handoff on a private Windows desktop."""

import argparse
import os
from pathlib import Path
import runpy
import subprocess
import tempfile

from _paths import scratch_root


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client", type=Path)
    args = parser.parse_args()
    if os.name != "nt":
        raise SystemExit("Windows .NET Framework x64 required")
    root = args.client.resolve(strict=True)
    build = runpy.run_path(str(root / "tests/run_smoke.py"))["compile_cs"]
    with tempfile.TemporaryDirectory(prefix="todo-", dir=scratch_root()) as temp:
        work = Path(temp)
        private, probe = work / "private.exe", work / "todo.exe"
        build(private, [root / "tests/PrivateDesktop.cs"])
        build(probe, [
            *sorted((root / "src").glob("*.cs")), Path(__file__).resolve().with_name("AssistantTodoProbe.cs"),
        ], "/main:ClassEcho.AssistantTodoProbe", "/optimize+", "/resource:src/Theme.xaml,Theme.xaml")
        result = subprocess.run(
            [private, probe], cwd=work, timeout=175, creationflags=subprocess.CREATE_NO_WINDOW,
            env=dict(os.environ, CLASSECHO_HOME=str(work / "empty"), TMP=temp, TEMP=temp),
        )
        print((work / "todo-results.txt").read_text(encoding="utf-8-sig"))
        result.check_returncode()


if __name__ == "__main__":
    main()
