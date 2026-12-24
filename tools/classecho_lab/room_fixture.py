"""Compile-time desktop doubles only. The test desktop is never the interactive one."""
from pathlib import Path


def desk_sources(client, scratch):
    files = sorted(client.glob("src/*.cs"))
    guard = client / "src/RoomPrivacy.cs"
    if guard not in files:
        return files
    code = guard.read_text("utf-8-sig")
    start = code.index("    internal static bool Interactive(){")
    end = code.index("    static event Action masking;", start)
    code = code[:start] + """    internal static bool LabInteractive=true,LabAffinity=true;
    internal static bool Interactive(){return LabInteractive;}
    static bool ReadFixture(out uint value){value=LabAffinity?0x11u:0;return LabAffinity;}
""" + code[end:]
    for before, after in [
        ("LiveOverlay.Exclude(handle,true)", "LabAffinity"),
        ("GetWindowDisplayAffinity(handle,out flags)", "ReadFixture(out flags)"),
    ]:
        if code.count(before) != 1:
            raise ValueError("Review display fixture")
        code = code.replace(before, after)
    target = Path(scratch) / "DisplayFixture.cs"
    target.write_text(code, "utf8")
    files[files.index(guard)] = target
    return files
