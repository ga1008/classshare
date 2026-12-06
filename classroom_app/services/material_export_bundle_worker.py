"""Build a bounded, lease-fenced archive for the existing signature export workflow."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import time
import zipfile
from datetime import datetime
from pathlib import Path

from ..database import get_db_connection
from ..db.connection import get_configured_db_engine
from . import signature_service
from .ai_durable_job_service import JOB_DEAD_LETTER, JOB_REVIEW_REQUIRED
from .material_bundle_staging import bundle_staging_lock, clear_bundle_staging, prepare_bundle_staging
from .material_signature_service import build_document_artifact, bundle_artifact_target, dumps, load_material
from .material_workflow_storage_service import ready_bundle_has_room


MAX_BUNDLE_BYTES = 256 * 1024 * 1024
_DISK_RESERVE_BYTES = 512 * 1024 * 1024
_PROGRESS_INTERVAL_SECONDS = 1.0
_LOGGER = logging.getLogger(__name__)


class MaterialExportLeaseLost(RuntimeError):
    """Another attempt owns the job or its lease has expired."""


def _locked_job(conn, bundle_id: str, job_id: int):
    postgres = get_configured_db_engine() == "postgres"
    if not postgres and not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    sql = """
        SELECT status, lease_token, lease_expires_at, attempt_count, max_attempts
        FROM ai_jobs
        WHERE id = ? AND task_type = 'material_export_bundle' AND dedupe_key = ?
    """
    return conn.execute(sql + (" FOR UPDATE" if postgres else ""), (int(job_id), f"material-export-bundle:{bundle_id}")).fetchone()


def _require_lease(conn, bundle_id: str, job_id: int, lease_token: str):
    row = _locked_job(conn, bundle_id, job_id)
    if (not row or row["status"] != "running" or row["lease_token"] != lease_token
            or str(row["lease_expires_at"] or "") <= datetime.now().isoformat(timespec="seconds")):
        raise MaterialExportLeaseLost("材料打包执行许可已变更。")
    return row


def _start_attempt(bundle_id: str, job_id: int, lease_token: str):
    with get_db_connection() as conn:
        job = _require_lease(conn, bundle_id, job_id, lease_token)
        attempt = int(job["attempt_count"])
        row = conn.execute("SELECT * FROM material_export_bundles WHERE id = ?", (bundle_id,)).fetchone()
        if (not row or row["status"] in {"ready", "expired"}
                or datetime.fromisoformat(str(row["expires_at"])) <= datetime.now()):
            return None, attempt, False
        if row["status"] not in {"queued", "running", "failed"}:
            raise RuntimeError("打包尚未确认。")
        if attempt > job["max_attempts"]:
            return None, attempt, True
        if not ready_bundle_has_room(conn, 1):
            raise OSError("材料打包成品存储已满，请稍后重试。")
        conn.execute("""
            UPDATE material_export_bundles
            SET status = 'running', results_json = '[]', error_message = '', updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
        """, (bundle_id,))
        return dict(row), attempt, False


def _document_bytes(user, doc, *, allow_incomplete):
    with get_db_connection() as conn:
        # The builder rereads assessment and signature inputs. Use one snapshot
        # for that reread and the version/authority decision, without write locks.
        if get_configured_db_engine() == "postgres":
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        elif not conn.in_transaction:
            conn.execute("BEGIN")
        current = load_material(conn, user, doc, write=False)
        if (current["material_revision"] != doc["material_revision"]
                or current["content_fingerprint"] != doc["content_fingerprint"]
                or str(current["row"].get("updated_at") or "") != doc["updated_at"]):
            raise ValueError("材料在确认打包后已更新，请重新选择打包。")
        return build_document_artifact(conn, current, allow_incomplete=allow_incomplete, ensure_schema=False)


def _record_progress(bundle_id: str, job_id: int, lease_token: str, results: list[dict]) -> bool:
    with get_db_connection() as conn:
        _require_lease(conn, bundle_id, job_id, lease_token)
        cursor = conn.execute("""
            UPDATE material_export_bundles SET results_json = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND status = 'running' AND expires_at > ?
        """, (dumps(results), bundle_id, datetime.now().isoformat()))
        return cursor.rowcount == 1


def _archive_metadata(stage: Path, bundle_id: str) -> dict:
    with stage.open("rb+") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
        os.fsync(source.fileno())
    return {"bundle_id": bundle_id, "hash": digest, "size": stage.stat().st_size,
            "filename": "材料打包.zip", "media_type": "application/zip", "suffix": ".zip", "area": "bundles"}


def _publish_attempt(bundle_id, job_id, lease_token, stage, target, stored, results):
    with get_db_connection() as conn:
        _require_lease(conn, bundle_id, job_id, lease_token)
        if stored and not ready_bundle_has_room(conn, stored["size"], publishing=True):
            raise OSError("材料打包成品存储已满，请稍后重试。")
        cursor = conn.execute("""
            UPDATE material_export_bundles
            SET status = ?, results_json = ?, artifact_json = ?, error_message = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND status = 'running' AND expires_at > ?
        """, ("ready" if stored else "failed", dumps(results), dumps(stored),
              "部分文档未能打包，请查看清单。" if stored and any(result["status"] == "failed" for result in results) else "",
              bundle_id, datetime.now().isoformat()))
        if cursor.rowcount != 1 or not stored:
            return
        # Keep the job row locked until commit, excluding new attempts while
        # publishing. A crash between replace and DB commit leaves one known
        # path. Retry can replace it and the existing expiry policy can reap it.
        os.replace(stage, target)
        if os.name == "posix":
            descriptor = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)


def process_export_bundle(bundle_id: str, *, job_id: int, lease_token: str) -> None:
    if not lease_token:
        raise MaterialExportLeaseLost("缺少有效的材料打包执行许可。")
    # The file lock precedes starting the DB attempt. A still-running old
    # process can lose its DB lease without surrendering access to its ZIP.
    with bundle_staging_lock(bundle_id) as directory:
        row, attempt, exhausted = _start_attempt(bundle_id, job_id, lease_token)
        clear_bundle_staging(directory, bundle_id, job_id, attempt)
        if exhausted:
            raise RuntimeError("材料打包已达到重试上限。")
        if row is None:
            return
        target = bundle_artifact_target(bundle_id)
        target.parent.mkdir(parents=True, exist_ok=True)
        with prepare_bundle_staging(directory, bundle_id, job_id, attempt) as stage:
            _LOGGER.info("Material bundle staging prepared job=%s attempt=%s path=%s", job_id, attempt, stage)
            if directory.stat().st_dev != target.parent.stat().st_dev:
                raise OSError("材料打包暂存与成品必须位于同一文件系统。")
            _build_export_archive(bundle_id, job_id, lease_token, row, stage, target)


def _build_export_archive(bundle_id, job_id, lease_token, row, stage, target):
    user = {"role": row["owner_role"], "id": row["owner_id"]}
    plan = json.loads(row["plan_json"])
    results = []
    included_bytes = 0
    next_progress = time.monotonic() + _PROGRESS_INTERVAL_SECONDS
    # The canonical builders each return one DOCX in memory. DOCX is already
    # compressed, so write each member once and keep the aggregate on disk.
    with zipfile.ZipFile(stage, "w", compression=zipfile.ZIP_STORED) as archive:
        for index, doc in enumerate(plan["documents"], 1):
            result = {key: doc[key] for key in ("material_type", "material_id", "title")}
            try:
                artifact = _document_bytes(user, doc, allow_incomplete=plan["allow_incomplete"])
                size = len(artifact.content)
                if included_bytes + size > MAX_BUNDLE_BYTES:
                    raise ValueError("本次文档超过256MB，请分批打包。")
            except (signature_service.SignatureServiceError, ValueError) as exc:
                result.update(status="failed", error=getattr(exc, "message", str(exc))[:500])
            else:
                if shutil.disk_usage(target.parent).free < _DISK_RESERVE_BYTES + size:
                    raise OSError("打包磁盘空间不足，请稍后重试。")
                safe_name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", artifact.filename)[:180]
                member = f"{index:03d}-{safe_name}"
                archive.writestr(member, artifact.content)
                included_bytes += size
                result.update(status="included", filename=member, incomplete=not doc["complete"])
            finally:
                artifact = None
            results.append(result)
            if time.monotonic() >= next_progress:
                if not _record_progress(bundle_id, job_id, lease_token, results):
                    return
                next_progress = time.monotonic() + _PROGRESS_INTERVAL_SECONDS
        archive.writestr("打包清单.json", json.dumps(results, ensure_ascii=False, indent=2))
    stored = _archive_metadata(stage, bundle_id) if any(result["status"] == "included" for result in results) else {}
    _publish_attempt(bundle_id, job_id, lease_token, stage, target, stored, results)


def mark_export_bundle_failed(conn, bundle_id: str, message: str, *, job_id: int, attempt_count: int) -> None:
    row = _locked_job(conn, bundle_id, job_id)
    if not row or row["status"] not in {JOB_DEAD_LETTER, JOB_REVIEW_REQUIRED} or int(row["attempt_count"]) != attempt_count:
        return
    conn.execute("""
        UPDATE material_export_bundles SET status = 'failed', error_message = ?, updated_at = CURRENT_TIMESTAMP
        WHERE id = ? AND status IN ('queued','running')
    """, (message[:500], bundle_id))
