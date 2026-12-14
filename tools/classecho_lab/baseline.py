"""A01: rebuild a clean copy; never use a live ClassEcho home or capture devices."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

from _paths import report_path, scratch_root


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def run(root, evidence, *, preview=False, phase_d=False):
    root = root.resolve(strict=True)
    evidence = report_path(evidence)
    evidence.mkdir(parents=True, exist_ok=True)
    release = root / "release/ClassEcho-1.16.0-win-x64.zip"
    if digest(release) != release.with_suffix(".zip.sha256").read_text().split()[0]:
        raise ValueError("Existing release checksum mismatch")
    files = [
        root / name
        for name in (
            "build.ps1",
            "bundle_notices.py",
            "worker.spec",
            "requirements.txt",
            "Guide.md",
            "README.md",
            "在线转录平台对照.md",
            "DESIGN.md",
        )
    ]
    for folder, patterns in {
        "src": ("*.cs", "*.xaml", "*.ico", "*.manifest"),
        "engine": ("*.py", "catalog.json"),
        "vendor/BouncyCastle-2.7.0": ("*.dll", "LICENSE.md"),
        "vendor/NAudio-1.10.0": ("NAudio.dll",),
        "notices": ("*.txt", "*.md"),
        "tests": ("*.cs", "run_smoke.py"),
    }.items():
        for pattern in patterns:
            files.extend((root / folder).glob(pattern))
    inputs = {p.relative_to(root).as_posix(): digest(p) for p in sorted(files)}
    with tempfile.TemporaryDirectory(dir=scratch_root(), prefix="ce-a01-") as temp:
        box = Path(temp)
        for name, checksum in inputs.items():
            (box / name).parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(root / name, box / name)
            if digest(box / name) != checksum:
                raise ValueError("Source changed during copy")
        env = dict(
            os.environ,
            CLASSECHO_HOME=str(box / "empty"),
            PYTHONUTF8="1",
            TMP=str(box),
            TEMP=str(box),
            UV_CACHE_DIR=str(box / "uv"),
            PYINSTALLER_CONFIG_DIR=str(box / "pyi"),
        )
        with (evidence / "build.log").open("w", encoding="utf8") as log:

            def call(*args):
                subprocess.run(
                    args,
                    cwd=box,
                    env=env,
                    check=True,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )

            # Reuse only the pinned interpreter environment in an isolated copy.
            # No download or writes to ClassEcho's installed packages.
            shutil.copytree(root / ".venv", box / ".venv", ignore=shutil.ignore_patterns("__pycache__"))
            env["UV_OFFLINE"] = "1"
            call("pwsh", "-NoProfile", "-File", box / "build.ps1")
            py = box / ".venv/Scripts/python.exe"
            call(py, "-V")
            call("uv", "pip", "freeze", "--python", py)
            call(box / "dist/ffmpeg.exe", "-version")
            call(box / "dist/engine/worker.exe", "--help")
            sample = box / "fixture.wav"
            call(
                box / "dist/ffmpeg.exe",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "anoisesrc=d=3:c=pink:r=16000:a=0.03:seed=17",
                sample,
            )
            call(
                box / "dist/ffmpeg.exe",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=1280x720:rate=12:duration=5",
                "-i",
                sample,
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-threads",
                "2",
                "-c:a",
                "aac",
                "demo.mkv",
            )
            call(
                box / "dist/ffmpeg.exe",
                "-xerror",
                "-ss",
                "1",
                "-i",
                "demo.mkv",
                "-map",
                "0:v",
                "-map",
                "0:a",
                "-f",
                "null",
                "-",
            )
            call(
                py,
                "-c",
                "import sys;from pathlib import Path;sys.path.insert(0,'tests');"
                "from run_smoke import compile_cs;compile_cs(Path('history.exe').resolve(),"
                "[*Path('src').glob('*.cs'),Path('tests/HistoryProbe.cs')],'/main:ClassEcho.HistoryProbe',"
                "'/resource:src/Theme.xaml,Theme.xaml')",
            )
            call(box / "history.exe", box / "history")
            call(
                py,
                "tests/run_smoke.py",
                "--live",
                "--live-fixture",
                "--speech",
                sample,
                "--models",
                box / "empty_models",
                "--evidence",
                evidence / "smoke",
            )
        archive = evidence / "baseline-sources.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
            for name in inputs:
                z.write(box / name, name)
        result = {
            "original_zip": digest(release),
            "source_archive": digest(archive),
            "files": inputs,
            "rebuilt": {
                name: digest(box / "dist" / name)
                for name in ["ClassEcho.exe", "engine/worker.exe", "NAudio.dll", "ffmpeg.exe", "BouncyCastle.Cryptography.dll"]
            },
            "notices": sorted(
                x.relative_to(box / "dist/notices").as_posix()
                for x in (box / "dist/notices").rglob("*")
                if x.is_file()
            ),
            "capture": "synthetic fixture only; transcription provider mocked",
        }
        if preview:
            stage = "D" if phase_d else "C"
            bundle = evidence / f"ClassEcho-Phase-{stage}-preview-win-x64.zip"
            with zipfile.ZipFile(bundle, "x", zipfile.ZIP_DEFLATED, compresslevel=2) as z:
                for name in ("ClassEcho.exe", "ffmpeg.exe", "NAudio.dll", "BouncyCastle.Cryptography.dll"):
                    z.write(box / "dist" / name, name)
                for folder in ("engine", "notices"):
                    for file in (box / "dist" / folder).rglob("*"):
                        if file.is_file():
                            z.write(file, file.relative_to(box / "dist").as_posix())
                z.write(box / "Guide.md", "新手指引.md")
                z.write(box / "README.md", "使用说明.md")
                z.write(box / "在线转录平台对照.md", "在线转录平台对照.md")
                z.writestr(
                    "预览版说明.txt",
                    f"阶段 {stage} 本地验证版，未签名。请单独解压，勿覆盖正式版。"
                    "课堂服务需平台启用。公共机仅用课堂实录和本人可移动磁盘，独立录音仍写入旧资料库。",
                )
            with zipfile.ZipFile(bundle) as z:
                if z.testzip() or any(
                    hashlib.sha256(z.read(k)).hexdigest() != v for k, v in result["rebuilt"].items()
                ):
                    raise RuntimeError("Preview failed verification")
            result["preview_sha256"] = digest(bundle)
    (evidence / "baseline.json").write_text(json.dumps(result, indent=2), encoding="utf8")
    print(len(files), "inputs, verified", result["original_zip"])


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    p.add_argument("evidence", type=Path)
    p.add_argument("--preview", action="store_true")
    p.add_argument("--phase-d", action="store_true")
    a = p.parse_args()
    run(a.root, a.evidence, preview=a.preview, phase_d=a.phase_d)
