"""R4 wire contract: python -B tools/classecho_lab/assistant_insights.py E:/Projects/ClassEcho

Only the isolated backend test worker creates a DB or imports the app. Runtime
data passes to the compiled client through stdin, never via URL or disk.
"""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


PASS = b"PASS R4 AssistantInsights.Read"


def run_probe(client, frames):
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    source = (Path(client) / "src/AssistantInsights.cs").resolve(strict=True)
    suite = Path(__file__).with_name("AssistantInsightsProbe.cs").resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="ce-r4-insights-") as work:
        def run(command, payload=b""):
            result = subprocess.run(command, cwd=work, input=payload, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW,
                                    env=dict(os.environ, TEMP=work, TMP=work))
            if result.returncode:
                raise RuntimeError(result.stdout.decode("utf-8", errors="replace"))
            return result.stdout

        exe = Path(work) / "AssistantInsightsProbe.exe"
        run([compiler, "/nologo", "/langversion:5", "/platform:x64", "/codepage:65001",
             "/optimize+", "/warnaserror+", "/r:System.Web.Extensions.dll", f"/out:{exe}", source, suite])
        output = run([exe], json.dumps(frames, ensure_ascii=True).encode("ascii"))
        if PASS not in output:
            raise RuntimeError("ClassEcho contract probe did not complete")
        print(output.decode("utf-8").strip(), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("Requires Windows .NET Framework")
    repo = Path(__file__).resolve().parents[2]
    command = [sys.executable, "-B", "tools/test_backend.py", "--pattern", "test_classecho_insights.py"]
    if args.report:
        command.extend(["--report", str(args.report.resolve())])
    env = dict(os.environ, LANSHARE_ASSISTANT_INSIGHTS_CLIENT=str(args.client.resolve(strict=True)))
    result = subprocess.run(command, cwd=repo, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    sys.stdout.buffer.write(result.stdout)
    if result.returncode:
        raise SystemExit(result.returncode)
    if PASS not in result.stdout:
        raise RuntimeError("The optional Windows test was skipped")


if __name__ == "__main__":
    main()
