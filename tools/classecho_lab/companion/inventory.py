"""Produce a content inventory for a local run. Never inspect classroom data or browser profiles."""
import argparse
import hashlib
import json
import platform
import subprocess
import sys
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from _paths import REPO, report_path


def sha(f):
    with f.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()


def cmd(*args):
    return subprocess.check_output(args,cwd=REPO,encoding="utf8").strip()


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("ce",type=Path)
    p.add_argument("reference",type=Path)
    p.add_argument("release",type=Path)
    p.add_argument("out",type=Path)
    a=p.parse_args()
    files={}
    def collect(name,root,patterns):
        for pattern in patterns:
            for f in sorted(root.glob(pattern)):
                if f.is_file():files[name+"/"+f.relative_to(root).as_posix()]=sha(f)
    collect("reference",a.reference,["extension/*.js","extension/manifest.json","desktop/Host.cs","desktop/bridge.py"])
    collect("desktop",a.ce,["src/*","bridge/*","build.ps1","Guide.md","requirements.txt","vendor/*/*.dll"])
    collect("release",a.release,["ClassEcho-*.zip","ClassEcho-M*-win-x64/*.exe","ClassEcho-M*-win-x64/*.ps1"])
    collect("platform",REPO,["classroom_app/services/classecho*.py","classroom_app/db/schema_classecho.py",
        "classroom_app/db/sessions.py","classroom_app/routers/classecho.py","classroom_app/schemas/classecho.py","classroom_app/routers/ui_parts/classroom.py",
        "templates/classroom_main_v4.html","frontend/src/islands/classroom-workspace.tsx","static/css/classroom_workspace.css",
        "extensions/classecho/*","static/js/classecho_companion.js","static/js/classroom_page.js","package*.json",
        "static/js/classroom_snapshot.js","static/js/classroom_interactions.js","static/js/classecho_quiz.js","static/js/classroom_polls.js","static/js/api.js",
        "classroom_app/routers/polls.py","classroom_app/routers/classroom_interactions.py","classroom_app/services/conditional_response.py",
        "classroom_app/routers/software_tools.py","static/js/software_tools.js","templates/software_tools.html",
        "tools/software_library_probe.cjs","tools/classecho_lab/resource*.py",
        "tests/test_conditional_response.py","tools/classecho_lab/m3_*.py",
        "tests/test_classecho*.py","tools/classecho_lab/companion/*","tools/classecho_lab/phase_b*.py","tools/classecho_lab/*Probe.cs",
        "tools/classecho_lab/classecho-*.patch","docs/classecho-companion-v1.json"])
    report=dict(head=cmd("git","rev-parse","HEAD"),files=files,system=platform.platform(),python=platform.python_version(),
                node=cmd("node","-v"),playwright=cmd("node","-p","require('playwright/package.json').version"),
                policy=dict(installed="unknown",test="temporary Chromium profile, private WPF desktop, lab host, HKCU only"),
                server=dict(database="synthetic",CLASSECHO_ENABLED=True,CLASSECHO_COMPANION_READ=True))
    report_path(a.out).write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf8")
    print(len(files),"hashes")
