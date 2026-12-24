"""ClassEcho's only server-side operations. Sent over SSH, no server install."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import time

VERSION = r"(?:0|[1-9][0-9]*)"
PACKAGE = re.compile(rf"ClassEcho-(Teacher-)?({VERSION}\.{VERSION}\.{VERSION})-x64\.(exe|zip)")
HASH = re.compile(r"[0-9a-f]{64}")
RESERVE = 10 << 30


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def version(name):
    m = PACKAGE.fullmatch(name)
    require(m and bool(m[1]) == (m[3] == "zip"), f"Not a ClassEcho x64 package: {name}")
    return tuple(map(int, m[2].split(".")))


def label(v):
    return ".".join(map(str, v))


def plan(rows):
    """Keep two complete versions and any newer release still being uploaded."""
    groups = {}
    for name in rows:
        groups.setdefault(version(name), []).append(name)
    complete = sorted((v for v, names in groups.items() if len(names) == 2), reverse=True)
    cutoff = complete[1] if len(complete) >= 2 else None
    return {
        "keep": [label(v) for v in complete[:2]],
        "pending": [label(v) for v in sorted(groups) if len(groups[v]) == 1 and
                    (cutoff is None or v >= cutoff)],
        "remove": sorted(n for n in rows if cutoff is not None and version(n) < cutoff),
    }


def check_root(root):
    assets = root / "assets"
    require(assets.is_dir() and assets.resolve() == assets, "Invalid asset volume")
    return assets


def private_owner(s):
    # On Windows the isolated fixtures use ACLs, not POSIX mode bits.
    return os.name != "posix" or (s.st_uid == os.geteuid() and not s.st_mode & 0o022)


def describe(path):
    s = path.lstat()
    require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_size > 0 and
            s.st_dev == path.parent.stat().st_dev and path.resolve() == path and
            private_owner(s), f"Unsafe asset: {path}")
    return {"sha": path.parent.name, "size": s.st_size, "dev": s.st_dev, "ino": s.st_ino,
            "mtime": s.st_mtime_ns, "ctime": s.st_ctime_ns}


def inventory(root):
    from tools.publish_static_assets import _load_release_history

    assets = check_root(root)
    history = assets / "releases.json"
    require(history.is_file() and not history.is_symlink(), "Missing static publication history")
    protected = {d for r in _load_release_history(root) for d in r["directories"]}
    rows = {}
    for folder in assets.iterdir():
        if not HASH.fullmatch(folder.name):
            continue
        require(not folder.is_symlink() and folder.is_dir(), "Unexpected hash directory")
        entries = os.listdir(folder)
        for name in entries:
            if not PACKAGE.fullmatch(name):
                continue
            version(name)
            require(name not in rows, f"Multiple objects for {name}")
            require(len(entries) == 1 and folder.name not in protected and
                    folder.stat().st_dev == assets.stat().st_dev and not folder.is_mount()
                    and private_owner(folder.stat()), f"Shared or protected asset: {name}")
            rows[name] = describe(folder / name)
    return rows


def fingerprint(rows):
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()


def syncdir(folder):
    if os.name == "posix":
        fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def verify_file(path, row):
    require(describe(path) == row, f"Asset changed: {path.name}")
    # Bound sequential traffic even on cloud disks that ignore ionice.
    start = time.monotonic()
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
            if stream.tell() % (4 << 20) == 0:
                time.sleep(max(0, stream.tell() / (48 << 20) - (time.monotonic() - start)))
    require(digest.hexdigest() == row["sha"], f"Invalid server checksum: {path.name}")


def upload(root, stream, name, sha, size):
    from tools.publish_static_assets import _load_release_history, _publication_lock

    version(name)
    require(HASH.fullmatch(sha) and size > 0, "Invalid upload metadata")
    assets = check_root(root)
    require(shutil.disk_usage(root).free >= RESERVE + size, "Insufficient disk reserve")
    with tempfile.TemporaryDirectory(dir=root, prefix=".ce-publish-") as work:
        temp = Path(work) / "upload"
        digest = hashlib.sha256()
        with temp.open("xb") as dst:
            while chunk := stream.read(512 * 1024):
                require(dst.tell() + len(chunk) <= size, "Oversized package")
                digest.update(chunk)
                dst.write(chunk)
            require(dst.tell() == size and digest.hexdigest() == sha, "Incomplete or corrupt upload")
            dst.flush()
            os.fsync(dst.fileno())
        with _publication_lock(root):
            rows = inventory(root)
            if name in rows:
                require(rows[name]["sha"] == sha and rows[name]["size"] == size,
                        f"Version already published with different bytes: {name}")
            else:
                require(name not in plan({**rows, name: {}})["remove"], "Superseded version")
                require(shutil.disk_usage(root).free >= RESERVE, "Insufficient disk reserve")
                folder = assets / sha
                folder.mkdir(mode=0o755, exist_ok=True)
                require(folder.resolve() == folder and not os.listdir(folder)
                        and not folder.is_mount(), "Destination in use")
                require(not any(sha in r["directories"] for r in _load_release_history(root)),
                        "Reserved static directory")
                temp.chmod(0o644)
                os.link(temp, folder / name)
                temp.unlink()
                syncdir(folder)
                syncdir(assets)
            return inventory(root)


def execute(root, request, stream=None):
    from tools.publish_static_assets import _publication_lock

    action = request["action"]
    if action == "upload":
        rows = upload(root, stream, request["name"], request["sha"], request["size"])
        verify_file(root / "assets" / request["sha"] / request["name"], rows[request["name"]])
        return rows
    if action == "list":
        with _publication_lock(root):
            return inventory(root)

    require(action in ("verify", "retire"), "Unsupported operation")
    with _publication_lock(root):
        rows = inventory(root)
        require(fingerprint(rows) == request["fingerprint"], "Publication changed, retry sync")
        if action == "retire":
            names = plan(rows)["remove"]
            require(names and names == request["names"], "Retirement plan changed")
            assets = root / "assets"
            for name in names:
                row = rows.pop(name)
                p = assets / row["sha"] / name
                require(describe(p) == row and os.listdir(p.parent) == [name], "Asset changed")
                # POSIX unlink preserves any descriptor nginx already has open.
                p.unlink()
                p.parent.rmdir()
            syncdir(assets)
            require(inventory(root) == rows, "Unexpected remaining inventory")
            return rows
    # No publication lock while reading large packages.
    for name, row in rows.items():
        verify_file(root / "assets" / row["sha"] / name, row)
    with _publication_lock(root):
        require(inventory(root) == rows, "Publication changed during verification")
    return rows


if __name__ == "__main__":
    volume = Path("/srv/lanshare-static")
    require(volume.is_mount(), "Expected the shared static mount")
    print(json.dumps(execute(volume, json.loads(sys.argv[1]), sys.stdin.buffer)))
