#!/usr/bin/env python3
"""Entrypoint for LanShare's host-only backup and release services."""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from catalog import APP, ROOT, RELEASES, Catalog, source_roots
from snapshots import GIB, atomic, capacity, disk, private, read, regular, require, save, sha
import postgres
import release

LOCK = ROOT / "operation.lock"
BUILD = Path("/tmp/lanshare-dependency-build.lock")
STATUS = ROOT / "status.json"
PROBLEM = ROOT / "failure.json"


@contextlib.contextmanager
def exclusive(path, inherited=False, wait=False):
    import fcntl
    if inherited:
        fd = 8
        require(os.path.samestat(regular(path), os.fstat(fd)), "missing deployment lock")
    else:
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        require(os.path.samestat(regular(path), os.fstat(fd)) and os.fstat(fd).st_uid == 0,
                "lock identity mismatch")
        deadline = time.monotonic() + (1800 if wait else 0)
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(5)
        yield
    finally:
        if not inherited:
            os.close(fd)


def health(expected=None):
    with urllib.request.urlopen("http://127.0.0.1/api/internal/health", timeout=10) as r:
        payload = json.load(r)
    require(payload["status"] == "ok" and (not expected or payload["release_id"] == expected),
            "release health mismatch")


def postgres_id():
    cid = postgres.docker("ps", "-q", "--no-trunc", "--filter", "label=com.docker.compose.project=lanshare",
                          "--filter", "label=com.docker.compose.service=postgres")
    require(re.fullmatch("[0-9a-f]{64}", cid), "expected one PostgreSQL service")
    return cid, postgres.docker("inspect", "-f", "{{.Image}}", cid)


def alert_state(rows, now, stats, fault):
    daily = [r["created"] for r in rows if r["phase"] == "verified" and r["kind"] == "daily"]
    flags = []
    if not daily or now - max(daily) > 36 * 3600 * 10**9:
        flags.append("daily-missing-or-stale")
    if any(r["phase"] == "intervention" for r in rows):
        flags.append("migration-review-required")
    if any(r["phase"] not in ("reverted", "verified", "intervention") and
           now - r["created"] > 2 * 3600 * 10**9 for r in rows):
        flags.append("unfinished")
    if fault:
        flags.append("failed-" + fault)
    return {**stats, "flags": flags, "checked": now // 10**9, "verified_daily": len(daily)}


def monitor(cat):
    with exclusive(ROOT / "notification.lock", wait=True):
        return report(cat)


def report(cat):
    fault = read(PROBLEM)["action"] if PROBLEM.exists() else ""
    s = alert_state(list(cat.records.values()), time.time_ns(), disk(ROOT), fault)
    prev = read(STATUS) if STATUS.is_file() else {}
    msg = f"LanShare {s['level']} disk/inodes={s['percent']}% free={s['free']/GIB:.2f}GiB " + ",".join(s["flags"])
    changed = any(s[k] != prev.get(k) for k in ("level", "flags"))
    warn = s["level"] != "ok" or s["flags"]
    s["sent"] = prev.get("sent", 0)
    if changed or prev.get("notify_failed") or (warn and s["checked"] - s["sent"] >= 21600):
        priority = {"high": "err", "critical": "crit"}.get(s["level"], "warning" if warn else "notice")
        subprocess.run(["logger", "-p", "daemon." + priority, "-t", "lanshare-ops", msg], check=True)
        hook = Path("/etc/lanshare-backup/notify")
        if hook.exists():
            h = regular(hook)
            require(h.st_uid == 0 and not h.st_mode & 0o022, "unsafe notification hook")
            try:
                subprocess.run([str(hook)], input=json.dumps(s).encode(), timeout=15, check=True)
            except (OSError, subprocess.SubprocessError):
                subprocess.run(["logger", "-p", "daemon.err", "-t", "lanshare-ops",
                                "Notification delivery failed; local alert remains active"])
                s["sent"] = 0
                s["notify_failed"] = True
        if not s.get("notify_failed"):
            s["sent"] = s["checked"]
    save(STATUS, s)
    motd = Path("/run/lanshare-disk-warning")
    atomic(motd, lambda f: f.write((msg + "\n").encode() if warn else b""))
    print(json.dumps(s), flush=True)


def preflight(cat, upload):
    cap = max(5 * GIB, upload * 4 + 2 * GIB)
    capacity(ROOT, cap)
    capacity(APP, cap)
    capacity(Path("/var/lib/docker"), 4 * GIB)
    capacity(Path("/tmp"), upload)
    require(os.stat(ROOT).st_dev == os.stat(RELEASES).st_dev, "backup filesystem mismatch")
    cat.files.baseline()
    require(not cat.state.get("retiring") and all(r["phase"] not in
            ("building", "stopping", "migrating", "intervention") for r in cat.records.values()),
            "incomplete deployment requires attention")
    require(any(r["phase"] == "verified" and r["kind"] == "daily" and r.get("proof")
                and time.time_ns() - r["created"] < 36 * 3600 * 10**9 for r in cat.records.values()),
            "No recent verified daily point; run lanshare-ops daily first")
    health()
    print("PREFLIGHT_OK", disk(ROOT))


def daily(cat):
    capacity(ROOT, 5 * GIB)
    health()
    cid, image = postgres_id()
    unfinished = [r for r in cat.records.values() if r["phase"] == "capturing"]
    require(len(unfinished) <= 1, "more than one unfinished capture")
    if unfinished:
        row = unfinished[0]
        require(row["kind"] == "daily", "invalid incomplete snapshot")
        row["created"] = time.time_ns()
    else:
        ts = time.strftime("%Y%m%d-%H%M%S")
        row = cat.new(ts + "-daily", ts)
    # This is a live logical backup; expose the capture window instead of
    # pretending that a DB dump and a traversal are one atomic snapshot.
    row["dump_start"] = time.time_ns()
    cat.persist()
    postgres.dump(cat.paths(row)["db"], cid)
    row["dump_end"] = time.time_ns()
    print("DUMP_OK", row["id"], flush=True)
    cat.capture(row, source_roots(), force=time.localtime().tm_wday == 6)
    require(postgres_id() == (cid, image), "PostgreSQL instance changed")
    cat.seal(row, image)
    print("FILES_OK", row["files"], flush=True)


def clean_cache():
    # Never touch Docker volumes, labelled images, logs, or application files.
    with exclusive(BUILD):
        before = disk(ROOT)
        if before["level"] != "ok":
            limit = "512MB" if before["level"] == "warning" else "0B"
            postgres.docker("builder", "prune", "-af", "--keep-storage=" + limit, timeout=600)
        print("CACHE", json.dumps({"before": before, "after": disk(ROOT)}))


def clean_tags(cat):
    # Only exact service tags previously bound to a now-retired point.
    # A manual retag, a live container or an independent rollback tag wins.
    candidates = [x for x in cat.state.get("retired", []) if x.get("tags")]
    if not candidates:
        return
    with exclusive(BUILD):
        refs = {}
        for line in postgres.docker("image", "ls", "--no-trunc", "--format",
                                    "{{.Repository}}:{{.Tag}} {{.ID}}", "lanshare-app").splitlines():
            ref, image = line.split()
            refs[ref] = image
        protected = {tag for r in cat.records.values() for tag in r.get("tags", {})}
        for entry in candidates:
            for ref, image in list(entry["tags"].items()):
                require(re.fullmatch(r"lanshare-app:rollback-[0-9]{8}-[0-9]{6}-[a-z-]+", ref),
                        "invalid rollback tag")
                if ref in protected or refs.get(ref) != image:
                    continue
                if postgres.docker("ps", "-aq", "--filter", "ancestor=" + image):
                    continue
                postgres.docker("image", "rm", ref)
                del entry["tags"][ref]
        cat.persist()


def maintain(cat):
    health()
    clean_cache()
    for r in list(cat.records.values()):
        if r["phase"] == "pending":
            cat.prove(r)
            print("RESTORED", r["id"], r["proof"]["tables"], flush=True)
    health()
    print("ROTATED", cat.rotate())
    clean_tags(cat)
    save(ROOT / "inventory.json", cat.inventory())


def invoke(cat, a):
    action, tx = a.action, a.tx
    if action == "init":
        if not cat.files.info.exists():
            cat.files.init()
        else:
            cat.files.baseline()
        cat.persist()
        save(ROOT / "inventory.json", cat.inventory())
        return
    if action == "list":
        print(json.dumps(cat.inventory(), indent=2))
        return
    if action == "preflight":
        preflight(cat, a.bytes)
        return
    if action in ("daily", "maintain"):
        retry = [r for r in cat.records.values() if r["phase"] == "capturing"]
        if action == "maintain" and retry:
            daily(cat)
            action = "daily"
        elif action == "daily":
            # A retry of a failed rehearsal must not create another dump.
            if any(r["phase"] == "pending" and r["kind"] == "daily" for r in cat.records.values()):
                maintain(cat)
                if PROBLEM.exists() and read(PROBLEM)["action"] in ("daily", "maintain"):
                    PROBLEM.unlink()
                monitor(cat)
                return
            if cat.state.get("retiring"):
                maintain(cat)
            daily(cat)
        completing_daily = any(r["kind"] == "daily" and r["phase"] == "pending"
                               for r in cat.records.values())
        maintain(cat)
        if PROBLEM.exists() and (read(PROBLEM)["action"] in (action, "maintain") or
                                 completing_daily and read(PROBLEM)["action"] == "daily"):
            PROBLEM.unlink()
        monitor(cat)
        return
    if action == "begin":
        preflight(cat, a.bytes)
        d = Path(a.directory)
        if d == Path("/tmp/lanshare-deploy-backups"):
            d = RELEASES / ("auto-" + tx) / "cutover"
        cid, image = postgres_id()
        previous = postgres.docker("inspect", "-f", "{{.Image}}", "lanshare-app-1")
        release_id = next((line.split("=",1)[1] for line in (APP / "docker.env").read_text().splitlines()
                           if line.startswith("LANSHARE_RELEASE_ID=")), "")
        require(re.fullmatch("[A-Za-z0-9._-]{8,96}", release_id), "missing previous release")
        health(release_id)
        row = cat.new(tx, a.ts, "release", d, a.keep)
        row["postgres"] = cid
        row["image"] = image
        row["previous_image"] = previous
        row["previous_release"] = release_id
        cat.persist()
        print("BACKUP_DIR=" + str(d))
        return
    require(tx in cat.records, "unknown recovery point")
    row = cat.records[tx]
    if action == "restore":
        cat.restore(tx, Path(a.destination))
        print("FILES_RESTORED_SQL_COPIED", tx, row["phase"])
    elif action == "verify":
        cat.files.baseline(full=True)
        cat.validate(row)
        print("CHECKSUM_OK", tx)
    elif action in ("pin", "unpin"):
        require(row["phase"] == "verified" and not cat.state.get("retiring"), "cannot change pin")
        row["pin"] = action == "pin"
        cat.persist()
    elif action == "apply":
        require(sha(Path(a.archive)) == a.sha256, "upload checksum mismatch")
        release.journal(cat, row, Path(a.archive))
    elif action == "stopping":
        require(row["phase"] == "building" and "journal" in row["receipts"], "missing code journal")
        capacity(ROOT, 2 * GIB)
        row["writers"] = []
        row["tags"] = {}
        for service in a.writers:
            require(re.fullmatch("[a-z-]+", service), "bad writer service")
            cid = postgres.docker("ps", "--no-trunc", "-q", "--filter",
                                  "label=com.docker.compose.project=lanshare",
                                  "--filter", "label=com.docker.compose.service=" + service)
            if cid:
                require(re.fullmatch("[0-9a-f]{64}", cid), "ambiguous writer")
                row["writers"].append(cid)
                ref = f"lanshare-app:rollback-{row['stamp']}-{service}"
                image = postgres.docker("inspect", "-f", "{{.Image}}", cid)
                require(image == postgres.docker("image", "inspect", "-f", "{{.Id}}", ref),
                        "rollback image mismatch")
                row["tags"][ref] = image
        require(row["writers"], "no running application writers")
        row["phase"] = "stopping"
        cat.persist()
    elif action == "seal":
        require(row["phase"] == "stopping" and postgres_id() == (row["postgres"], row["image"]),
                "cutover identity mismatch")
        for cid in row["writers"]:
            require(postgres.docker("inspect", "-f", "{{.State.Running}}", cid) == "false",
                    "writer is still active")
        cat.capture(row, source_roots())
        cat.seal(row, row["image"])
        print("CUTOVER_POINT_SEALED", tx)
    elif action in ("success", "accept"):
        require(row["phase"] == ("migrating" if action == "success" else "intervention"),
                "unexpected release phase")
        health(tx)
        require(postgres_id()[0] == row["postgres"], "PostgreSQL identity changed")
        row["phase"] = "pending"
        cat.persist()
        if PROBLEM.exists() and read(PROBLEM)["action"] not in ("daily", "maintain"):
            PROBLEM.unlink()
    elif action == "confirm-recovery":
        # Reconcile only after an operator has independently recovered the previous
        # version AND validated database compatibility. Never write live SQL.
        require(row["phase"] == "intervention" and a.confirm == row["previous_release"],
                "expected explicit confirmation of the recovered release")
        health(row["previous_release"])
        require(postgres.docker("inspect", "-f", "{{.Image}}", "lanshare-app-1") == row["previous_image"],
                "previous image not running")
        row["phase"] = "reverted"
        cat.persist()
        if PROBLEM.exists() and read(PROBLEM)["action"] not in ("daily", "maintain"):
            PROBLEM.unlink()
        monitor(cat)
    elif action == "fail":
        release.recover(cat, row)
        if row["phase"] == "reverted":
            for _ in range(35):
                try:
                    health(row["previous_release"])
                    break
                except Exception:
                    time.sleep(2)
            else:
                raise RuntimeError("reverted code but service unhealthy")
        if row["phase"] == "intervention":
            save(PROBLEM, {"action": "migration", "when": int(time.time())})
        monitor(cat)
        print("RECOVERY_STATE", tx, row["phase"], str(cat.location(row)))
    else:
        raise RuntimeError("unsupported action")


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("init", "list", "monitor", "daily", "maintain",
                        "restore", "pin", "unpin", "verify", "preflight", "begin", "apply",
                        "stopping", "seal", "success", "accept", "confirm-recovery", "fail"))
    parser.add_argument("tx", nargs="?")
    parser.add_argument("--confirm")
    parser.add_argument("--directory")
    parser.add_argument("--archive")
    parser.add_argument("--destination")
    parser.add_argument("--sha256")
    parser.add_argument("--ts")
    parser.add_argument("--writers", nargs="+")
    parser.add_argument("--bytes", type=int, default=0)
    parser.add_argument("--keep", type=int, default=2)
    parser.add_argument("--wait", action="store_true")
    parser.add_argument("--inherited", action="store_true")
    a = parser.parse_args()
    require(os.geteuid() == 0, "root required")
    private(ROOT)
    if a.action == "monitor":
        try:
            monitor(Catalog())
        except Exception:
            subprocess.run(["logger", "-p", "daemon.err", "-t", "lanshare-ops",
                            "Monitor failed; inspect backup catalog or disk immediately"])
            raise
        return
    with exclusive(LOCK, a.inherited, a.wait):
        cat = Catalog()
        try:
            invoke(cat, a)
        except Exception as exc:
            if a.action in ("maintain", "daily", "seal", "fail", "begin", "stopping", "apply", "success"):
                save(PROBLEM, dict(action=a.action, error=type(exc).__name__, when=int(time.time())))
                monitor(cat)
            raise


if __name__ == "__main__":
    try:
        main()
    except BlockingIOError:
        print("Operation lock occupied; retry later", file=sys.stderr)
        sys.exit(75)
