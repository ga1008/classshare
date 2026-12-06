"""Bounded expiry cleanup for temporary ZIPs; approval snapshots remain auditable."""
from datetime import datetime, timedelta

from ..database import get_db_connection
from ..db.connection import get_configured_db_engine
from .material_bundle_staging import bundle_staging_lock, clear_bundle_staging
from .material_signature_service import artifact_path, bundle_artifact_target, json_object
from .signature_service import SignatureServiceError


_READY_BUNDLE_LIMIT_BYTES = 2 * 1024 * 1024 * 1024
_READY_BUNDLE_LOCK = (0x4C534D42, 2)


def ready_bundle_has_room(conn, additional_bytes: int, *, publishing: bool = False) -> bool:
    postgres = get_configured_db_engine() == "postgres"
    if publishing and postgres:
        conn.execute("SELECT pg_advisory_xact_lock(?, ?)", _READY_BUNDLE_LOCK)
    size = "(artifact_json::jsonb ->> 'size')::bigint" if postgres else "CAST(json_extract(artifact_json, '$.size') AS INTEGER)"
    row = conn.execute(f"SELECT COALESCE(SUM({size}), 0) AS bytes FROM material_export_bundles WHERE status = 'ready'").fetchone()
    # Count ready results until physical expiry cleanup, including existing ZIPs.
    return int(row["bytes"]) + additional_bytes <= _READY_BUNDLE_LIMIT_BYTES


def ensure_material_workflow_cleanup_task(conn):
    from .scheduled_task_service import schedule_task

    return schedule_task(conn, task_kind="material_workflow_cleanup", run_at=datetime.now() + timedelta(minutes=30),
        payload={}, dedupe_key="material-workflows:cleanup", recurrence_seconds=86400,
        title="Expired material ZIP cleanup", priority=95, max_attempts=3, replace=False)


def cleanup_expired_bundles(task=None):
    now = datetime.now().isoformat()
    # Give a download that was already authorized time to open the file.
    cutoff = (datetime.now() - timedelta(minutes=15)).isoformat()
    count = 0
    with get_db_connection() as conn:
        rows = conn.execute(f"""
            SELECT id FROM material_export_bundles WHERE {_EXPIRY_CONDITION}
            ORDER BY expires_at, id LIMIT 200
        """, (cutoff,)).fetchall()
    for candidate in rows:
        bundle_id = candidate["id"]
        try:
            with get_db_connection() as conn:
                claimed = conn.execute(f"""
                    UPDATE material_export_bundles SET status = 'expired', updated_at = CURRENT_TIMESTAMP
                    WHERE id = ? AND {_EXPIRY_CONDITION} RETURNING artifact_json
                """, (bundle_id, cutoff)).fetchone()
                if not claimed:
                    continue
                artifact = json_object(claimed["artifact_json"])
                try:
                    _remove_expired_v2_files(conn, bundle_id)
                except SignatureServiceError:
                    # A legacy identifier need not follow the v2 path format.
                    pass
                if artifact and not artifact.get("bundle_id"):
                    _unlink_unshared_legacy_file(conn, bundle_id, artifact, now)
                conn.execute("UPDATE material_export_bundles SET artifact_json = '{}' WHERE id = ?", (bundle_id,))
                count += 1
        except OSError:
            # A download may still hold the file. Roll back this row and retry
            # on the next scheduled pass, with other expired rows unaffected.
            continue
    return f"expired material bundles={count}"


_EXPIRY_CONDITION = """
    expires_at < ? AND status <> 'expired'
    AND NOT EXISTS (
        SELECT 1 FROM ai_jobs
        WHERE dedupe_key = 'material-export-bundle:' || material_export_bundles.id
          AND ai_jobs.status IN ('queued', 'running', 'retry_wait', 'result_ready')
    )
"""


def _unlink_unshared_legacy_file(conn, bundle_id, artifact, now):
    if artifact.get("area") != "bundles" or not artifact.get("hash"):
        return
    shared = conn.execute("""
        SELECT id FROM material_export_bundles
        WHERE id <> ? AND expires_at >= ? AND artifact_json LIKE ? AND artifact_json NOT LIKE '%"bundle_id"%'
        LIMIT 1
    """, (bundle_id, now, '%' + artifact["hash"] + '%')).fetchone()
    if not shared:
        try:
            artifact_path(artifact).unlink(missing_ok=True)
        except SignatureServiceError:
            pass  # Already absent; still expire the reference.


def _remove_expired_v2_files(conn, bundle_id):
    target = bundle_artifact_target(bundle_id)
    job = conn.execute("""
        SELECT id, attempt_count FROM ai_jobs
        WHERE task_type = 'material_export_bundle' AND dedupe_key = ?
    """, (f"material-export-bundle:{bundle_id}",)).fetchone()
    if job and int(job["attempt_count"]) > 0:
        # The expiry transaction established that no durable attempt can claim
        # this result. The nonblocking OS lock also covers a canceled process
        # that still owns its file. Lock contention rolls back this cleanup.
        with bundle_staging_lock(bundle_id) as directory:
            clear_bundle_staging(directory, bundle_id, int(job["id"]), int(job["attempt_count"]))
            target.unlink(missing_ok=True)
    else:
        target.unlink(missing_ok=True)
