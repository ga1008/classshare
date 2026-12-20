"""Read-only offline audit. Never invokes an MSI install action."""
import ctypes as ct
import json
import msilib as m
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from installer import BROWSERS, HOST, OWNER, digest, upgrade


def require(check, detail):
    if not check:
        raise ValueError(detail)


def extract(path, dest):
    api = ct.WinDLL("msi")
    db, view, row = ct.c_uint(), ct.c_uint(), ct.c_uint()

    def ok(code):
        if code:
            raise OSError(code, "MSI stream")

    try:
        ok(api.MsiOpenDatabaseW(str(path), None, ct.byref(db)))
        query = "SELECT @Data@ FROM @_Streams@ WHERE @Name@='files.cab'".replace("@", chr(96))
        ok(api.MsiDatabaseOpenViewW(db, query, ct.byref(view)))
        ok(api.MsiViewExecute(view, 0))
        ok(api.MsiViewFetch(view, ct.byref(row)))
        buf = ct.create_string_buffer(256 * 1024)
        with (dest / "media.cab").open("xb") as out:
            while True:
                count = ct.c_uint(len(buf))
                ok(api.MsiRecordReadStream(row, 1, buf, ct.byref(count)))
                if count.value == 0:
                    break
                out.write(buf.raw[:count.value])
    finally:
        for h in [row, view, db]:
            if h.value:
                api.MsiCloseHandle(h)
    folder = dest / "files"
    folder.mkdir()
    subprocess.run([str(Path(os.environ["SystemRoot"]) / "System32/expand.exe"), "-F:*",
                    str(dest / "media.cab"), str(folder)], check=True, stdout=subprocess.DEVNULL)
    return folder


def audit(db, meta, contents):
    def rows(table, fields):
        columns = ", ".join(chr(96) + k + chr(96) for k in fields.split())
        view = db.OpenView("SELECT " + columns + " FROM " + chr(96) + table + chr(96))
        view.Execute(None)
        data = []
        while rec := view.Fetch():
            data.append(tuple(rec.GetString(i+1) for i in range(rec.GetFieldCount())))
        view.Close()
        return data

    props = dict(rows("Property", "Property Value"))
    scope = meta["scope"]
    machine = scope == "campus"
    require(scope in ("personal", "campus"), "Scope")
    require(props["UpgradeCode"] == upgrade(scope) == meta["upgrade"] and props["ProductVersion"] == meta["version"]
            and props["CE_SCOPE"] == scope and props.get("ALLUSERS") == ("1" if machine else None), "MSI identity")
    require(db.GetSummaryInformation(0).GetProperty(m.PID_WORDCOUNT) == (2 if machine else 10), "Elevation")
    require(not rows("CustomAction", "Action"), "Custom actions")
    seq = {k: int(v) for k, v in rows("InstallExecuteSequence", "Action Sequence")}
    require(seq["FindRelatedProducts"] < seq["LaunchConditions"] < seq["InstallInitialize"] <
            seq["RemoveExistingProducts"] < seq["ProcessComponents"] < seq["InstallFiles"] <
            seq["InstallFinalize"], "Rollback sequence")
    require(len(rows("Upgrade", "UpgradeCode")) == 2, "Upgrade rules")
    require(len(rows("Shortcut", "Shortcut")) == 2, "Shortcuts")
    registry = rows("Registry", "Root Key Name Value")
    require({row[0] for row in registry} == ({"2"} if machine else {"1"}), "Registry scope")
    keys = {row[1] for row in registry}
    require(keys == {OWNER} | {"Software\\" + BROWSERS[b] + "\\NativeMessagingHosts\\" + HOST
                                for b in meta["browsers"]}, "Registry permissions")
    dirs = {d: (p, n.split("|")[-1]) for d, p, n in rows("Directory", "Directory Directory_Parent DefaultDir")}
    require(dirs["ceDir"][0] == ("ProgramFiles64Folder" if machine else "LocalAppDataFolder"), "Wrong path")
    comps = dict(rows("Component", "Component Directory_"))
    paths = {}
    for key, comp, name in rows("File", "File Component_ FileName"):
        path, d = name.split("|")[-1], comps[comp]
        while d != "ceDir":
            d, part = dirs[d]
            path = part + "/" + path
        paths[key] = path
    require(paths == {k: item["file"] for k, item in contents.items()}, "File tree")
    if meta["browsers"]:
        require(meta["publisher"], "Unsigned bridge")
        reg = {name: value for _, key, name, value in registry if key == OWNER}
        for name in ("ClassEcho.exe", "ClassEchoHost.exe"):
            key = next(k for k, v in paths.items() if v == name)
            require(reg[name + ".sha256"] == contents[key]["sha256"], "Peer identity")
    if not meta["publisher"]:
        require("ClassEchoUpdate.ps1" not in paths.values() and HOST + ".json" not in paths.values(),
                "Preview must be standalone")
    return paths


def verify(out, dest):
    dest.mkdir()
    meta = json.loads((out / "release.json").read_bytes())
    contents = json.loads((out / "contents.json").read_bytes())
    msi = out / meta["file"]
    require(msi.parent == out and digest(msi) == meta["sha256"] and msi.stat().st_size == meta["size"], "MSI hash")
    db = m.OpenDatabase(str(msi), m.MSIDBOPEN_READONLY)
    try:
        paths = audit(db, meta, contents)
    finally:
        db.Close()
    folder = extract(msi, dest)
    require({p.name for p in folder.iterdir()} == set(contents), "Cabinet members")
    for key, item in contents.items():
        require(digest(folder / key) == item["sha256"], item["file"])
        if paths[key] == HOST + ".json":
            host = json.loads((folder / key).read_bytes())
            require(set(host["allowed_origins"]) == {"chrome-extension://" + k + "/" for k in meta["browsers"].values()}
                    and host["path"] == "ClassEchoHost.exe", "Extension allowlist")
    with zipfile.ZipFile(out / "ClassEcho-store.zip") as z:
        manifest = json.loads(z.read("manifest.json"))
        require("key" not in manifest and "update_url" not in manifest and z.testzip() is None and
                manifest["permissions"] == ["nativeMessaging"] and
                set(z.namelist()) == {"manifest.json", "worker.js", "validation.js", *manifest["icons"].values()},
                "Extension package")
    print("Verified", len(contents), "files, MSI scope/upgrade, registry, shortcuts, store archive")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="ce-verify-", dir=Path(os.environ["LOCALAPPDATA"]) / "Temp") as tmp:
        verify(Path(sys.argv[1]).resolve(), Path(tmp) / "verify")
