"""Reverse just the files introduced by a failed deployment before migration."""
from __future__ import annotations

import base64
import os
import re
import stat
import tarfile
from pathlib import Path

from catalog import APP, descriptor, same
from snapshots import DATA, atomic, copy_hash, read, regular, require, safe_key, save, sha, stamp
from postgres import docker

BLOCKED = {*DATA, "logs", ".git", ".codex-temp", ".deploy_tmp", "node_modules", "venv", ".venv"}


def destination(app, name):
    key = safe_key(name)
    require(not BLOCKED.intersection(key.parts) and
            not name.startswith(("tools/guardianangel.net.cn_nginx", "tools/cert-",
                                 "doc/online-data-backups/")) and
            not name.lower().endswith((".env", ".pem", ".key", ".pfx", ".csr", ".crt")),
            "protected deployment path")
    p = app / name
    require(p.resolve() == p and not p.is_symlink(), "redirected code path")
    if p.exists():
        regular(p)
    return p


def write_file(path, source, digest, mode):
    def write(f):
        require(copy_hash(source, f) == digest, "archive payload changed")
        os.fchmod(f.fileno(), mode & 0o755)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    atomic(path, write)


def journal(cat, row, archive, app=APP):
    require(row["phase"] == "building", "deployment not preparing")
    paths = cat.paths(row)
    wanted = {}
    with tarfile.open(archive, "r|gz") as tar:
        for m in tar:
            require(m.isfile() and m.name not in wanted, "unexpected release entry")
            p = destination(app, m.name)
            with tar.extractfile(m) as f:
                wanted[m.name] = [sha(p) if p.exists() else None, copy_hash(f)]
    require(wanted, "empty release")
    # Prove every overwritten file exists in the rollback archive before mutation.
    expected = {k for k, (before, _) in wanted.items() if before is not None}
    with tarfile.open(paths["code"], "r|gz") as tar:
        for m in tar:
            k = m.name.removeprefix("./")
            if k in expected:
                require(m.isfile(), "unsupported rollback member")
                with tar.extractfile(m) as f:
                    require(copy_hash(f) == wanted[k][0], "rollback mismatch")
                expected.remove(k)
    require(not expected, "rollback coverage incomplete")
    env = app / "docker.env"
    s = regular(env)
    save(paths["journal"], dict(files=wanted, env=base64.b64encode(env.read_bytes()).decode(),
                                mode=s.st_mode))
    row["receipts"].update({k: descriptor(paths[k]) for k in ("code", "journal")})
    cat.persist()
    with tarfile.open(archive, "r|gz") as tar:
        for m in tar:
            before, after = wanted[m.name]
            p = destination(app, m.name)
            require((sha(p) if p.exists() else None) == before, "source modified concurrently")
            if before != after:
                with tar.extractfile(m) as f:
                    write_file(p, f, after, 0o755 if m.mode & 0o111 else 0o644)


def rollback(cat, row, app=APP):
    require(row["phase"] in ("building", "stopping"), "automatic rollback after migration refused")
    if "journal" not in row["receipts"]:
        return
    paths = cat.paths(row)
    for k in ("code", "journal"):
        same(paths[k], row["receipts"][k])
    info = read(paths["journal"])
    env = app / "docker.env"
    regular(env)
    before_env = base64.b64decode(info["env"])
    def without_release(data):
        return [x for x in data.splitlines() if x and not x.startswith(b"LANSHARE_RELEASE_ID=")]
    require(without_release(env.read_bytes()) == without_release(before_env), "configuration drift")
    changed, new = set(), {}
    for name, (old, deployed) in info["files"].items():
        p = destination(app, name)
        now = sha(p) if p.exists() else None
        require(now in (old, deployed), "unrelated edit; rollback stopped")
        if now != old:
            if old is None:
                new[p] = deployed
            else:
                changed.add(name)
    with tarfile.open(paths["code"], "r|gz") as tar:
        for m in tar:
            k = m.name.removeprefix("./")
            if k in changed:
                p = destination(app, k)
                require(sha(p) == info["files"][k][1], "concurrent update")
                with tar.extractfile(m) as f:
                    write_file(p, f, info["files"][k][0], m.mode)
                changed.remove(k)
    require(not changed, "rollback archive incomplete")
    for p, value in new.items():
        require(sha(p) == value, "new file changed")
        p.unlink()
    if env.read_bytes() != before_env:
        atomic(env, lambda f: f.write(before_env))
        os.chmod(env, stat.S_IMODE(info["mode"]))
    for key, (old, _) in info["files"].items():
        p = destination(app, key)
        require((sha(p) if p.exists() else None) == old, "rollback failed")


def recover(cat, row):
    phase = row["phase"]
    if phase in ("building", "stopping"):
        rollback(cat, row)
        if row.get("previous_image"):
            docker("image", "tag", row["previous_image"], "lanshare-app:latest")
        if phase == "stopping":
            for cid in row["writers"]:
                if docker("inspect", "-f", "{{.State.Running}}", cid) == "false":
                    docker("start", cid)
        row["phase"] = "reverted"
    elif phase in ("migrating", "intervention"):
        row["phase"] = "intervention"
    else:
        return
    cat.persist()
