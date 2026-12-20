"""x64 MSI generation. Python 3.12 on Windows is a build dependency only."""
import hashlib
import uuid
from pathlib import Path

import msilib as m
from msilib import schema, sequence

OWNER = r"Software\LanShare\ClassEcho\ManagedV1"
HOST = "cn.lanshare.classecho.v1"
BROWSERS = {"edge": r"Microsoft\Edge", "chrome": r"Google\Chrome"}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest().upper()


def guid(key):
    return "{" + str(uuid.uuid5(uuid.NAMESPACE_URL, "https://guardianangel.net.cn/ce/" + key)).upper() + "}"


def upgrade(scope):
    return guid(scope + "/upgrade")


def build(stage, target, scope, version, browsers, certified):
    if not m.AMD64:
        raise RuntimeError("Build with 64-bit CPython 3.12")
    machine = scope == "campus"
    root = 2 if machine else 1
    product = "ClassEcho " + scope.title() + ("" if certified else " Preview")
    db = m.init_database(str(target), schema, product, m.gen_uuid(), version, "LanShare")
    summary = db.GetSummaryInformation(4)
    summary.SetProperty(m.PID_PAGECOUNT, 500)
    summary.SetProperty(m.PID_WORDCOUNT, 2 if machine else 10)
    summary.Persist()
    del summary

    def put(table, *rows):
        m.add_data(db, table, list(rows))

    base = "ProgramFiles64Folder" if machine else "LocalAppDataFolder"
    folder = "ClassEchoCampus" if machine else "ClassEchoPersonal"
    put("Directory", ("TARGETDIR", None, "SourceDir"), (base, "TARGETDIR", "."),
        ("ProgramMenuFolder", "TARGETDIR", "."), ("DesktopFolder", "TARGETDIR", "."),
        ("ceDir", base, "CE" + scope[:6].upper() + "|" + folder))
    put("Feature", ("Main", None, product, None, 1, 1, None, 0))
    put("Property", ("UpgradeCode", upgrade(scope)), ("CE_SCOPE", scope),
        ("CE_RELEASE", "signed" if certified else "preview"), ("REBOOT", "ReallySuppress"),
        ("MSIRESTARTMANAGERCONTROL", "Disable"), ("ARPNOMODIFY", "1"))
    if machine:
        put("Property", ("ALLUSERS", "1"))
    put("Upgrade", (upgrade(scope), None, version, None, 0, None, "OLDPRODUCTS"),
        (upgrade(scope), version, None, None, 258, None, "NEWPRODUCTS"))
    put("LaunchCondition", ("Installed OR NOT NEWPRODUCTS", "The same or a newer version is installed."),
        ('Installed OR (VersionNT64 AND (VersionNT >= 1000 OR WINMAJOR = "#10"))', "Windows 10/11 x64 required."),
        ("Installed OR " + ('(ALLUSERS = "1" AND Privileged)' if machine else "NOT ALLUSERS"),
         "Wrong installation context. Use the correct edition."))
    secure = ["OLDPRODUCTS", "NEWPRODUCTS", "WINMAJOR"]
    put("AppSearch", ("WINMAJOR", "WindowsMajor"))
    put("RegLocator", ("WindowsMajor", 2, r"Software\Microsoft\Windows NT\CurrentVersion",
                       "CurrentMajorVersionNumber", 18))

    def search(prop, hive, key, name, condition, message, kind=18):
        secure.append(prop)
        put("AppSearch", (prop, prop))
        put("RegLocator", (prop, hive, key, name, kind))
        put("LaunchCondition", ("Installed OR " + condition, message))

    search("OTHEREDITION", 3-root, OWNER, "Version", "NOT OTHEREDITION",
           "Another ClassEcho edition is installed on this computer.")
    if not certified:
        search("CERTIFIED", root, OWNER, "Publisher", "NOT CERTIFIED",
               "A preview cannot replace a signed installation.")
    if browsers:
        secure.append("LASTHOST")
        put("AppSearch", ("LASTHOST", "LASTHOST"))
        put("RegLocator", ("LASTHOST", root, OWNER, "Manifest", 18))
    for browser in browsers:
        key = "Software\\" + BROWSERS[browser] + "\\NativeMessagingHosts\\" + HOST
        conflict = "Remove the previous ClassEcho native host registration first."
        for hive in [1, 2]:
            for kind in [2, 18]:
                prop = "HOST" + browser.upper() + str(hive) + str(kind)
                # Both WOW64 registry views can refer to the same key on HKCU.
                test = "NOT " + prop
                if hive == root:
                    test += " OR (OLDPRODUCTS AND LASTHOST AND " + prop + " ~= LASTHOST)"
                search(prop, hive, key, None, "(" + test + ")", conflict, kind)
    put("Property", ("SecureCustomProperties", ";".join(secure)))
    for name in sequence.tables:
        actions = []
        for action, condition, order in getattr(sequence, name):
            if order < 0:
                continue
            if action == "LaunchConditions":
                order = 450
            elif action == "RemoveExistingProducts":
                order, condition = 1510, "OLDPRODUCTS"
            actions.append((action, condition, order))
        put(name, *actions)

    paths, components, files, entries = {stage: "ceDir"}, [], [], []
    for n, path in enumerate(sorted(stage.rglob("*")), 1):
        parent = paths[path.parent]
        if not path.name.isascii() or "|" in path.name:
            raise ValueError(path.name)
        if path.is_dir():
            paths[path] = "D%d" % n
            put("Directory", (paths[path], parent, "D%07d|%s" % (n, path.name)))
            continue
        rel = path.relative_to(stage).as_posix()
        comp, f = "C%d" % n, "F%d" % n
        if rel == "ClassEcho.exe":
            main, app = comp, f
        components.append((comp, guid(scope + "/" + rel.lower()), parent, 256, None, f))
        entries.append((str(path), f))
        files.append((f, comp, "F%07d.BIN|%s" % (n, path.name), path.stat().st_size,
                      None, None, 512, len(entries)))
    put("Component", *components)
    put("FeatureComponents", *(("Main", row[0]) for row in components))
    put("File", *files)
    reg = [(root, OWNER, "Version", version), (root, OWNER, "Scope", scope)]
    if certified:
        reg.append((root, OWNER, "Publisher", certified))
    if browsers:
        reg.append((root, OWNER, "Manifest", "[ceDir]" + HOST + ".json"))
        for name in ("ClassEcho.exe", "ClassEchoHost.exe"):
            reg.extend([(root, OWNER, name, "[ceDir]" + name),
                        (root, OWNER, name + ".sha256", digest(stage / name))])
        for browser in browsers:
            key = "Software\\" + BROWSERS[browser] + "\\NativeMessagingHosts\\" + HOST
            reg.append((root, key, None, "[ceDir]" + HOST + ".json"))
    put("Registry", *(("R%d" % i, *row, main) for i, row in enumerate(reg)))
    for name, location in [("Classroom", "DesktopFolder"), ("Start", "ProgramMenuFolder")]:
        put("Shortcut", (name, location, "CLASSECH|" + product, main, "[#" + app + "]",
                         "--classroom" if name == "Classroom" else None,
                         product, None, None, None, 1, "ceDir"))
    cab = stage.parent / (target.stem + ".cab")
    m.FCICreate(str(cab), entries)
    put("Media", (1, len(entries), None, "#files.cab", None, None))
    m.add_stream(db, "files.cab", str(cab))
    db.Commit()
    db.Close()
    return {f: {"file": str(Path(p).relative_to(stage).as_posix()), "sha256": digest(Path(p))}
            for p, f in entries}
