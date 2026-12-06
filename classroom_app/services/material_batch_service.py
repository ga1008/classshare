"""Owned-document selection, idempotent applications and export preflight."""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta

from ..db.connection import get_configured_db_engine
from . import signature_service
from .ai_durable_job_service import create_ai_job
from .material_signature_service import DOCUMENT_POINTS, DOCUMENT_LABELS, dumps, load_material, material_reference
from .material_workflow_storage_service import ready_bundle_has_room


_BUNDLE_ADMISSION_LOCK = (0x4C534D42, 1)
_PREFLIGHT_TTL = timedelta(minutes=30)
_BUNDLE_TTL = timedelta(days=7)
_PREFLIGHT_LIMIT = (4, 128)
_SUBMITTED_BUNDLE_LIMIT = (2, 32)
_VERSION_FIELDS = ("material_revision", "content_fingerprint", "updated_at")


def references(values, maximum=200):
    if not isinstance(values, list) or not 1 <= len(values) <= maximum:
        raise signature_service.SignatureServiceError(400, f"请选择 1 至 {maximum} 份文档。")
    output, seen = [], set()
    for value in values:
        if not isinstance(value, dict):
            raise signature_service.SignatureServiceError(400, "材料选择格式无效。")
        ref = material_reference(value)
        key = (ref["material_type"], ref["material_id"])
        if key not in seen:
            output.append(ref)
            seen.add(key)
    return output


def document_properties(conn, material):
    if material["document_type"] == "assessment_plan":
        from .assessment_plan_service import get_assessment_plan, build_export_fields, _assert_export_score_balanced

        plan = get_assessment_plan(conn, material["material_id"])
        fields = build_export_fields(conn, plan)
        # Export validation is the authority for the score balance.
        try:
            _assert_export_score_balanced(plan)
            balanced = True
        except (ValueError, TypeError):
            balanced = False
        complete = balanced and bool(fields.get("examiner_personal_signature_count") and fields.get("reviewer_personal_signature_count"))
    else:
        from .academic_final_material_service import academic_exam_analysis_is_complete, hydrate_academic_final_material_signature_paths

        payload = hydrate_academic_final_material_signature_paths(conn, material["payload"], record=material["row"], include_images=False)
        fields = payload.get("fields") or {}
        complete = bool(fields.get("teacher_personal_signature_ids")) if material["document_type"] == "academic_grade_register" else academic_exam_analysis_is_complete(fields, payload.get("structured") or {})
    return {"material_type": material["material_type"], "material_id": material["material_id"],
        "document_type": material["document_type"], "title": material["title"], "complete": complete,
        "material_revision": material["material_revision"], "content_fingerprint": material["content_fingerprint"],
        "updated_at": str(material["row"].get("updated_at") or ""), "can_edit": material["can_edit"],
        "properties": {"文档类型": DOCUMENT_LABELS[material["document_type"]], "课程": str(fields.get("course_name") or ""),
            "班级": str(fields.get("class_name") or ""), "学期": str(fields.get("semester") or fields.get("academic_year") or "")}}


def selection_context(conn, user, values):
    documents, owns_all = [], True
    for ref in references(values):
        material = load_material(conn, user, ref, write=False)
        documents.append(document_properties(conn, material))
        owns_all = owns_all and material["owner_id"] == material["actor"]["id"]
    common = {key: (documents[0]["properties"][key] if all(doc["properties"][key] == documents[0]["properties"][key] for doc in documents) else "多种")
              for key in documents[0]["properties"]}
    same_type = len({item["document_type"] for item in documents}) == 1
    can_apply = same_type and len(documents) <= 50 and owns_all
    return {"documents": documents, "common_properties": common, "can_apply": can_apply,
        "points": [{"key": point[0], "label": point[1], "opinion_key": point[3]} for point in DOCUMENT_POINTS[documents[0]["document_type"]]] if can_apply else [],
        "apply_reason": "" if can_apply else "请选择不超过50份本人同类型文档。"}


def create_application(conn, user, payload):
    refs = references(payload.get("documents"), 50)
    context = selection_context(conn, user, refs)
    if not context["can_apply"]:
        raise signature_service.SignatureServiceError(400, context["apply_reason"])
    allowed = {point["key"] for point in context["points"]}
    config = payload.get("points")
    if not isinstance(config, list) or not config or len(config) > len(allowed):
        raise signature_service.SignatureServiceError(400, "请选择需要配置的签名位置。")
    seen = set()
    for point in config:
        if not isinstance(point, dict) or point.get("key") not in allowed or point["key"] in seen:
            raise signature_service.SignatureServiceError(400, "签名位置无效或重复。")
        seen.add(point["key"])
        ids = point.get("signature_ids")
        if not isinstance(ids, list) or not 1 <= len(ids) <= 12 or any(type(value) is not int or value <= 0 for value in ids):
            raise signature_service.SignatureServiceError(400, "每个位置请选择1至12个有效签名。")
        if point.get("mode", "append") not in {"append", "replace"} or point.get("opinion_mode", "keep") not in {"keep", "stamp", "clear"}:
            raise signature_service.SignatureServiceError(400, "签名应用方式无效。")
    key = str(payload.get("idempotency_key") or "")[:120]
    if not key:
        raise signature_service.SignatureServiceError(400, "请刷新申请窗口后重新提交。")
    plan = {"documents": context["documents"], "points": config, "auto_apply": payload.get("auto_apply") is True, "note": str(payload.get("note") or "")[:300]}
    # The identity hash excludes mutable server-computed preflight metadata.
    digest = hashlib.sha256(dumps({"documents": refs, "points": config, "auto_apply": plan["auto_apply"], "note": plan["note"]}).encode()).hexdigest()
    batch_id = uuid.uuid4().hex
    conn.execute("""INSERT INTO signature_application_batches (id, requester_role, requester_id, idempotency_key, request_hash, document_type, request_json)
        VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (requester_role, requester_id, idempotency_key) DO NOTHING""",
        (batch_id, user["role"], user["id"], key, digest, context["documents"][0]["document_type"], dumps(plan)))
    row = conn.execute("SELECT * FROM signature_application_batches WHERE requester_role = ? AND requester_id = ? AND idempotency_key = ?", (user["role"], user["id"], key)).fetchone()
    if row["request_hash"] != digest:
        raise signature_service.SignatureServiceError(409, "此提交编号已用于另一份配置，请重新打开申请窗口。")
    create_ai_job(conn, task_type="material_signature_batch", dedupe_key=f"material-signature-batch:{row['id']}", payload={"batch_id": row["id"]},
                  owner_role=user["role"], owner_user_pk=user["id"], priority=35)
    return job_status(conn, user, row["id"], "application")


def job_status(conn, user, job_id, kind):
    table, prefix = ("signature_application_batches", "requester") if kind == "application" else ("material_export_bundles", "owner")
    row = conn.execute(f"SELECT * FROM {table} WHERE id = ? AND {prefix}_role = ? AND {prefix}_id = ?", (job_id, user["role"], user["id"])).fetchone()
    if not row:
        raise signature_service.SignatureServiceError(404, "任务不存在或无权查看。")
    row = dict(row)
    result = {"id": row["id"], "status": row["status"], "results": json.loads(row["results_json"] or "[]"), "error_message": row["error_message"] or ""}
    if kind == "application":
        flows = conn.execute("SELECT id, material_id, function_point_key, status, apply_status, apply_error FROM signature_point_flows WHERE application_batch_id = ? ORDER BY id", (job_id,)).fetchall()
        result["flows"] = [dict(flow) for flow in flows]
    else:
        expiry = datetime.fromisoformat(str(row["expires_at"]))
        result["expires_at"] = expiry.isoformat()
        if expiry <= datetime.now():
            result["status"] = "expired"
        result["download_url"] = f"/api/signatures/materials/bundles/{job_id}/download" if result["status"] == "ready" else ""
    return result


def _lock_bundle_admission(conn):
    if get_configured_db_engine() == "postgres":
        row = conn.execute("SELECT pg_try_advisory_xact_lock(?, ?) AS acquired", _BUNDLE_ADMISSION_LOCK).fetchone()
        if not row["acquired"]:
            raise signature_service.SignatureServiceError(503, "打包提交暂时繁忙，请稍后重试。")
    elif not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")


def _check_bundle_capacity(conn, user, statuses, limits, now, *, exclude_id=None):
    placeholders = ",".join("?" for _ in statuses)
    exclude = " AND id <> ?" if exclude_id else ""
    params = (user["role"], user["id"], *statuses, now.isoformat())
    if exclude_id:
        params += (exclude_id,)
    row = conn.execute(f"""
        SELECT COUNT(*) AS total,
               COUNT(CASE WHEN owner_role = ? AND owner_id = ? THEN 1 END) AS owned
        FROM material_export_bundles
        WHERE status IN ({placeholders}) AND expires_at > ?{exclude}
    """, params).fetchone()
    if row["owned"] >= limits[0]:
        raise signature_service.SignatureServiceError(429, "已有多个材料打包请求，请等前面的请求完成后重试。")
    if row["total"] >= limits[1]:
        raise signature_service.SignatureServiceError(503, "材料打包队列已满，请稍后重试。")


def _bundle_preflight_response(bundle_id, documents):
    return {"id": bundle_id, "count": len(documents), "incomplete": [doc["title"] for doc in documents if not doc["complete"]]}


def _bundle_preflight_replay(conn, user, key, digest, *, authorize=True):
    row = conn.execute("""
        SELECT id, request_hash, plan_json, expires_at
        FROM material_export_bundles
        WHERE owner_role = ? AND owner_id = ? AND idempotency_key = ?
    """, (user["role"], user["id"], key)).fetchone()
    if not row:
        return None
    if row["request_hash"] != digest:
        raise signature_service.SignatureServiceError(409, "此提交编号已用于另一组材料或版本，请重新选择。")
    if datetime.fromisoformat(str(row["expires_at"])) <= datetime.now():
        raise signature_service.SignatureServiceError(410, "打包确认已过期，请重新选择。")
    documents = json.loads(row["plan_json"])["documents"]
    if authorize:
        for doc in documents:
            load_material(conn, user, doc, write=False)
    return _bundle_preflight_response(row["id"], documents)


def bundle_preflight(conn, user, payload):
    values = payload.get("documents")
    refs = references(values)
    versions = {}
    for value in values:
        ref = material_reference(value)
        hinted = {key: str(value[key]) for key in _VERSION_FIELDS if value.get(key) not in (None, "")}
        slot = (ref["material_type"], ref["material_id"])
        if any(len(hint) > 160 for hint in hinted.values()) or (slot in versions and versions[slot] != hinted):
            raise signature_service.SignatureServiceError(400, "所选材料版本无效，请重新选择。")
        versions[slot] = hinted

    raw_key = payload.get("idempotency_key")
    if raw_key is not None and (not isinstance(raw_key, str) or not 1 <= len(raw_key.strip()) <= 120):
        raise signature_service.SignatureServiceError(400, "打包提交编号无效，请重新选择。")
    bundle_id = uuid.uuid4().hex
    key = raw_key.strip() if raw_key is not None else bundle_id
    selected = [{**ref, **versions[(ref["material_type"], ref["material_id"])]} for ref in refs]
    digest = hashlib.sha256(dumps(selected).encode()).hexdigest()
    if raw_key is not None:
        replay = _bundle_preflight_replay(conn, user, key, digest)
        if replay is not None:
            return replay
    _check_bundle_capacity(conn, user, ("preflight",), _PREFLIGHT_LIMIT, datetime.now())

    documents = selection_context(conn, user, refs)["documents"]
    for doc in documents:
        expected = versions[(doc["material_type"], doc["material_id"])]
        if any(doc[field] != value for field, value in expected.items()):
            raise signature_service.SignatureServiceError(409, "所选材料内容已变更，请刷新后重新选择。")

    # No expensive document rendering while holding the cross-worker admission lock.
    _lock_bundle_admission(conn)
    if raw_key is not None:
        replay = _bundle_preflight_replay(conn, user, key, digest, authorize=False)
        if replay is not None:
            return replay
    now = datetime.now()
    _check_bundle_capacity(conn, user, ("preflight",), _PREFLIGHT_LIMIT, now)
    plan = {"documents": documents, "allow_incomplete": False}
    conn.execute("""INSERT INTO material_export_bundles (id, owner_role, owner_id, idempotency_key, request_hash, status, plan_json, expires_at)
        VALUES (?, ?, ?, ?, ?, 'preflight', ?, ?)""", (bundle_id, user["role"], user["id"], key, digest, dumps(plan), (now + _PREFLIGHT_TTL).isoformat()))
    return _bundle_preflight_response(bundle_id, documents)


def discard_bundle_preflight(conn, user, bundle_id):
    # Once accepted, a worker or a concurrent submit owns the lifecycle.
    _lock_bundle_admission(conn)
    now = datetime.now().isoformat()
    result = conn.execute("""
        UPDATE material_export_bundles SET expires_at = ?, updated_at = CURRENT_TIMESTAMP
        WHERE id = ? AND owner_role = ? AND owner_id = ? AND status = 'preflight' AND expires_at > ?
    """, (now, bundle_id, user["role"], user["id"], now))
    return {"discarded": result.rowcount == 1}


def submit_bundle(conn, user, bundle_id, allow_incomplete):
    def load_owned():
        row = conn.execute("SELECT * FROM material_export_bundles WHERE id = ? AND owner_role = ? AND owner_id = ?",
                           (bundle_id, user["role"], user["id"])).fetchone()
        if not row:
            raise signature_service.SignatureServiceError(404, "任务不存在或无权查看。")
        return row

    row = load_owned()
    if datetime.fromisoformat(str(row["expires_at"])) <= datetime.now():
        raise signature_service.SignatureServiceError(410, "打包确认已过期，请重新选择。")
    if row["status"] != "preflight":
        return job_status(conn, user, bundle_id, "bundle")
    _lock_bundle_admission(conn)
    row = load_owned()
    now = datetime.now()
    if datetime.fromisoformat(str(row["expires_at"])) <= now:
        raise signature_service.SignatureServiceError(410, "打包确认已过期，请重新选择。")
    if row["status"] != "preflight":
        return job_status(conn, user, bundle_id, "bundle")
    plan = json.loads(row["plan_json"])
    if any(not doc["complete"] for doc in plan["documents"]) and allow_incomplete is not True:
        raise signature_service.SignatureServiceError(409, "包含待补充文档，请确认后继续打包。")
    _check_bundle_capacity(conn, user, ("queued", "running"), _SUBMITTED_BUNDLE_LIMIT, now)
    if not ready_bundle_has_room(conn, 1):
        raise signature_service.SignatureServiceError(503, "材料打包成品存储已满，请稍后重试。")
    plan["allow_incomplete"] = allow_incomplete is True
    conn.execute("UPDATE material_export_bundles SET status = 'queued', plan_json = ?, expires_at = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                 (dumps(plan), (now + _BUNDLE_TTL).isoformat(), bundle_id))
    create_ai_job(conn, task_type="material_export_bundle", dedupe_key=f"material-export-bundle:{bundle_id}", payload={"bundle_id": bundle_id},
                  owner_role=user["role"], owner_user_pk=user["id"], priority=60, max_attempts=3)
    return job_status(conn, user, bundle_id, "bundle")


def _bundle_job_identity(job):
    payload = json.loads(job["payload_json"])
    bundle_id = payload.get("bundle_id") if isinstance(payload, dict) else None
    if not bundle_id or job["dedupe_key"] != f"material-export-bundle:{bundle_id}":
        raise signature_service.SignatureServiceError(409, "打包任务的材料引用无效。")
    return bundle_id, job["owner_role"], job["owner_user_pk"]


def apply_material_export_cancellation(conn, job):
    identity = _bundle_job_identity(job)
    now = datetime.now().isoformat()
    conn.execute("""
        UPDATE material_export_bundles
        SET status = 'cancelled', error_message = '打包已由管理员取消。', updated_at = CURRENT_TIMESTAMP
        WHERE id = ? AND owner_role = ? AND owner_id = ?
          AND status IN ('queued','running') AND expires_at > ?
    """, (*identity, now))


def apply_material_export_requeue(conn, job):
    identity = _bundle_job_identity(job)
    _lock_bundle_admission(conn)
    now = datetime.now()
    row = conn.execute("""
        SELECT status, expires_at FROM material_export_bundles
        WHERE id = ? AND owner_role = ? AND owner_id = ?
    """, identity).fetchone()
    if not row or datetime.fromisoformat(str(row["expires_at"])) <= now or row["status"] == "expired":
        raise signature_service.SignatureServiceError(410, "打包确认已过期，请重新选择。")
    if row["status"] not in {"queued", "running", "failed", "cancelled"}:
        raise signature_service.SignatureServiceError(409, "当前打包状态无法重新排队。")
    user = {"role": identity[1], "id": identity[2]}
    _check_bundle_capacity(conn, user, ("queued", "running"), _SUBMITTED_BUNDLE_LIMIT, now, exclude_id=identity[0])
    if not ready_bundle_has_room(conn, 1):
        raise signature_service.SignatureServiceError(503, "材料打包成品存储已满，请稍后重试。")
    conn.execute("""
        UPDATE material_export_bundles
        SET status = 'queued', error_message = '', results_json = '[]', updated_at = CURRENT_TIMESTAMP
        WHERE id = ? AND owner_role = ? AND owner_id = ?
    """, identity)
