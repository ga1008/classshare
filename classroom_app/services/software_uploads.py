"""Resumable bounded uploads and account-bound proofs of possession.

Only a server-verified payload or a correct fresh challenge response can create a
ready ticket. A public checksum, by itself, is never a capability to read a blob.
"""

import hashlib
import hmac
import logging
import os
import re
import secrets
import threading
import time
from contextlib import contextmanager
from uuid import uuid4

from fastapi import HTTPException

from .. import config
from ..database import get_db_connection
from ..schemas.software_tools import Prepare
from . import file_service as files
from .software_library import lock, template_for, transaction

CHUNK = config.UPLOAD_CHUNK_SIZE_BYTES
TTL = config.CHUNK_UPLOAD_TIMEOUT_HOURS * 3600
IO_SLOTS = threading.BoundedSemaphore(2)
logger = logging.getLogger(__name__)


@contextmanager
def _disk_work():
    if not IO_SLOTS.acquire(blocking=False):
        raise HTTPException(429, "校验繁忙，请稍后重试", headers={"Retry-After": "3"})
    try:
        yield
    except OSError as exc:
        raise HTTPException(503, "存储暂不可用，请稍后重试") from exc
    finally:
        IO_SLOTS.release()


def _signature(teacher, value):
    return hmac.new(config.SECRET_KEY.encode(), f"software/v1:{teacher}:{value}".encode(), "sha256").hexdigest()


def challenge(teacher):
    nonce = f"{int(time.time())}.{secrets.token_hex(16)}"
    return {"challenge": nonce + "." + _signature(teacher, nonce)}


def _stage(identity):
    if not re.fullmatch(r"[0-9a-f]{32}", identity):
        raise ValueError("invalid ticket")
    return config.CHUNKED_UPLOADS_DIR / "software" / (identity + ".part")


def _discard(identity):
    try:
        _stage(identity).unlink(missing_ok=True)
    except OSError:
        logger.warning("Unable to remove software staging file %s", identity)


def expire():
    stamp = int(time.time())
    with transaction() as conn:
        expired = conn.execute("SELECT id FROM software_uploads WHERE expires<=? ORDER BY expires LIMIT 32" +
                               lock(conn), (stamp,)).fetchall()
        for row in expired:
            conn.execute("DELETE FROM software_uploads WHERE id=?", (row["id"],))
    for row in expired:
        _discard(row["id"])


def _verify(path, digest, size, proof=None, nonce=None):
    if not path or not path.is_file() or path.stat().st_size != size:
        return False
    actual = hashlib.sha256()
    salted = hashlib.sha256(nonce.encode()) if proof else None
    with path.open("rb") as stream:
        while block := stream.read(files.HASH_CHUNK_SIZE):
            actual.update(block)
            if salted:
                salted.update(block)
    if actual.hexdigest() != digest:
        return False
    return not salted or hmac.compare_digest(salted.hexdigest(), proof)


def _reply(conn, teacher, row, reused):
    return {"upload_id": row["id"], "received": row["received"], "chunk_size": CHUNK,
            "ready": bool(row["file_hash"]), "reused": reused,
            "template": template_for(conn, teacher, row["digest"]) if row["file_hash"] else None}


def prepare(teacher, payload: Prepare):
    nonce, signature = payload.challenge.rsplit(".", 1)
    if not (0 <= int(time.time()) - int(nonce.split(".")[0]) < 3600 and
            hmac.compare_digest(_signature(teacher, nonce), signature)):
        raise HTTPException(409, "校验已过期，请重新选择文件")
    expire()
    with _disk_work():
        reused = _verify(files.resolve_global_file_path(payload.digest), payload.digest, payload.size,
                         payload.proof, payload.challenge)
    stamp = int(time.time())
    with transaction() as conn:
        # Serialize reservation only; no database lease during proof or network I/O.
        conn.execute("SELECT id FROM teachers WHERE id=?" + lock(conn), (teacher,)).fetchone()
        row = conn.execute("SELECT * FROM software_uploads WHERE teacher_id=? AND digest=?" + lock(conn),
                           (teacher, payload.digest)).fetchone()
        existing = conn.execute("SELECT id FROM software_tools WHERE teacher_id=? AND file_hash=?",
                                (teacher, payload.digest)).fetchone()
        if existing:
            return {"existing_id": existing["id"]}
        if row and (row["file_size"] != payload.size or row["expires"] <= stamp):
            raise HTTPException(409, "文件信息不一致，请重新校验")
        if row and row["filename"] != payload.filename:
            raise HTTPException(409, "相同内容已有未发布文件，请先放弃原文件或使用原文件名")
        if not row:
            count = conn.execute("SELECT COUNT(*) AS n FROM software_uploads WHERE teacher_id=? AND expires>?",
                                 (teacher, stamp)).fetchone()["n"]
            if count >= 10:
                raise HTTPException(429, "有 10 个未发布的安装包，请先完成或取消上传")
            identity = uuid4().hex
            conn.execute("""INSERT INTO software_uploads(id,teacher_id,digest,file_size,filename,expires)
                         VALUES(?,?,?,?,?,?)""",
                         (identity, teacher, payload.digest, payload.size, payload.filename, stamp + TTL))
        else:
            identity = row["id"]
        if reused:
            files.bind_global_file_references(conn, [payload.digest])
            conn.execute("UPDATE software_uploads SET file_hash=digest,received=file_size WHERE id=?", (identity,))
        elif row and not row["file_hash"] and row["received"]:
            path = _stage(identity)
            if not path.is_file() or path.stat().st_size < row["received"]:
                conn.execute("UPDATE software_uploads SET received=0 WHERE id=?", (identity,))
        conn.execute("UPDATE software_uploads SET expires=? WHERE id=?", (stamp + TTL, identity))
        record = conn.execute("SELECT * FROM software_uploads WHERE id=?", (identity,)).fetchone()
        result = _reply(conn, teacher, record, reused)
    if reused:
        _discard(identity)
    return result


def _ticket(conn, teacher, identity, write=False):
    row = conn.execute("SELECT * FROM software_uploads WHERE id=? AND teacher_id=?" + (lock(conn) if write else ""),
                       (identity, teacher)).fetchone()
    if not row or row["expires"] <= int(time.time()):
        raise HTTPException(404, "上传已结束或过期，请重新选择文件")
    return row


def cancel(teacher, identity):
    with transaction() as conn:
        _ticket(conn, teacher, identity, True)
        conn.execute("DELETE FROM software_uploads WHERE id=?", (identity,))
    _discard(identity)
    return {"cancelled": True}


def append(teacher, identity, offset, block):
    try:
        with transaction() as conn:
            row = _ticket(conn, teacher, identity, True)
            if row["file_hash"] or offset != row["received"]:
                raise HTTPException(409, "上传位置已变化，请重试续传")
            if not block or len(block) != min(CHUNK, row["file_size"] - offset):
                raise HTTPException(422, "分片长度不正确")
            path = _stage(identity)
            path.parent.mkdir(exist_ok=True, parents=True)
            # The committed offset is authoritative, including after power loss.
            with path.open("r+b" if offset else "wb") as stream:
                if stream.seek(0, os.SEEK_END) < offset:
                    raise HTTPException(409, "分片不完整，请重新选择文件")
                stream.seek(offset)
                stream.write(block)
                stream.truncate()
                stream.flush()
                os.fsync(stream.fileno())
            end = offset + len(block)
            conn.execute("UPDATE software_uploads SET received=?,expires=? WHERE id=?",
                         (end, int(time.time()) + TTL, identity))
        return {"received": end}
    except OSError as exc:
        raise HTTPException(503, "暂时无法保存分片，请重试") from exc


def complete(teacher, identity):
    with get_db_connection() as conn:
        row = _ticket(conn, teacher, identity)
        if row["file_hash"]:
            return _reply(conn, teacher, row, True)
        if row["received"] != row["file_size"]:
            raise HTTPException(409, "请先完成文件上传")
    path, digest = _stage(identity), row["digest"]
    # At full length no further appends are accepted. The expensive reads run
    # outside the transaction; the ticket and global binding are checked again.
    with _disk_work():
        if not _verify(path, digest, row["file_size"]):
            with transaction() as conn:
                current = _ticket(conn, teacher, identity, True)
                if current["file_hash"]:
                    return _reply(conn, teacher, current, True)
                if current["received"] == row["file_size"]:
                    conn.execute("UPDATE software_uploads SET received=0 WHERE id=?", (identity,))
            raise HTTPException(422, "SHA-256 校验未通过，请重新选择原文件")
        with path.open("rb") as stream:
            stored = files.store_file_object_globally(stream)
        if (stored["hash"] != digest or stored["size"] != row["file_size"] or
                not _verify(files.resolve_global_file_path(digest), digest, row["file_size"])):
            raise HTTPException(409, "存储校验失败，请联系管理员")
    with transaction() as conn:
        current = _ticket(conn, teacher, identity, True)
        if current["received"] != current["file_size"]:
            raise HTTPException(409, "文件已变化，请重试")
        files.bind_global_file_references(conn, [digest])
        conn.execute("UPDATE software_uploads SET file_hash=digest,expires=? WHERE id=?",
                     (int(time.time()) + TTL, identity))
        result = _reply(conn, teacher, {**dict(current), "file_hash": digest}, False)
    _discard(identity)
    return result
