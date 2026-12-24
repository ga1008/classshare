"""Build the two optional, unregistered companion artifacts alongside the teacher ZIP."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile
import zipfile

from build import ASSEMBLY_VERSION, FW, HERE, SOURCE, digest


def bundle(dest, names):
    with zipfile.ZipFile(dest, "x", compression=zipfile.ZIP_DEFLATED) as z:
        for item in names:
            z.write(item, item.name)
    with zipfile.ZipFile(dest) as z:
        assert z.testzip() is None
    dest.with_suffix(".sha256").write_text(digest(dest)+"  "+dest.name+"\n",encoding="ascii")
    print(dest.name, digest(dest))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("client", type=Path)
    p.add_argument("out", type=Path)
    args = p.parse_args()
    out = args.out.resolve()
    src = args.client.resolve(strict=True)
    version = ASSEMBLY_VERSION.rsplit(".",1)[0]
    ext = json.loads((SOURCE/"manifest.json").read_text(encoding="utf8"))
    subprocess.run(["node", HERE.parent/"classecho_lab/companion/contracts.mjs"],check=True)
    teacher = out/f"ClassEcho-Teacher-{version}-x64.zip"
    if digest(teacher)!=teacher.with_suffix(".sha256").read_text().split()[0]:
        raise ValueError("Build and verify the matching teacher package first")
    host = out/f"ClassEcho-Host-{version}-x64.zip"
    extension = out/f"ClassEcho-Extension-{ext['version']}.zip"
    if any(f.exists() for dest in (host,extension) for f in (dest,dest.with_suffix(".sha256"))):
        raise FileExistsError("Use an empty companion output location")
    with tempfile.TemporaryDirectory(prefix="ce-host-") as tmp:
        exe = Path(tmp)/"ClassEchoHost.exe"
        meta = Path(tmp)/"version.cs"
        meta.write_text(f'[assembly:System.Reflection.AssemblyVersion("{ASSEMBLY_VERSION}")]',encoding="ascii")
        subprocess.run([FW/"csc.exe","/nologo","/platform:x64","/target:exe","/optimize+",
                        "/r:System.Web.Extensions.dll","/out:"+str(exe),meta,
                        src/"src/CompanionWire.cs",src/"bridge/Host.cs"],check=True)
        bundle(host,[exe,src/"bridge/Register-Companion.ps1"])
    bundle(extension,[SOURCE/f for f in ("manifest.json","validation.js","worker.js")])


if __name__ == "__main__":
    main()
