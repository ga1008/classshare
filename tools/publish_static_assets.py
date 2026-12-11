"""Publish image-owned immutable files for nginx; preserve prior release graphs.

Only the main application runs this before accepting requests. The shared volume
contains code assets, never runtime/user data. No implicit retention deletion is
safe while an examination/editor can still import a previous release's chunk.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sys
import tarfile
import tempfile
from typing import BinaryIO

_HEX64 = re.compile(r"^[a-f0-9]{64}$")
RELEASES_SCHEMA = 1
PUBLICATION_LOCK = ".static-publication.lock"


@contextmanager
def _publication_lock(destination: Path):
    """Coordinate publishers and explicit pruning across processes on the volume."""
    destination.mkdir(parents=True, exist_ok=True)
    with (destination / PUBLICATION_LOCK).open("a+b") as handle:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        # Closing the descriptor releases the kernel lock even after a crash.
        yield


def _write_json_atomically(target: Path, payload: dict) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    content = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    descriptor, temporary = tempfile.mkstemp(prefix=".releases-", dir=target.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
        os.chmod(temporary, 0o644)
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _load_release_history(destination: Path) -> list[dict]:
    history_path = destination / "assets" / "releases.json"
    if not history_path.is_file():
        return []
    raw = json.loads(history_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or raw.get("schema") != RELEASES_SCHEMA:
        raise ValueError(f"Unsupported static release history format: {history_path}")
    releases = raw.get("releases")
    if not isinstance(releases, list):
        raise ValueError(f"Invalid static release history entries: {history_path}")
    for entry in releases:
        if (not isinstance(entry, dict) or not _HEX64.fullmatch(str(entry.get("revision", "")))
                or not isinstance(entry.get("directories"), list) or not entry["directories"]
                or not all(isinstance(d, str) and _HEX64.fullmatch(d) for d in entry["directories"])):
            raise ValueError(f"Incomplete static release history: {history_path}")
    return releases


def record_release(destination: Path, revision: str, directories: list[str]) -> dict:
    """Atomically append or refresh a published release entry in assets/releases.json."""
    if not _HEX64.fullmatch(str(revision)):
        raise ValueError(f"Invalid release revision digest: {revision!r}")
    normalized_dirs = sorted({str(d) for d in directories if _HEX64.fullmatch(str(d))})
    releases = _load_release_history(destination)
    releases = [entry for entry in releases if entry.get("revision") != revision]
    record = {
        "revision": revision,
        "published_at": datetime.now(timezone.utc).isoformat(),
        "directories": normalized_dirs,
    }
    releases.append(record)
    payload = {"schema": RELEASES_SCHEMA, "releases": releases}
    _write_json_atomically(destination / "assets" / "releases.json", payload)
    return record


def plan_prune(destination: Path, keep: int = 3) -> dict:
    """Compute directories exclusive to releases older than the newest ``keep`` records.

    Never inspects or deletes untracked directories (including legacy schema-1
    snapshots or manual directories) and never touches ``dist/assets``.
    """
    if not isinstance(keep, int) or keep < 2:
        raise ValueError("keep must be an integer >= 2 so open pages keep loading the prior release")
    releases = _load_release_history(destination)
    if len(releases) <= keep:
        return {
            "mode": "dry-run",
            "keep": keep,
            "total_releases": len(releases),
            "kept_revisions": [str(entry.get("revision") or "") for entry in releases],
            "pruned_revisions": [],
            "candidates": [],
            "candidate_bytes": 0,
            "deleted": [],
        }

    kept_entries = releases[-keep:]
    older_entries = releases[:-keep]
    retained_dirs = {
        str(d)
        for entry in kept_entries
        for d in (entry.get("directories") or [])
        if _HEX64.fullmatch(str(d))
    }
    older_dirs = {
        str(d)
        for entry in older_entries
        for d in (entry.get("directories") or [])
        if _HEX64.fullmatch(str(d))
    }

    assets_root = destination / "assets"
    candidates: list[dict] = []
    total_bytes = 0
    for digest in sorted(older_dirs - retained_dirs):
        target = assets_root / digest
        if target.is_symlink() or not target.is_dir():
            continue
        dir_files = 0
        dir_bytes = 0
        for child in target.rglob("*"):
            if child.is_symlink() or not child.is_file():
                continue
            try:
                dir_bytes += child.stat().st_size
                dir_files += 1
            except OSError:
                continue
        total_bytes += dir_bytes
        candidates.append({"directory": digest, "files": dir_files, "bytes": dir_bytes})

    return {
        "mode": "dry-run",
        "keep": keep,
        "total_releases": len(releases),
        "kept_revisions": [str(entry.get("revision") or "") for entry in kept_entries],
        "pruned_revisions": [str(entry.get("revision") or "") for entry in older_entries],
        "candidates": candidates,
        "candidate_bytes": total_bytes,
        "deleted": [],
    }


def apply_prune(destination: Path, keep: int = 3) -> dict:
    """Remove directories planned by ``plan_prune`` and trim pruned records from releases.json."""
    with _publication_lock(destination):
        return _prune_locked(destination, keep)


def _prune_locked(destination: Path, keep: int) -> dict:
    plan = plan_prune(destination, keep=keep)
    assets_root = destination / "assets"
    deleted: list[str] = []
    for item in plan["candidates"]:
        digest = str(item["directory"])
        if not _HEX64.fullmatch(digest):
            continue
        target = assets_root / digest
        if target.is_symlink() or not target.is_dir():
            continue
        shutil.rmtree(target)
        deleted.append(digest)

    if plan["pruned_revisions"]:
        releases = _load_release_history(destination)
        kept = releases[-keep:]
        _write_json_atomically(
            destination / "assets" / "releases.json",
            {"schema": RELEASES_SCHEMA, "releases": kept},
        )

    return {
        **plan,
        "mode": "apply",
        "deleted": deleted,
    }


def _publish_file(target: Path, content: bytes) -> int:
    if target.exists():
        if hashlib.sha256(target.read_bytes()).digest() != hashlib.sha256(content).digest():
            raise ValueError(f"Published immutable asset collision: {target}")
        return 0
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".publishing-", dir=target.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
        os.chmod(temporary, 0o644)
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return 1


def seed_legacy_vite_assets(stream: BinaryIO, destination: Path) -> int:
    """Seed a pre-graph app's flat Vite assets from docker-cp's tar stream.

    This must run before replacing the old app container on the first upgrade.
    Archive members are validated and read directly; no tar extraction occurs.
    """
    hashed = re.compile(r"^[A-Za-z0-9_.-]+-[A-Za-z0-9_-]{8,}\.[A-Za-z0-9]+(?:\.gz)?$")
    count = 0
    matched = 0
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        for member in archive:
            path = PurePosixPath(member.name)
            if path.is_absolute() or ".." in path.parts or "\\" in member.name:
                raise ValueError("Legacy static archive path escapes asset directory")
            if member.isdir():
                continue
            if not member.isfile():
                raise ValueError("Legacy static archive contains a link or special file")
            # docker cp dir/. emits the contents, while some Docker versions
            # retain the assets/ prefix. Neither permits nested file trees.
            if len(path.parts) > 2 or (len(path.parts) == 2 and path.parts[0] != "assets"):
                raise ValueError("Legacy static archive has an unexpected directory")
            if not hashed.fullmatch(path.name):
                continue
            matched += 1
            if member.size > 64 * 1024 * 1024:
                raise ValueError("Legacy static asset exceeds the code-asset size bound")
            content = archive.extractfile(member).read()
            count += _publish_file(destination / "dist" / "assets" / path.name, content)
    if not matched:
        raise ValueError("Previous application archive contains no recognizable immutable Vite assets")
    return count


def native_hash_directories(source: Path, manifest: dict) -> set[str]:
    revision = manifest.get("revision", "")
    schema = manifest.get("schema")
    if schema not in (1, 2) or not re.fullmatch(r"[a-f0-9]{64}", revision):
        raise ValueError("Invalid static graph publication manifest")
    entries = manifest.get("entries")
    if not isinstance(entries, dict) or not entries:
        raise ValueError("Empty static graph publication manifest")
    hash_directories: set[str] = set()
    for name, relative in entries.items():
        if ".." in PurePosixPath(name).parts or "\\" in name:
            raise ValueError(f"Static graph publication path escapes revision: {name}")
        if schema == 1:
            if relative != f"assets/{revision}/{name}":
                raise ValueError(f"Static graph publication path escapes revision: {name}")
            hash_directories.add(revision)
        else:
            # Schema 2 publishes one directory per content hash. Keep validating
            # the shape so a corrupted manifest cannot publish outside assets/.
            matched = re.fullmatch(r"assets/([a-f0-9]{64})/(.+)", str(relative))
            if matched is None or matched.group(2) != name:
                raise ValueError(f"Static graph publication path escapes revision: {name}")
            hash_directories.add(matched.group(1))
        if not (source / relative).is_file():
            raise FileNotFoundError(f"Incomplete static graph: {relative}")
    return hash_directories


def publish_static_assets(source: Path, destination: Path) -> int:
    with _publication_lock(destination):
        return _publish_locked(source, destination)


def _publish_locked(source: Path, destination: Path) -> int:
    manifest_path = source / "assets" / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError("Run npm run build before publishing static assets")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    hash_directories = native_hash_directories(source, manifest)
    revision = manifest["revision"]
    vite_manifest = json.loads((source / "dist" / "manifest.json").read_text(encoding="utf-8"))
    for entry in vite_manifest.values():
        for name in [entry.get("file"), *entry.get("css", [])]:
            if name and (
                ".." in PurePosixPath(name).parts or not str(name).startswith("assets/")
                or not (source / "dist" / name).is_file()
            ):
                raise FileNotFoundError(f"Incomplete Vite graph: {name}")
        for name in [*entry.get("imports", []), *entry.get("dynamicImports", [])]:
            if name not in vite_manifest:
                raise ValueError(f"Vite graph import missing from manifest: {name}")
    roots = [source / "assets" / directory for directory in sorted(hash_directories)]
    roots.append(source / "dist" / "assets")
    count = 0
    for root in roots:
        if not root.is_dir():
            raise FileNotFoundError(f"Missing built static graph: {root}")
        for file in root.rglob("*"):
            if file.is_symlink():
                raise ValueError(f"Refusing static asset symlink: {file}")
            if not file.is_file():
                continue
            target = destination / file.relative_to(source)
            content = file.read_bytes()
            count += _publish_file(target, content)
    record_release(destination, revision, sorted(hash_directories))
    return count


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("/app/static"))
    parser.add_argument("--destination", type=Path, default=Path("/srv/lanshare-static"))
    parser.add_argument("--seed-vite-tar", choices=["-"], help="Seed the previous app's immutable Vite files from stdin before first cutover")
    parser.add_argument("--prune-keep", type=int, default=None, help="Dry-run prune of static asset directories older than the newest N recorded releases (N >= 2)")
    parser.add_argument("--apply", action="store_true", help="Apply directory removal with --prune-keep (without it, --prune-keep is dry-run only)")
    arguments = parser.parse_args()
    if arguments.apply and arguments.prune_keep is None:
        parser.error("--apply requires --prune-keep N")
    if arguments.prune_keep is not None:
        report = (
            apply_prune(arguments.destination, keep=arguments.prune_keep)
            if arguments.apply
            else plan_prune(arguments.destination, keep=arguments.prune_keep)
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif arguments.seed_vite_tar:
        print(f"Seeded {seed_legacy_vite_assets(sys.stdin.buffer, arguments.destination)} previous Vite files")
    else:
        print(f"Published {publish_static_assets(arguments.source, arguments.destination)} immutable static files")
