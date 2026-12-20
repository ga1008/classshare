"""Offline QA for store IDs and MSI registration. Builds throwaway tables, never registers a host."""
import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace

import msilib as m
from installer import HOST, build, upgrade
from package import validate
from verify import audit, extract, require


def test(tmp):
    config = dict(version="1.18.2", publisher="B"*40, edge="b"*32, chrome="a"*32,
                  feed="https://lab.invalid/ce", timestamp="https://lab.invalid/tsa")
    ids = validate(SimpleNamespace(**config))
    for invalid in (dict(edge=""), dict(chrome="a"*33), dict(edge="</script>"), dict(publisher=None),
                    dict(feed="https://x/y/../../a"), dict(feed="http://local"), dict(timestamp=None),
                    dict(publisher="0"), dict(version="256.2.3"), dict(version="1.2.03")):
        try:
            validate(SimpleNamespace(**(config | invalid)))
        except ValueError:
            continue
        raise AssertionError(invalid)
    print("10 invalid release profiles rejected")
    for scope in ("personal", "campus"):
        box = tmp / scope
        stage = box / "stage"
        stage.mkdir(parents=True)
        with (stage / (HOST + ".json")).open("w") as f:
            json.dump({"path": "ClassEchoHost.exe",
                       "allowed_origins": ["chrome-extension://" + x + "/" for x in ids.values()]}, f)
        for exe in ["ClassEcho.exe", "ClassEchoHost.exe"]:
            (stage / exe).write_bytes(b"Non-executable fixture")
        dbfile = box / "fixture.msi"
        meta = dict(scope=scope, version=config["version"], publisher=config["publisher"],
                    browsers=ids, upgrade=upgrade(scope))
        files = build(stage, dbfile, scope, meta["version"], ids, meta["publisher"])
        db = m.OpenDatabase(str(dbfile), m.MSIDBOPEN_READONLY)
        try:
            paths = audit(db, meta, files)
            view = db.OpenView("SELECT [Property] FROM [AppSearch]".replace("[", chr(96)).replace("]", chr(96)))
            view.Execute(None)
            names = set()
            while rec := view.Fetch():
                names.add(rec.GetString(1))
            view.Close()
            require(len([k for k in names if k.startswith("HOST")]) == 8, "Host collision guards")
        finally:
            db.Close()
        folder = extract(dbfile, box)
        for key, rel in paths.items():
            require((folder / key).read_bytes() == (stage / rel).read_bytes(), "Bytes")
        print(scope, "synthetic both-store registry rows, 32/64-bit conflict checks, peer hashes OK")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="ce-channel-", dir=Path(os.environ["LOCALAPPDATA"]) / "Temp") as tmp:
        test(Path(tmp))
