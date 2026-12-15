"""Content-addressed file snapshots. No live database files or tar extraction."""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import shutil
import stat
import tarfile
import tempfile
from pathlib import Path, PurePosixPath

GIB = 1 << 30
DATA = ("data", "homework_submissions", "storage", "attendance", "rosters",
        "shared_files", "chat_logs")
EXCLUDE = {"data/postgres", "data/postgres-backups", "data/tmp"}
DIGEST = re.compile("[0-9a-f]{64}")
BASE = Path("/var/backups/lanshare-releases/compression-20261211-mxim6cyx/user-files.tgz")
BASE_SHA = "c5d24221dfe95f786c93c8cbfefc77029bef0d07baad1ac17201627d611adf41"


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def regular(path):
    s = path.lstat()
    require(path.resolve() == path.absolute() and stat.S_ISREG(s.st_mode)
            and s.st_nlink == 1, "not a private regular file")
    return s


def syncdir(path):
    if os.name == "posix":
        fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def private(path):
    require(path.is_absolute() and path.resolve() == path and not path.is_symlink(),
            "unsafe directory")
    path.mkdir(mode=0o700, exist_ok=True)
    s = path.stat()
    require(stat.S_ISDIR(s.st_mode) and (os.name != "posix" or
            (s.st_uid == os.geteuid() and not s.st_mode & 0o077)), "insecure directory")
    return path


def atomic(path, writer):
    """Write and fsync before publication, even on interrupted pg_dump."""
    require(path.parent.resolve() == path.parent.absolute(), "unsafe output directory")
    if path.exists():
        regular(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            writer(f)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            os.replace(temp, path)
            syncdir(path.parent)
        finally:
            f.close()
            temp.unlink(missing_ok=True)


def save(path, obj):
    atomic(path, lambda f: f.write(json.dumps(obj, separators=(",", ":")).encode()))


def read(path):
    regular(path)
    with path.open("rb") as f:
        return json.load(f)


def copy_hash(reader, output=None):
    h = hashlib.sha256()
    while chunk := reader.read(512 * 1024):
        h.update(chunk)
        if output is not None:
            output.write(chunk)
    return h.hexdigest()


def sha(path):
    before = regular(path)
    with path.open("rb") as f:
        value = copy_hash(f)
    require(stamp(before) == stamp(regular(path)), "file changed during checksum")
    return value


def stamp(s):
    return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns,
            s.st_mode, s.st_uid, s.st_gid, s.st_nlink]


def safe_key(key):
    p = PurePosixPath(key)
    require(key and p.parts and not p.is_absolute() and ".." not in p.parts
            and str(p) == key and "\\" not in key, "unsafe snapshot path")
    return p


def restore_metadata(path, meta):
    if os.name == "posix":
        os.chown(path, meta[6], meta[7], follow_symlinks=False)
    if not stat.S_ISLNK(meta[5]):
        os.chmod(path, stat.S_IMODE(meta[5]))
    os.utime(path, ns=(meta[3], meta[3]), follow_symlinks=(os.name == "nt" and not path.is_symlink()))


def disk(path):
    total, _, free = shutil.disk_usage(path)
    if hasattr(os, "statvfs"):
        v = os.statvfs(path)
        used = (v.f_blocks - v.f_bfree) * v.f_frsize
        inodes = 100 * (1 - v.f_favail / max(1, v.f_files)) if v.f_files else 0
    else:
        used, inodes = total - free, 0
    pct = max(inodes, used * 100 / max(1, used + free))
    level = "critical" if pct >= 90 or free < 3 * GIB else (
        "high" if pct >= 85 or free < 5 * GIB else (
            "warning" if pct >= 75 or free < 7 * GIB else "ok"))
    return dict(percent=round(pct, 2), free=free, level=level, inodes=round(inodes, 2))


def capacity(path, required):
    d = disk(path)
    require(d["level"] != "critical" and d["free"] >= required + 3 * GIB,
            f"insufficient disk headroom (free={d['free']}, need={required + 3 * GIB})")


def base_files(archive, wanted=None, target=None):
    """Use only regular member bytes. Never follow archive links or paths."""
    index = {}
    with tarfile.open(archive, "r|gz", bufsize=512*1024) as tar:
        for item in tar:
            if not item.isfile():
                continue
            key = str(PurePosixPath(item.name))
            safe_key(key)
            if wanted is not None and key not in wanted:
                continue
            require(key not in index, "duplicate base file")
            with tar.extractfile(item) as src:
                if target is None:
                    index[key] = copy_hash(src)
                else:
                    with (target / key).open("xb") as out:
                        index[key] = copy_hash(src, out)
                if wanted is not None:
                    require(index[key] == wanted[key], "base member mismatch")
    if wanted is not None:
        require(index == wanted, "base coverage mismatch")
    return index


class Files:
    def __init__(self, root):
        self.root = root
        self.objects = private(root / "objects")
        self.info = root / "base.json"
        self.index = root / "base-index.json"

    def init(self, base=BASE, expected=BASE_SHA):
        if self.info.exists():
            self.baseline(full=True)
            return
        if not base.exists():
            # Fresh hosts use the object store for every file, with no dependencies.
            require(base == BASE, "missing baseline")
            save(self.info, {})
            return
        before = stamp(regular(base))
        require(sha(base) == expected, "untrusted baseline")
        idx = base_files(base)
        require(idx and stamp(regular(base)) == before, "baseline changed")
        save(self.index, idx)
        save(self.info, dict(path=str(base), sha=expected, stamp=before, index=sha(self.index)))

    def baseline(self, full=False):
        info = read(self.info)
        if not info:
            return {}, None
        base = Path(info["path"])
        require(stamp(regular(base)) == info["stamp"] and sha(self.index) == info["index"],
                "baseline identity changed")
        if full:
            require(sha(base) == info["sha"], "corrupt base")
        return read(self.index), base

    def blob(self, key):
        require(DIGEST.fullmatch(key), "bad object id")
        parent = self.objects / key[:2]
        require(not parent.is_symlink(), "object path redirected")
        return parent / (key + ".gz")

    def put(self, src, value, size):
        dest = self.blob(value)
        private(dest.parent)
        if dest.exists():
            regular(dest)
            return
        capacity(dest.parent, size + 16 * 1024 ** 2)

        def write(f):
            with gzip.GzipFile(fileobj=f, mode="wb", compresslevel=2, mtime=0) as z:
                with src.open("rb") as reader:
                    require(copy_hash(reader, z) == value, "file changed during copy")
        atomic(dest, write)

    def capture(self, roots, previous=None, force=False):
        base, _ = self.baseline()
        entries = {}
        cache = previous or {}
        hardlinks = {}

        def visit(p, key):
            if key in EXCLUDE:
                return
            s = p.lstat()
            meta = stamp(s)
            link = None
            if stat.S_ISDIR(s.st_mode):
                kind, v = "d", ""
                with os.scandir(p) as it:
                    for entry in it:
                        visit(Path(entry.path), key + "/" + entry.name)
            elif stat.S_ISLNK(s.st_mode):
                kind, v = "l", os.readlink(p)
            elif stat.S_ISREG(s.st_mode):
                last = cache.get(key)
                if not force and last and last[1] == meta:
                    v = last[2]
                else:
                    fd = os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
                    with os.fdopen(fd, "rb") as f:
                        opened = stamp(os.fstat(f.fileno()))
                        if os.name == "nt":  # Windows fstat and lstat disagree on birth time.
                            opened[4] = meta[4]
                        require(opened == meta, "source changed")
                        v = copy_hash(f)
                kind = "base" if base.get(key) == v else "blob"
                if kind == "blob":
                    self.put(p, v, s.st_size)
                if s.st_nlink > 1:
                    inode = (s.st_dev, s.st_ino)
                    link = hardlinks.get(inode)
                    hardlinks.setdefault(inode, key)
            else:
                raise RuntimeError("unsupported file type in backup")
            require(stamp(p.lstat()) == meta, "source changed during snapshot")
            entries[key] = [kind, meta, v, link]

        for key, src in roots.items():
            require(src.absolute() == src.resolve() and not src.is_symlink(), "redirected source")
            visit(src, key)
        require(entries, "empty snapshot")
        return entries

    def verify(self, entries, target=None, full=False, checked=None):
        base, archive = self.baseline(full)
        checked = checked if checked is not None else set()
        wanted, links, syms = {}, {}, {}
        require(entries, "empty file set")
        for key, (kind, meta, v, link) in entries.items():
            p = safe_key(key)
            for parent in p.parents:
                if parent.parts:
                    require(entries[str(parent)][0] == "d", "invalid snapshot hierarchy")
            if kind == "d":
                require(stat.S_ISDIR(meta[5]), "bad directory type")
                if target:
                    (target / key).mkdir(mode=0o700, parents=True, exist_ok=True)
            elif kind == "l":
                require(stat.S_ISLNK(meta[5]), "bad link type")
                syms[key] = v
            else:
                require(stat.S_ISREG(meta[5]) and DIGEST.fullmatch(v), "bad member")
                if link:
                    require(entries[link][0] in ("base", "blob") and not entries[link][3]
                            and entries[link][1:3] == [meta, v], "invalid hard link")
                    links[key] = link
                if kind == "base":
                    require(base.get(key) == v, "invalid base reference")
                    wanted[key] = v
                else:
                    require(kind == "blob", "invalid member kind")
                    if v not in checked or target:
                        blob = self.blob(v)
                        regular(blob)
                        with gzip.open(blob, "rb") as src:
                            if target:
                                (target / key).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                                with (target / key).open("xb") as dst:
                                    result = copy_hash(src, dst)
                            else:
                                result = copy_hash(src)
                        require(result == v, "corrupt file object")
                        checked.add(v)
        if target:
            if wanted:
                base_files(archive, wanted, target)
            for key, src in links.items():
                (target / key).unlink()
                os.link(target / src, target / key)
            for key, dest in syms.items():
                os.symlink(dest, target / key)
            for key in sorted(entries, key=lambda k: -k.count("/")):
                path = target / key
                kind, meta, v, link = entries[key]
                if kind in ("blob", "base"):
                    with path.open("rb") as f:
                        require(copy_hash(f) == v, "restored file failed verification")
                restore_metadata(path, meta)
        return checked
