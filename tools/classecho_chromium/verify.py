"""Read-only validation of a production installer and its actual compiled idle threshold."""
import argparse
import hashlib
import io
import os
from pathlib import Path
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile


def sha(stream):
    return hashlib.file_digest(stream, "sha256").hexdigest()


def require(valid, what):
    if not valid:
        raise ValueError(what)


def verify(path):
    expected = path.with_suffix(".sha256").read_text("ascii").split()[0]
    with path.open("rb") as stream:
        require(sha(stream) == expected, "package digest")
    manifest = path.with_suffix(".files.txt").read_bytes()
    entries = dict(line.split(" ", 1)[::-1] for line in manifest.decode().splitlines())
    with tempfile.TemporaryDirectory(prefix="ce-verify-") as work, zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        require(len(names) == len(entries) and set(names) == entries.keys(), "archive entries")
        for name in names:
            with archive.open(name) as source:
                require(sha(source) == entries[name], name)
            require(name.casefold().split("/")[-1] not in {"check.exe","test.hash","qa.py","qa.zip","lab.cmd"},
                    "unexpected diagnostic input")
        require("Chromium/msedgewebview2.exe" in entries, "missing browser")
        require("ClassEchoRoom.exe" in entries, "missing classroom shortcut")
        if expected != "81c55261fa306ec9c22384aedaa15a933b981c875dbadc75f56166d56a7a8821":
            require(entries.get("models/small/model.int8.onnx") ==
                    "32e5f17cc9a77d480f8d94bda97b7cc7a40965b6651b35385813f561a74129c8","unexpected model")
            require(entries.get("models/small/tokens.txt") ==
                    "6fed8c6c248516f38e7faa19404b57413e8ce259f1cbc1fa4aebc86eac32fdfd","unexpected tokens")
            require("notices/Zipformer-Apache-2.0.txt" in entries, "model license")
            require(not any(n.startswith("models/") and not n.startswith("models/small/") for n in names),
                    "unexpected model directory")
        require(len(ET.parse(io.BytesIO(archive.read("TaskbarLayout.xml"))).findall(".//{*}DesktopApp")) == 2,
                "taskbar pin list")
        app = archive.read("ClassEcho.exe")
        for encoding in ("utf-8","utf-16le"):
            require("127.0.0.1:17436".encode(encoding) not in app,"QA transport in production")
        require("https://guardianangel.net.cn".encode("utf-16le") in app, "missing platform")
        for name in names:
            if "/" not in name and (name.endswith(".dll") or name == "ClassEcho.exe"):
                archive.extract(name,work)
        # Load the actual Framework assembly without starting the application.
        script = r"""
$ErrorActionPreference='Stop'
$asm=[Reflection.Assembly]::LoadFrom((Join-Path $env:CE_TEST_DIR 'ClassEcho.exe'))
if($asm.GetName().Version -ge [Version]"1.19.0.0") {
    $lock=$asm.GetType('ClassEcho.StudyBrowser',$true).GetMethod('LockMode',[Reflection.BindingFlags]'NonPublic,Static')
    foreach($launch in @(@($false,$false,'logout'),@($true,$false,'unlock'),@($false,$true,'recordingLock'),@($true,$true,'unlock'))){
        if($lock.Invoke($null,@($launch[0],$launch[1])) -ne $launch[2]){throw 'Recording idle guard failed'}
    }
}
$method=$asm.GetType('ClassEcho.StudyBrowser',$true).GetMethod('IdleDue',[Reflection.BindingFlags]'NonPublic,Static')
foreach($pair in @(@(1799999,0,$false),@(1800000,0,$true),@(1800001,0,$true),
                   @(3,4294967294,$false),@(1799998,4294967294,$true))){
    $result=$method.Invoke($null,@([uint32]$pair[0],[uint32]$pair[1]))
    if ($result -ne $pair[2]) {throw 'Idle threshold or clock rollover failed'}
}
"""
        subprocess.run(["powershell.exe","-NoProfile","-NonInteractive","-STA","-Command",script],check=True,
                       env=dict(os.environ,CE_TEST_DIR=work))
    print(f"{len(entries)} verified. Production origin, shortcut targets, idle boundary and wrap checks passed. {expected}")


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("installer",type=Path)
    verify(parser.parse_args().installer)
