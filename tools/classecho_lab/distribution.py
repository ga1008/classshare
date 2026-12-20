"""Per-user installer regression. Disposable local tree, no global registration."""
import argparse
import hashlib
import os
import json
from pathlib import Path
import subprocess
import tempfile
import zipfile

from _paths import report_path


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def exercise(manager, previous, current, parent):
    history = []
    root = parent / "ClassEchoManaged"
    pointer = root / "active.json"

    def call(action, package=None, *extra, failure=None):
        args = ["powershell.exe", "-NoProfile", "-NonInteractive", "-File", str(manager),
                "-Parent", str(parent), "-Action", action]
        if package:
            args += ["-Package", str(package), "-Sha256", digest(package)]
        args.extend(extra)
        # Windows PowerShell must discover its own modules, even when invoked from pwsh 7.
        env = {k:v for k,v in os.environ.items() if k.upper() != "PSMODULEPATH"}
        result = subprocess.run(args, capture_output=True, timeout=150, env=env)
        msg = (result.stderr + result.stdout).decode("utf-8", errors="replace")
        if failure:
            assert result.returncode and failure in msg, msg[:1000]
        else:
            assert not result.returncode, msg[:1000]
        history.append([action, failure or "ok"])

    def active(expect):
        versions = json.loads(pointer.read_bytes())["versions"]
        assert versions[0]["archive"] == digest(expect)
        path = root / versions[0]["id"]
        with zipfile.ZipFile(expect) as z:
            assert len(z.namelist()) > 100
            for name in z.namelist():
                assert z.read(name) == (path / name).read_bytes()
        return path

    protected = parent / "personal"
    protected.write_bytes(b"fixture")
    root.mkdir()
    unknown = root / "foreign"
    unknown.write_bytes(b"unrelated")
    call("Install", previous, failure="Unknown installation")
    assert unknown.read_bytes() == b"unrelated"
    unknown.unlink()
    call("Install", previous)
    active(previous)
    call("Install", previous)
    call("Rollback", failure="No previous version")
    call("Install", None, "-Package", str(current), "-Sha256", "1"*64, failure="checksum mismatch")
    broken = parent / "broken.zip"
    for entry, error in [("../external", "Invalid archive entry"), ("ClassEcho.exe","Incomplete package")]:
        with zipfile.ZipFile(broken, "w") as z:
            z.writestr(entry,b"fixture")
        call("Install", broken, failure=error)
    assert not (parent / "external").exists()
    call("Install", current, "-Publisher", "1"*40, failure="Publisher mismatch")
    active(previous)
    call("Install", current, "-Compact")
    path = active(current)
    call("Verify", None, "-Sha256", digest(current))
    call("CheckPublisher", None, "-Publisher", "1"*40, failure="Publisher mismatch")
    call("Rollback")
    active(previous)
    call("Rollback")
    active(current)
    extra = path / "user.txt"
    extra.write_bytes(b"keep")
    call("Uninstall", failure="Unexpected or modified")
    assert extra.read_bytes() == b"keep"
    extra.unlink()
    exe = path / "ClassEcho.exe"
    data = exe.read_bytes()
    exe.write_bytes(data[:-1])
    call("Verify", failure="Unexpected or modified")
    exe.write_bytes(data)
    call("Uninstall")
    assert not root.exists() and protected.read_bytes() == b"fixture"
    return {"cases":history, "zip":digest(current), "previous":digest(previous)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for arg in ("manager", "previous", "current", "output"):
        parser.add_argument(arg,type=Path)
    args = parser.parse_args()
    out = report_path(args.output)
    # Real unmanaged NTFS directory. The synced checkout uses cloud reparse points.
    with tempfile.TemporaryDirectory(dir=Path(os.environ["LOCALAPPDATA"])/"Temp",prefix="ce-install-") as temp:
        data = exercise(args.manager, args.previous, args.current, Path(temp).resolve())
    out.write_text(json.dumps(data,indent=2))
    print(len(data["cases"]), "checks")
