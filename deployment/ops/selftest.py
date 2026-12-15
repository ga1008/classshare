"""Offline Linux acceptance run in a private temporary directory, no external services."""
import gzip
import hashlib
import os
from pathlib import Path
import tarfile
import tempfile
from unittest.mock import patch

import catalog
import manager
import release
from snapshots import read, sha, private


def run(root):
    app = private(root / "app")
    data = private(app / "data")
    private(data / "postgres")
    (data / "postgres" / "live").write_bytes(b"never")
    files = private(root / "backup")
    releases = private(root / "releases")
    cat = catalog.Catalog(files, releases)
    base = root / "base.tar.gz"
    (data / "asset").write_bytes(b"original")
    with tarfile.open(base, "w:gz") as t:
        t.add(data / "asset", arcname="data/asset")
    cat.files.init(base, sha(base))
    os.symlink("/nonexistent/external", data / "link")
    (data / "shared").write_bytes(b"common")
    os.link(data / "shared", data / "second")
    for i in range(3):
        code = f"20260201-10000{i}"
        d = releases / f"sample{i}" / "cutover"
        row = cat.new(code + "-0123456789ab", code, "release", d)
        (data / "changing").write_text(str(i))
        paths = cat.paths(row)
        (app / "main").write_text("old")
        (app / "docker.env").write_text("LANSHARE_RELEASE_ID=old\n")
        with tarfile.open(paths["code"], "w:gz") as t:
            t.add(app / "main", arcname="./main")
        incoming = root / "incoming"
        src = root / "src"
        src.write_bytes(b"new")
        with tarfile.open(incoming, "w:gz") as t:
            t.add(src, arcname="main")
            t.add(src, arcname="added")
        release.journal(cat, row, incoming, app)
        assert (app / "main").read_bytes() == b"new"
        release.rollback(cat, row, app)
        assert (app / "main").read_bytes() == b"old" and not (app / "added").exists()
        cat.capture(row, {"data": data})
        paths["db"].write_bytes(gzip.compress(b"-- PostgreSQL database dump\n" + b"-"*512 +
                                               b"-- PostgreSQL database dump complete\n"))
        cat.seal(row, "dummy")
        try:
            release.rollback(cat, row, app)
        except RuntimeError:
            pass
        else:
            raise AssertionError("rollback after migration")
        row["phase"] = "pending"
        with patch("postgres.rehearse", return_value={"tables": 3}):
            cat.prove(row)
    assert len(cat.plan()) == 1
    cat.restore(row["id"], root / "restore")
    restored = root / "restore/files/data"
    assert (restored / "shared").samefile(restored / "second")
    assert os.readlink(restored / "link") == "/nonexistent/external"
    assert (restored / "asset").read_text() == "original"
    assert not (restored / "postgres").exists()
    first = cat.records[cat.plan()[0]]
    with patch("postgres.docker", return_value=""):
        with cat.paths(first)["db"].open("rb"):
            try:
                cat.rotate()
            except RuntimeError as e:
                assert "in use" in str(e)
            else:
                raise AssertionError("removed open file")
        cat = catalog.Catalog(files, releases)
        assert len(cat.rotate()) == 1 and not cat.plan()
        for remaining in cat.records.values():
            cat.validate(remaining)
    with manager.exclusive(files / "lock"):
        try:
            with manager.exclusive(files / "lock"):
                raise AssertionError("concurrent execution")
        except BlockingIOError:
            pass
    print("SELFTEST_OK rollback delta restore hardlinks symlinks exclusions rotation open-fd resume lock")


if __name__ == "__main__":
    os.umask(0o077)
    if not __debug__:
        raise SystemExit(1)
    with tempfile.TemporaryDirectory(dir="/var/tmp", prefix="lanshare-ops-selftest-") as tmp:
        with patch("catalog.capacity"), patch("snapshots.capacity"):
            run(Path(tmp))
