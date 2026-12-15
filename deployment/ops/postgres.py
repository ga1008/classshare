"""Logical PostgreSQL backups and recovery tests without production connections."""
from __future__ import annotations

import gzip
import os
import shutil
import subprocess as sp
import time
import uuid

from snapshots import GIB, atomic, capacity, require


def docker(*args, **kw):
    return sp.run(["docker", *args], check=True, timeout=kw.pop("timeout", 90),
                  stdout=sp.PIPE, stderr=sp.PIPE, **kw).stdout.decode().strip()


def dump(dest, container):
    # PostgreSQL credentials never leave its own container.
    capacity(dest.parent, GIB)
    def write(f):
        cmd = ["docker", "exec", container, "sh", "-ec",
               'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" '
               '--no-owner --no-privileges --lock-wait-timeout=5s']
        with sp.Popen(cmd, stdin=sp.DEVNULL, stdout=sp.PIPE) as proc:
            try:
                with gzip.GzipFile(fileobj=f, mode="wb", compresslevel=4) as out:
                    shutil.copyfileobj(proc.stdout, out, 512 * 1024)
                require(proc.wait(timeout=60) == 0, "pg_dump failed")
            finally:
                if proc.poll() is None:
                    proc.kill()
    atomic(dest, write)


def validate_sql(path):
    tail = b""
    with gzip.open(path, "rb") as src:
        require(b"PostgreSQL database dump" in src.read(256), "bad pg_dump header")
        while chunk := src.read(512 * 1024):
            tail = (tail + chunk)[-4096:]
    require(b"PostgreSQL database dump complete" in tail, "incomplete pg_dump")


def rehearse(path, image, volume_root=None):
    """Use the local production *image* by digest, a new private data path, no volumes from services."""
    import re
    from pathlib import Path
    require(re.fullmatch(r"sha256:[0-9a-f]{64}", image), "expected immutable PostgreSQL image")
    parent = Path(volume_root or path.parent)
    capacity(parent, 4 * GIB)
    label = uuid.uuid4().hex
    name = "lanshare-verify-" + label
    # The official postgres:16 image declares an anonymous volume. --rm and
    # rm -fv are restricted to this invocation's unique labelled container.
    cid = None
    try:
        cid = docker("run", "-d", "--rm", "--name", name, "--label", "lanshare.test=" + label,
                     "--pull=never", "--network=none", "--memory=400m", "--cpus=0.60",
                     "-e", "POSTGRES_HOST_AUTH_METHOD=trust", image, "postgres",
                     "-c", "listen_addresses=", "-c", "max_wal_size=512MB")
        require(re.fullmatch("[0-9a-f]{64}", cid), "invalid disposable container ID")
        for _ in range(60):
            try:
                docker("exec", cid, "pg_isready", "-U", "postgres", "-h", "/var/run/postgresql")
                # initdb's temporary server is also ready; wait for the final PID 1.
                if docker("exec", cid, "cat", "/proc/1/comm") == "postgres":
                    break
            except sp.CalledProcessError:
                pass
            time.sleep(1)
        else:
            raise RuntimeError("isolated PostgreSQL startup timeout")
        psql = ["docker", "exec", "-i", cid, "psql", "-X", "-v", "ON_ERROR_STOP=1",
                "-U", "postgres", "-d", "postgres", "-q"]
        with gzip.open(path, "rb") as src, sp.Popen(psql, stdin=sp.PIPE, stdout=sp.DEVNULL,
                                                   stderr=sp.DEVNULL) as proc:
            try:
                shutil.copyfileobj(src, proc.stdin, 512 * 1024)
                proc.stdin.close()
                require(proc.wait(timeout=300) == 0, "isolated SQL restore failed")
            finally:
                if proc.poll() is None:
                    proc.kill()
        result = docker("exec", cid, "psql", "-XAt", "-U", "postgres", "-c",
                        "SELECT count(*), (SELECT count(*) FROM pg_index WHERE NOT indisvalid), "
                        "count(*) FILTER (WHERE tablename IN ('teachers','students','course_lessons')) "
                        "FROM pg_tables WHERE schemaname='public'")
        tables, bad, core = map(int, result.split("|"))
        require(tables > 0 and not bad and core == 3, "isolated schema validation failed")
        return dict(tables=tables, invalid_indexes=bad, image=image)
    finally:
        matched = docker("ps", "-aq", "--no-trunc", "--filter", "label=lanshare.test=" + label)
        if matched:
            require(matched == cid and docker("inspect", "-f", "{{.HostConfig.NetworkMode}}", cid)
                    == "none", "unexpected rehearsal instance")
            docker("rm", "-fv", cid)
        require(not docker("ps", "-aq", "--filter", "label=lanshare.test=" + label),
                "temporary container cleanup failed")
