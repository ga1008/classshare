"""Exercise both password login forms, shared hints and a simulated C: rollback.
python -B tools/classecho_lab/remember_user.py E:/Projects/ClassEcho --report .codex-temp/evidence/remember-user

All HTTP, station state, identifiers and passwords are synthetic. The probe runs
on its own private desktop with a disposable local, non-synced data directory.
"""

import argparse
import os
import runpy
import shutil
import subprocess
import tempfile
from pathlib import Path

from _paths import report_path

HERE = Path(__file__).resolve().parent
BROWSER = HERE.parent / "classecho_chromium"


def isolate(source, box, substitutions):
    code = source.read_text(encoding="utf8")
    for marker, replacement in substitutions:
        if code.count(marker) != 1:
            raise RuntimeError("Review isolation for " + source.name)
        code = code.replace(marker, replacement)
    path = box / source.name
    path.write_text(code, encoding="utf8")
    return path


def run(client, report=None):
    compile_cs = runpy.run_path(str(client / "tests/run_smoke.py"))["compile_cs"]
    sdk = runpy.run_path(str(BROWSER / "build.py"))["SDK"]
    scratch = client / ".build"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="scratch-remember-", dir=scratch) as work:
        box = Path(work)
        private = box / "private.exe"
        compile_cs(private, [client / "tests/PrivateDesktop.cs"])
        files = sorted((client / "src").glob("*.cs")) + [HERE / "RememberUserProbe.cs"]
        source = client / "src/ClassroomApi.cs"
        files[files.index(source)] = isolate(source, box, [
            ('const string Origin="https://guardianangel.net.cn";', 'const string Origin="http://127.0.0.1:1";'),
            ("return Task.Run(()=>Send(route,body,token,method));", "return RememberUserProbe.Mock(route,body);"),
        ])
        opts = ["/main:ClassEcho.RememberUserProbe", "/target:winexe", "/optimize+", "/resource:src/Theme.xaml,Theme.xaml"]
        for stage in ("native", "station"):
            if stage == "station":
                files.append(BROWSER / "Browser.cs")
                files.append(isolate(BROWSER / "Station.cs", box, [
                    ("Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData)",
                     'Environment.GetEnvironmentVariable("SYNTHETIC_C_DRIVE")')
                ]))
                opts.append("/define:CE_BROWSER;CE_CAMPUS")
                for name in ("Core", "Wpf"):
                    lib = sdk / f"lib/net462/Microsoft.Web.WebView2.{name}.dll"
                    shutil.copyfile(lib, box / lib.name)
                    opts.append("/r:" + str(lib))
                # The original station key has been lost in a simulated rollback.
                restored = box / "C/ClassEchoStation"
                restored.mkdir(parents=True)
                (restored / "configured").write_bytes(b"1")
            exe = box / (stage + ".exe")
            compile_cs(exe, files, *opts)
            process = subprocess.run(
                [private, exe], cwd=box, creationflags=subprocess.CREATE_NO_WINDOW,
                env=dict(os.environ, TMP=work, TEMP=work, CLASSECHO_HOME=str(box / "persistent-storage"),
                         SYNTHETIC_C_DRIVE=str(box / "C")),
            )
            results = box / "result.txt"
            summary = results.read_text(encoding="utf8") if results.exists() else ""
            print(summary)
            if report:
                dest = report_path(report)
                dest.mkdir(parents=True, exist_ok=True)
                for item in [*box.glob("*.png"), results]:
                    if item.exists():
                        shutil.copyfile(item, dest / item.name)
            process.check_returncode()
            if not summary.splitlines() or summary.splitlines()[-1] != "PASS " + stage:
                raise RuntimeError("Incomplete " + stage + " verification")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client", type=Path)
    parser.add_argument("--report")
    args = parser.parse_args()
    run(args.client.resolve(strict=True), args.report)
