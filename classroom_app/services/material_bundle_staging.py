"""Process-owned staging for material ZIPs on their publication volume."""
from __future__ import annotations

import errno
import os
from contextlib import contextmanager
from itertools import islice
from pathlib import Path

from .material_signature_service import bundle_artifact_target


class MaterialBundleStageBusy(OSError):
    """A live process holds the staging lock."""


def _is_redirected(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _require_directory(path: Path) -> None:
    if _is_redirected(path) or not path.is_dir():
        raise OSError("材料打包暂存目录不可用，已保留原文件。")


@contextmanager
def bundle_staging_lock(bundle_id: str):
    target = bundle_artifact_target(bundle_id)
    root = target.parent.parent / ".staging"
    root.parent.mkdir(parents=True, exist_ok=True)
    _require_directory(root.parent)
    root.mkdir(exist_ok=True)
    _require_directory(root)
    locks = root / "locks"
    locks.mkdir(exist_ok=True)
    _require_directory(locks)
    # Never unlink a lock inode. The first two hexadecimal digits bound the
    # pool to 256 files regardless of the number of bundles ever processed.
    lock_path = locks / f"{bundle_id[:2]}.lock"
    if _is_redirected(lock_path) or (lock_path.exists() and not lock_path.is_file()):
        raise OSError("材料打包暂存锁不可用。")
    with lock_path.open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                raise
            raise MaterialBundleStageBusy("材料打包暂存文件正被使用，请稍后重试。") from exc
        # Descriptor close or process exit releases the lock on both engines.
        yield root / bundle_id


def _owner_prefix(bundle_id: str, job_id: int) -> str:
    return f".lanshare-stage-v1-{bundle_id}-{int(job_id)}-"


def clear_bundle_staging(directory: Path, bundle_id: str, job_id: int, last_attempt: int) -> None:
    """Clear the exact confirmed attempt while the caller holds its staging lock."""
    if directory.name != bundle_id or _is_redirected(directory):
        raise OSError("材料打包暂存目录归属不符，已保留原文件。")
    if not directory.exists():
        return
    _require_directory(directory)
    # A SIGKILL between mkdir and creating the marker can leave only an empty
    # directory. rmdir never removes unowned contents in that window.
    with os.scandir(directory) as entries:
        names = {entry.name for entry in islice(entries, 3)}
    if not names:
        directory.rmdir()
        return
    prefix = _owner_prefix(bundle_id, job_id)
    markers = names - {"output.zip"}
    if len(markers) != 1:
        raise OSError("材料打包暂存目录含有未知文件，已保留原文件。")
    owner = markers.pop()
    attempt = owner.removeprefix(prefix)
    if (not owner.startswith(prefix) or not attempt.isascii() or not attempt.isdecimal()
            or len(attempt) > 10 or not 1 <= int(attempt) <= last_attempt):
        raise OSError("材料打包暂存文件的任务或尝试编号不符，已保留原文件。")
    marker = directory / owner
    _require_directory(marker)
    with os.scandir(marker) as entries:
        if next(entries, None) is not None:
            raise OSError("材料打包暂存归属标记含有未知文件，已保留原文件。")
    if "output.zip" in names:
        archive = directory / "output.zip"
        if _is_redirected(archive) or not archive.is_file():
            raise OSError("材料打包暂存 ZIP 类型不符，已保留原文件。")
        archive.unlink()
    marker.rmdir()
    directory.rmdir()


@contextmanager
def prepare_bundle_staging(directory: Path, bundle_id: str, job_id: int, attempt: int):
    """Create one owned directory; remove no data outside it, even on errors."""
    directory.mkdir()
    try:
        # An empty directory is an atomic ownership marker, unlike marker
        # contents interrupted midway through a file write.
        (directory / f"{_owner_prefix(bundle_id, job_id)}{attempt}").mkdir()
        yield directory / "output.zip"
    finally:
        clear_bundle_staging(directory, bundle_id, job_id, attempt)
