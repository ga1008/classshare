"""Prepare verified blobs outside the material tree transaction."""
import hashlib
import hmac
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading

from fastapi import HTTPException

from .file_service import resolve_global_file_path, store_file_object_globally
from .materials_service import normalize_material_path

_CLONE_SLOT = threading.BoundedSemaphore(1)
_MAX_ENTRIES = 5000


def proof_prefix(teacher_id, offering_id):
    return f"lanshare:classroom:{teacher_id}:{offering_id}:"


def verify_manifest(entries, teacher_id, offering_id, files=None):
    """A storage hash alone must never authorize publication of another user's bytes."""
    if not 0 < len(entries) <= _MAX_ENTRIES:
        raise HTTPException(400, "每批请选择 1 到 5000 个文件")
    prefix = proof_prefix(teacher_id, offering_id).encode()
    verified = {}
    prepared = []
    paths = set()
    for entry in entries:
        digest = entry.sha256
        path = normalize_material_path(entry.relative_path)
        if path in paths or any(not p or p in {".", ".."} for p in path.split("/")):
            raise HTTPException(400, f"路径重复或无效：{path}")
        paths.add(path)
        if digest not in verified:
            existing = resolve_global_file_path(digest)
            if existing:
                check = hashlib.sha256(prefix)
                with existing.open("rb") as stream:
                    while chunk := stream.read(1024 * 1024):
                        check.update(chunk)
                    size = stream.tell()
                if hmac.compare_digest(check.hexdigest(), entry.proof):
                    verified[digest] = {"hash": digest, "size": size}
            if digest not in verified and files is not None:
                if digest not in files:
                    raise HTTPException(409, "文件引用已失效，请重试")
                info = store_file_object_globally(files[digest])
                if info["hash"] != digest:
                    raise HTTPException(409, f"文件内容发生变化，请重新选择：{path}")
                verified[digest] = info
        prepared.append({"relative_path": path, "file": None, "info": verified.get(digest), "content_type": None})
    if any("/".join(parts[:i]) in paths for parts in (p.split("/") for p in paths) for i in range(1, len(parts))):
        raise HTTPException(400, "同一路径不能同时是文件和文件夹")
    if files is None:
        return list(verified)
    return prepared


def clone_entries(url):
    match = re.fullmatch(r"https://(github\.com|gitee\.com)/([\w-][\w.-]{0,99})/([\w-][\w.-]{0,99})/?", url.strip(), re.ASCII)
    if not match:
        raise HTTPException(400, "请填写 GitHub 或 Gitee 公开仓库的 HTTPS 地址")
    name = match[3].removesuffix(".git")
    if name.lower() == ".git":
        raise HTTPException(400, "仓库名称无效")
    if not _CLONE_SLOT.acquire(blocking=False):
        raise HTTPException(429, "已有仓库正在克隆，请稍后重试")
    try:
        with tempfile.TemporaryDirectory(prefix="classroom-clone-") as temp:
            root = Path(temp) / "repo"
            env = {k: v for k, v in os.environ.items() if k in {"PATH", "SYSTEMROOT", "SystemRoot", "TEMP", "TMP"}}
            env.update(HOME=temp, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="https")
            result = subprocess.run([
                "git", "-c", "http.followRedirects=false", "-c", "credential.helper=",
                "clone", "--depth=1", "--single-branch", "--no-tags", "--",
                f"https://{match[1]}/{match[2]}/{name}.git", str(root),
            ], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
            if result.returncode:
                raise HTTPException(400, "无法克隆，请检查仓库地址、公开权限和网络")
            paths, total = [], 0
            for path in root.rglob("*"):
                if path.is_symlink():
                    raise HTTPException(400, "暂不支持含符号链接的仓库")
                if path.is_file():
                    total += path.stat().st_size
                    paths.append(path)
                    if total > 256 * 1024**2 or len(paths) > _MAX_ENTRIES:
                        raise HTTPException(413, "仓库超过 256 MiB 或 5000 个文件（含 Git 数据）")
            entries = []
            for path in paths:
                with path.open("rb") as stream:
                    entries.append({"relative_path": f"{name}/{path.relative_to(root).as_posix()}",
                                    "file": None, "info": store_file_object_globally(stream), "content_type": None})
            return entries
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise HTTPException(503, "克隆超时或服务不可用，请稍后重试") from exc
    finally:
        _CLONE_SLOT.release()
