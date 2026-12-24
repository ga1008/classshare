"""Exercise explicit local assistant commands and the original read-only context.

python -B tools/classecho_lab/assistant_intent.py E:/Projects/ClassEcho
Input is synthetic Chinese text. No microphone, account, speaker or server.
"""

import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from _paths import scratch_root


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client", type=Path)
    parser.add_argument("--scenarios", action="store_true", help="Run the multi-turn classroom matrix only")
    args = parser.parse_args()
    if os.name != "nt":
        print("SKIP Windows .NET Framework required")
        return
    client = args.client.resolve(strict=True)
    context = sorted((client / "src").glob("AssistantContext*.cs"))
    active = sorted((client / "src").glob("AssistantIntent*.cs"))
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    with tempfile.TemporaryDirectory(prefix="assistant-intent-", dir=scratch_root()) as work:
        def run(command):
            result = subprocess.run(command, cwd=work, timeout=90, creationflags=subprocess.CREATE_NO_WINDOW,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    env=dict(os.environ, TMP=work, TEMP=work))
            sys.stdout.buffer.write(result.stdout)
            if result.returncode:
                raise SystemExit(result.returncode)
            return result.stdout

        suites = [Path(__file__).resolve().with_name("AssistantIntentProbe.cs"),
                      client / "tests/AssistantContextChecks.cs", client / "tests/AssistantContextScenarios.cs"]
        if args.scenarios:
            suites = [Path(__file__).resolve().with_name("AssistantClassroomProbe.cs")]
        for suite in suites:
            probe = Path(work) / (suite.stem + ".exe")
            run([
                compiler, "/nologo", "/langversion:5", "/platform:x64", "/codepage:65001",
                "/optimize+", "/warnaserror+", "/define:CONTEXT_ONLY", "/r:System.Web.Extensions.dll",
                f"/out:{probe}", *context, *(active if suite.name in ("AssistantIntentProbe.cs", "AssistantClassroomProbe.cs") else []), suite,
            ])
            expected = b"A22 direct text command" if suite.stem == "AssistantContextScenarios" else b"PASS"
            if expected not in run([probe]):
                raise RuntimeError("No result from " + suite.stem)


if __name__ == "__main__":
    main()
