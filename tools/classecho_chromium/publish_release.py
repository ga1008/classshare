"""Publish ClassEcho packages and rotate complete releases after verified backup."""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

if __package__:
    from . import release_store as store
else:
    import release_store as store

ORIGIN = "https://guardianangel.net.cn"
BACKUPS = (Path("E:/ClassEcho-Backups") if os.name == "nt" else
           Path.home() / "ClassEcho-Backups") / "releases"
RELEASES = Path("E:/Projects/ClassEcho/release") if os.name == "nt" else None

# The nginx process lives outside the application container's PID namespace.
# Check only the exact device/inode pairs about to be retired, on the host.
READERS = """
import glob, json, os, sys, time
targets = {tuple(pair) for pair in json.loads(sys.argv[1])}
def busy():
    if os.geteuid() != 0 or not os.path.isdir('/proc/self/fd'):
        raise RuntimeError('Cannot inspect active downloads')
    for fd in glob.iglob('/proc/[0-9]*/fd/*'):
        try:
            s = os.stat(fd)
        except (FileNotFoundError, ProcessLookupError):
            continue
        if (s.st_dev, s.st_ino) in targets:
            return True
    return False

for attempt in range(4):
    if not busy():
        break
    if attempt == 3:
        raise RuntimeError('Download in progress. Old packages retained, retry --sync later.')
    time.sleep(5)
"""


def asset_url(name, row):
    store.version(name)
    store.require(store.HASH.fullmatch(row["sha"]) and row["size"] > 0, "Invalid package metadata")
    return f"/static/assets/{row['sha']}/{name}"


def remote(host, identity):
    # Send exactly the same store implementation used by the local planner.
    code = Path(store.__file__).read_text("utf-8")

    def call(action, *, stream=None, readers=None, **params):
        payload = json.dumps({"action": action, **params}, separators=(",", ":"))
        cmd = shlex.join(["docker", "compose", "exec", "-T", "app", "ionice", "-c3",
                          "nice", "-n", "15", "python", "-B", "-c", code, payload])
        if action == "retire":
            store.require(readers, "Missing retirement identities")
            cmd = shlex.join(["python3", "-B", "-c", READERS, json.dumps(readers)]) + " && " + cmd
        result = subprocess.run(
            ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ServerAliveInterval=15",
             "-o", "ConnectTimeout=12", "-o", "ConnectionAttempts=3", "-o", "IdentitiesOnly=yes",
             "-i", str(identity), "--", host, "cd /lanshare && " + cmd],
            stdin=stream if stream is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE, check=True, timeout=1800)
        return json.loads(result.stdout)

    return call


def checksum(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def local_package(path):
    store.version(path.name)
    store.require(path.is_file() and path.stat().st_size > 0, "Missing or empty package")
    sha = checksum(path)
    store.require(path.with_suffix(".sha256").read_text("ascii").strip() == sha + "  " + path.name,
                  f"Unexpected package hash: {path.name}")
    return {"sha": sha, "size": path.stat().st_size}


def archive(root, name, row, source=None):
    """Keep an independent, write-once, checked copy even if builds get removed."""
    url = ORIGIN + asset_url(name, row)
    folder = root.absolute() / ("ClassEcho-" + store.label(store.version(name)))
    folder.mkdir(parents=True, exist_ok=True)
    store.require(folder.resolve() == folder, f"Unsafe archive directory: {folder}")
    package = folder / name
    sidecar = package.with_suffix(".sha256")
    metadata = (row["sha"] + "  " + name + "\n").encode("ascii")

    def install(staged, target):
        # Exclusive creation on NTFS. Only the temporary link is removed at exit.
        try:
            os.link(staged, target)
        except FileExistsError:
            pass

    with tempfile.TemporaryDirectory(dir=folder, prefix=".incoming-") as temp:
        work = Path(temp)
        if not package.exists():
            store.require(shutil.disk_usage(folder).free > row["size"], "Not enough local backup space")
            staged = work / name
            if source is not None and source.is_file():
                shutil.copyfile(source, staged)
            else:
                # A different publishing workstation may lack older build outputs.
                with urllib.request.urlopen(url, timeout=60) as response, staged.open("xb") as out:
                    store.require(response.status == 200 and response.geturl() == url and
                                  int(response.headers["Content-Length"]) == row["size"], "Backup download failed")
                    shutil.copyfileobj(response, out, 1024 * 1024)
            with staged.open("r+b") as f:
                os.fsync(f.fileno())
            store.require(staged.stat().st_size == row["size"] and checksum(staged) == row["sha"],
                          f"Cannot verify local backup: {name}")
            install(staged, package)
        if not sidecar.exists():
            staged = work / sidecar.name
            staged.write_bytes(metadata)
            install(staged, sidecar)
        if source is not None and source.is_file():
            store.require(not package.samefile(source), "Backup must be independent of build output")
            files = source.with_suffix(".files.txt")
            if files.is_file() and not package.with_suffix(".files.txt").exists():
                # Only attach manifests whose build matches the archived object.
                if source.with_suffix(".sha256").is_file() and \
                        source.with_suffix(".sha256").read_bytes().strip() == metadata.strip():
                    staged = work / files.name
                    shutil.copyfile(files, staged)
                    install(staged, package.with_suffix(".files.txt"))
    store.require(package.resolve() == package and sidecar.resolve() == sidecar and
                  package.stat().st_size == row["size"] and checksum(package) == row["sha"] and
                  sidecar.read_bytes().strip() == metadata.strip(), f"Backup integrity failed: {name}")
    return package


def probe(name, row, package):
    """Exercise both a fresh download and a resumed transfer against the public URL."""
    url = ORIGIN + asset_url(name, row)
    length = min(65536, row["size"])
    with package.open("rb") as local:
        for start in sorted({0, row["size"] - length}):
            end = start + length - 1
            req = urllib.request.Request(url, headers={"Range": f"bytes={start}-{end}",
                                         "Accept-Encoding": "identity", "Cache-Control": "no-cache"})
            local.seek(start)
            expected = local.read(length)
            for attempt in range(3):
                try:
                    with urllib.request.urlopen(req, timeout=12) as response:
                        store.require(response.status == 206 and response.geturl() == url and
                                      response.headers.get("Content-Range") == f"bytes {start}-{end}/{row['size']}" and
                                      response.read(length + 1) == expected and len(expected) == length,
                                      f"Download check failed: {name}")
                    break
                except (OSError, http.client.HTTPException) as exc:
                    if isinstance(exc, urllib.error.HTTPError) and exc.code not in (408, 429, 500, 502, 503, 504):
                        raise
                    if attempt == 2:
                        raise OSError(f"Download check failed after 3 attempts: {name}: {exc}") from exc
                    print(f"Retrying download check: {name} at byte {start}", file=sys.stderr)
                    time.sleep(1 + attempt)


def stamp(path):
    s = path.stat()
    return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def reconcile(call, rows, backups, releases):
    plan = store.plan(rows)
    token = store.fingerprint(rows)
    retained = {n: r for n, r in rows.items() if n not in plan["remove"]}
    store.require(call("verify", fingerprint=token) == rows, "Server verification changed")
    copies = {}
    for name, row in rows.items():
        source = releases / ("ClassEcho-" + store.label(store.version(name))) / name if releases else None
        saved = archive(backups, name, row, source)
        copies[name] = (saved, stamp(saved))
    for name, row in retained.items():
        probe(name, row, copies[name][0])
    if plan["remove"]:
        store.require(all(p.is_file() and stamp(p) == s for p, s in copies.values()),
                      "Archive changed during verification")
        readers = [(rows[n]["dev"], rows[n]["ino"]) for n in plan["remove"]]
        remaining = call("retire", fingerprint=token, names=plan["remove"], readers=readers)
        store.require(remaining == retained, "Remaining packages changed")
        for name, row in retained.items():
            probe(name, row, copies[name][0])
    else:
        store.require(call("list") == rows, "Concurrent release detected, retry sync")
    return {"keep": plan["keep"], "pending": plan["pending"], "removed": plan["remove"],
            "backed_up": sorted(copies), "backup_root": str(backups)}


def run(call, packages, backups, releases):
    inputs = {p.name: (p, local_package(p)) for p in packages}
    store.require(len(inputs) == len(packages) and len({store.version(n) for n in inputs}) <= 1,
                  "Pass one release per invocation")
    rows = call("list")
    if inputs:
        saved = {}
        for name, (path, row) in inputs.items():
            store.require(name not in rows or rows[name]["sha"] == row["sha"],
                          f"Cannot replace published bytes for {name}")
            store.require(name not in store.plan({**rows, name: row})["remove"], "Superseded release")
            saved[name] = archive(backups, name, row, path)
        for name, (_, row) in inputs.items():
            if name not in rows:
                with saved[name].open("rb") as stream:
                    rows = call("upload", stream=stream, name=name, **row)
            store.require(rows[name]["sha"] == row["sha"], "Uploaded object mismatch")
            print(asset_url(name, row), flush=True)
        plan = store.plan(rows)
        if store.label(store.version(next(iter(inputs)))) in plan["pending"]:
            # A single upload is a valid operation but cannot displace a working pair.
            for name in inputs:
                probe(name, rows[name], saved[name])
            return {"keep": plan["keep"], "pending": plan["pending"], "removed": [],
                    "backed_up": sorted(saved), "backup_root": str(backups)}
    return reconcile(call, rows, backups, releases)


def publish(host, identity, path, *, backup_root=BACKUPS, release_root=None):
    return run(remote(host, identity), [path], backup_root, release_root or path.parent.parent)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--identity", type=Path, required=True)
    parser.add_argument("--backup-root", type=Path, default=BACKUPS)
    parser.add_argument("--release-root", type=Path, help="Folder containing ClassEcho-X.Y.Z outputs")
    parser.add_argument("--sync", action="store_true", help="Resume verification, archiving and rotation without uploading")
    parser.add_argument("package", type=Path, nargs="*")
    args = parser.parse_args()
    if args.sync == bool(args.package):
        parser.error("Specify either one release's package(s) or --sync")
    releases = args.release_root or (args.package[0].parent.parent if args.package else RELEASES)
    try:
        report = run(remote(args.host, args.identity), args.package, args.backup_root, releases)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Publication not confirmed: {error}\nCheck uploaded URLs, then retry this command or --sync.\n")
    print(json.dumps(report, ensure_ascii=False), file=sys.stderr)


if __name__ == "__main__":
    main()
