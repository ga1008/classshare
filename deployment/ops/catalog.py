"""One root-owned registry. Discovery never grants permission to remove files."""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import time
from pathlib import Path

from snapshots import (DATA, Files, GIB, capacity, private, read, regular,
                       require, save, sha, stamp, syncdir)
import postgres

ROOT = Path("/var/backups/lanshare-managed")
RELEASES = ROOT.parent / "lanshare-releases"
LEGACY = Path("/tmp/lanshare-deploy-backups")
APP = Path("/lanshare")
TICKET = re.compile(r"\d{8}-\d{6}-(?:daily|[a-f0-9]{12})")
TS = re.compile(r"\d{8}-\d{6}")
DIR = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,110}")


def source_roots():
    roots = {k: APP / k for k in DATA}
    # Keep deployment secrets and the deletion register private; never roll
    # an old deletion register over a live one during application rollback.
    for name in ("docker.env", "minigames.env", ".env", "tools/guardianangel.net.cn_nginx"):
        f = APP / name
        if f.exists():
            roots["config-" + f.name] = f
    roots["deletion-register"] = Path("/var/lib/lanshare-minigames/deletion-register")
    if Path("/etc/lanshare-minigames").exists():
        roots["game-config"] = Path("/etc/lanshare-minigames")
    return roots


def descriptor(path):
    result = {"sha": sha(path), "stamp": stamp(regular(path))}
    with path.open("r+b") as f:
        os.fsync(f.fileno())
    syncdir(path.parent)
    return result


def same(path, info, deep=True):
    require(stamp(regular(path)) == info["stamp"] and (not deep or sha(path) == info["sha"]),
            "backup identity or checksum changed")


def guard_deletions(paths):
    """Refuse bind mounts and opened/mapped files, including stopped service mounts."""
    ids = set()
    for p in paths:
        s = regular(p)
        require(s.st_uid == os.geteuid(), "foreign backup file")
        ids.add((s.st_dev, s.st_ino))
    mounts = {Path(line.split()[4]) for line in Path("/proc/self/mountinfo").read_text().splitlines()}
    containers = postgres.docker("ps", "-aq").split()
    if containers:
        sources = postgres.docker("inspect", "-f", "{{range .Mounts}}{{println .Source}}{{end}}",
                                  *containers)
        mounts.update(Path(p) for p in sources.splitlines() if p)
    for p in paths:
        require(not any(m in mounts for m in (p, *p.parents) if str(m) != "/"), "mounted backup")
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            for fd in (proc / "fd").iterdir():
                try:
                    s = fd.stat()
                except FileNotFoundError:
                    continue
                require((s.st_dev, s.st_ino) not in ids, "backup in use")
            for line in (proc / "maps").read_text(errors="replace").splitlines():
                parts = line.split(None, 5)
                if len(parts) >= 5 and parts[4] != "0":
                    dev = os.makedev(*(int(x, 16) for x in parts[3].split(":")))
                    require((dev, int(parts[4])) not in ids, "backup mapped")
        except (FileNotFoundError, ProcessLookupError):
            continue


def unlink_exact(path, info):
    fd = os.open(path.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        require(path.resolve() == path and os.path.samestat(path.parent.stat(), os.fstat(fd)),
                "parent changed")
        s = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
        require(stamp(s) == info["stamp"] and s.st_nlink == 1 and stat.S_ISREG(s.st_mode),
                "target changed")
        os.unlink(path.name, dir_fd=fd)
        os.fsync(fd)
    finally:
        os.close(fd)


class Catalog:
    def __init__(self, root=ROOT, releases=RELEASES):
        self.root = private(root)
        self.releases = releases
        self.points = private(self.root / "points")
        self.files = Files(root)
        self.path = root / "catalog.json"
        self.state = read(self.path) if self.path.exists() else dict(version=1, records={})
        require(self.state["version"] == 1, "unsupported registry")
        self.records = self.state["records"]
        for tx, row in self.records.items():
            require(tx == row["id"] and TICKET.fullmatch(tx) and TS.fullmatch(row["stamp"]),
                    "bad registry ID")
            self.location(row)

    def persist(self):
        save(self.path, self.state)

    def location(self, row):
        p = self.points / row["id"]
        require(p.resolve() == p, "unsafe point directory")
        if row["kind"] == "daily":
            require(row["dir"] == str(p), "bad daily path")
            return p
        d = Path(row["dir"])
        require(row["kind"] == "release" and d.parent.parent == self.releases
                and DIR.fullmatch(d.parent.name) and d.name == "cutover"
                and d.resolve() == d, "not a managed release path")
        return d

    def paths(self, row):
        work = self.points / row["id"]
        d = self.location(row)
        ts = row["stamp"]
        result = {"files": work / "files.json", "db": d / ("db-cutover-" + ts + ".sql.gz")}
        if row["kind"] == "release":
            result.update(code=d / ("code-" + ts + ".tgz"), journal=work / "rollback.json")
        return result

    def new(self, tx, ts, kind="daily", directory=None, keep=2):
        require(TICKET.fullmatch(tx) and TS.fullmatch(ts) and 2 <= keep <= 20, "invalid recovery ID or retention")
        require(tx not in self.records and not self.state.get("retiring"), "duplicate or pending recovery")
        require(not any(x["phase"] in ("building", "stopping", "migrating", "intervention")
                        for x in self.records.values()), "unresolved deployment; recovery required")
        work = self.points / tx
        d = directory or work
        row = dict(id=tx, stamp=ts, kind=kind, dir=str(d), created=time.time_ns(),
                   phase="building" if kind == "release" else "capturing", receipts={}, keep=keep)
        self.location(row)
        require(not work.exists(), "existing recovery directory")
        if kind == "release":
            private(self.releases)
            private(d.parent)
            private(d)
        require(not any(os.path.lexists(p) for p in self.paths(row).values()), "backup path occupied")
        private(work)
        self.records[tx] = row
        self.persist()
        return row

    def manifest(self, row):
        path = self.paths(row)["files"]
        same(path, row["receipts"]["files"])
        return read(path)

    def capture(self, row, roots, force=False):
        candidates = [r for r in self.records.values() if r["phase"] in ("verified", "pending")]
        prev = self.manifest(max(candidates, key=lambda r: r["created"])) if candidates else {}
        values = self.files.capture(roots, prev, force=force)
        count = sum(entry[0] in ("blob", "base") for entry in values.values())
        require(count > 0, "no files captured")
        manifest = self.paths(row)["files"]
        save(manifest, values)
        row["receipts"]["files"] = descriptor(manifest)
        row["files"] = count
        row["capture_end"] = time.time_ns()
        self.persist()

    def seal(self, row, image):
        p = self.paths(row)["db"]
        postgres.validate_sql(p)
        row["receipts"]["db"] = descriptor(p)
        require(set(row["receipts"]) == set(self.paths(row)), "incomplete recovery point")
        row["image"] = image
        row["phase"] = "migrating" if row["kind"] == "release" else "pending"
        self.persist()

    def validate(self, row, checked=None):
        require(set(row["receipts"]) == set(self.paths(row)), "missing backup")
        for key, p in self.paths(row).items():
            if key != "files":
                same(p, row["receipts"][key])
        entries = self.manifest(row)
        self.files.verify(entries, checked=checked)
        return {v for k, _, v, _ in entries.values() if k == "blob"}

    def prove(self, row):
        require(row["phase"] == "pending", "point not ready")
        self.validate(row)
        row["proof"] = postgres.rehearse(self.paths(row)["db"], row["image"], self.root)
        same(self.paths(row)["db"], row["receipts"]["db"])
        row["phase"] = "verified"
        self.persist()

    def pinned(self, row):
        d = self.location(row)
        return (row.get("pin") or any((parent / n).exists() for parent in (d, d.parent)
                for n in ("KEEP", ".keep", "release.sha256", "files-restore.json")))

    def plan(self):
        safe = []
        for kind in ("release", "daily"):
            rows = sorted((x for x in self.records.values() if x["kind"] == kind
                           and x["phase"] == "verified" and x.get("proof")),
                          key=lambda x: x["created"], reverse=True)
            if rows:
                keep = max(2, rows[0]["keep"])
                safe += [x["id"] for x in rows[keep:] if not self.pinned(x)]
        return safe

    def rotate(self):
        # No retirement while *any* deployment or backup remains unresolved.
        require(all((x["phase"] == "verified" and x.get("proof")) or x["phase"] == "reverted"
                    for x in self.records.values()),
                "retention suspended pending verification")
        pending = self.state.get("retiring")
        if not pending and not self.plan():
            return []
        self.files.baseline(full=True)
        removed = []
        while self.state.get("retiring") or self.plan():
            pending = self.state.get("retiring")
            tx = pending["id"] if pending else self.plan()[0]
            require(tx in self.plan(), "retention policy changed")
            row = self.records[tx]
            live, checked = set(), set()
            for other in self.records.values():
                if other["phase"] == "reverted":
                    if "files" in other["receipts"]:
                        live.update(v for k, _, v, _ in self.manifest(other).values() if k == "blob")
                elif other != row:
                    live.update(self.validate(other, checked))
            if not pending:
                obsolete = self.validate(row, checked) - live
                pending = dict(id=tx, blobs={v: descriptor(self.files.blob(v)) for v in obsolete})
                self.state["retiring"] = pending
                self.persist()
            victims = {p: row["receipts"][k] for k, p in self.paths(row).items()}
            for v, receipt in pending["blobs"].items():
                require(v not in live, "object still in use")
                victims[self.files.blob(v)] = receipt
            present = {p: receipt for p, receipt in victims.items() if os.path.lexists(p)}
            for path, info in present.items():
                same(path, info)
            guard_deletions(present)
            require(not self.pinned(row), "backup pinned")
            for path, info in present.items():
                unlink_exact(path, info)
            del self.records[tx]
            del self.state["retiring"]
            self.state["retired"] = (self.state.get("retired", []) + [dict(
                id=tx, time=time.time_ns(), tags=row.get("tags", {}), hashes={k: v["sha"] for k, v in row["receipts"].items()}
            )])[-180:]
            self.persist()
            removed.append(tx)
        return removed

    def inventory(self):
        managed = {p for r in self.records.values() for p in self.paths(r).values()}
        dirs = [LEGACY, self.root.parent / "lanshare-retained" / "database"]
        dirs += list(self.root.parent.glob("lanshare-branch-consolidation-*/preservation-*"))
        dirs += list(self.root.parent.glob("lanshare-retained/*"))
        dirs += list(self.releases.glob("*/cutover")) + list(self.releases.glob("*"))
        extras = []
        for d in sorted(set(dirs)):
            if not d.is_dir() or d.resolve() != d:
                continue
            for p in sorted(d.iterdir()):
                if p not in managed and p.is_file() and p.name.endswith((".sql.gz", ".dump", ".tgz", ".tar.gz", ".db")):
                    extras.append(dict(path=str(p), bytes=p.lstat().st_size))
        return dict(baseline=read(self.files.info).get("path"), protected=extras, candidates=self.plan(), points=[
            {k: row.get(k) for k in ("id", "phase", "kind", "files", "dir", "proof", "pin")}
            for row in self.records.values()])

    def restore(self, tx, target):
        row = self.records[tx]
        require(row["phase"] in ("verified", "intervention", "pending"), "incomplete recovery point")
        require(target.parent.is_dir() and target.name not in ("", ".", ".."), "invalid export path")
        require(target.is_absolute() and target.resolve() == target and not target.exists()
                and not target.is_symlink() and all(p not in target.parents for p in
                    (APP, self.root, self.releases, Path("/var/lib/docker"), Path("/var/lib/containerd"), Path("/var/lib/lanshare-minigames"),
                     Path("/etc"), Path("/opt/lanshare-ops"))),
                "use a new isolated destination")
        self.validate(row)
        entries = self.manifest(row)
        paths = self.paths(row)
        capacity(target.parent, sum(i[1][2] for i in entries.values()) +
                 sum(p.stat().st_size for p in paths.values()))
        target.mkdir(mode=0o700)
        save(target / "INCOMPLETE", {"id": tx})
        files = private(target / "files")
        self.files.verify(entries, target=files)
        for k, p in paths.items():
            dest = target / p.name
            shutil.copyfile(p, dest)
            require(sha(dest) == row["receipts"][k]["sha"], "recovery copy mismatch")
        save(target / "recovery.json", row)
        (target / "INCOMPLETE").unlink()
        syncdir(target)
