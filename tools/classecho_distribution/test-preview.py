"""Windows preview QA on locally built packages only. /a extracts an administrative image."""
import argparse
import ctypes as ct
import json
import os
from pathlib import Path
import subprocess
import tempfile

from installer import digest
from verify import require, verify


def costing(path, scope, block=None):
    api = ct.WinDLL("msi")
    api.MsiSetInternalUI(2, None)
    h = ct.c_uint()
    require(not api.MsiOpenPackageExW(str(path), 1, ct.byref(h)), "Open MSI")
    try:
        for action in ("FindRelatedProducts", "AppSearch", "LaunchConditions", "CostInitialize",
                       "FileCost", "CostFinalize"):
            if block and action == "LaunchConditions":
                require(not api.MsiSetPropertyW(h, block, "1"), block)
                require(api.MsiDoActionW(h, action) != 0, "Condition ignored: " + block)
                return
            require(not api.MsiDoActionW(h, action), action)
        buf, size = ct.create_unicode_buffer(1024), ct.c_uint(1024)
        require(not api.MsiGetPropertyW(h, "ceDir", buf, ct.byref(size)), "Directory")
        expected = (Path(os.environ["ProgramFiles"]) / "ClassEchoCampus" if scope == "campus"
                    else Path(os.environ["LOCALAPPDATA"]) / "ClassEchoPersonal")
        require(Path(buf.value) == expected, "MSI cost path")
    finally:
        api.MsiCloseHandle(h)


def test(folder, sha256, tmp):
    meta = json.loads((folder / "release.json").read_bytes())
    msi = folder / meta["file"]
    require(msi.parent == folder and digest(msi) == sha256.upper() and not meta["publisher"], "Preview hash")
    verify(folder, tmp / "audit")
    for prop in (None, "NEWPRODUCTS", "OTHEREDITION", "CERTIFIED"):
        costing(msi, meta["scope"], prop)
    print("Windows Installer costing, downgrade, duplicate edition and signed-install guards OK")
    image = tmp / "image"
    subprocess.run(["msiexec.exe", "/a", str(msi), "/qn", "/norestart", "TARGETDIR=" + str(image)],
                   check=True, timeout=180)
    app = next(image.rglob("ClassEcho.exe"))
    contents = json.loads((folder / "contents.json").read_bytes())
    for record in contents.values():
        require(digest(app.parent / record["file"]) == record["sha256"], "Image " + record["file"])
    print("Administrative extraction OK", len(contents))
    env = dict(os.environ)
    env.pop("PSMODULEPATH", None)
    for script, args in [("test-profile", [app, meta["scope"], meta["version"]]), ("test-update", [folder])]:
        if script == "test-update" and meta["scope"] != "personal":
            continue
        for name in (script, "sign", "update"):
            (tmp / (name + ".ps1")).write_bytes(Path(__file__).with_name(name + ".ps1").read_bytes())
        subprocess.run(["powershell.exe", "-STA", "-NoProfile", "-NonInteractive", "-File",
                        tmp / (script + ".ps1"), *args], env=env, check=True, timeout=50)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("sha256")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="ce-qa-", dir=Path(os.environ["LOCALAPPDATA"]) / "Temp") as temp:
        test(args.folder.resolve(), args.sha256, Path(temp))
