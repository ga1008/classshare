"""Mirror a complete school application list into the term editor in one transaction."""
from __future__ import annotations

import json
import logging
import unicodedata

from .schedule_editor_service import draft_proof_path, list_drafts, occurrence_key, _now_iso

logger = logging.getLogger(__name__)


def _room_matches(local, remote):
    if local.get("room_id") and remote.get("room_id"):
        return local["room_id"] == remote["room_id"]
    def normalize(slot):
        return "".join(unicodedata.normalize("NFKC", str(slot.get("room") or "")).split())
    return bool(normalize(local)) and normalize(local) == normalize(remote)


def _same_move(local, request, detail):
    original, proposed = detail.get("original") or {}, detail.get("proposed") or {}
    class_id = request["teaching_class_id"]
    return (occurrence_key(class_id, original) == occurrence_key(local["teaching_class_id"], local["original"])
            and occurrence_key(class_id, proposed) == occurrence_key(local["teaching_class_id"], local["proposed"])
            and _room_matches(local["proposed"], proposed)
            and _room_matches(local["original"], original))


def replace_editor_applications(conn, teacher_id, year, term, requests, selected_ids=()):
    """Only explicitly selected upload intents survive replacement. Return proofs to unlink after commit."""
    local = list_drafts(conn, teacher_id, year, term)
    pending = [d for d in local if d["id"] in selected_ids and d["status"] != "pushed"]
    by_id = {(d["remote_ttk_id"], d["remote_detail_id"]): d for d in local if d["status"] == "pushed"}
    pending_by_origin = {}
    for draft in pending:
        pending_by_origin.setdefault(occurrence_key(draft["teaching_class_id"], draft["original"]), []).append(draft)
    retained = {d["id"] for d in pending}
    matched, cleanup = {}, []
    now = _now_iso()
    detail_count = 0
    request_order = {"draft": 0, "pending": 1, "approved": 2}
    for request in sorted(requests, key=lambda r: request_order.get(r["status"], 3)):
        school = {key: request.get(key) for key in (
            "status", "raw_status", "serial", "applied_at", "attachment_name", "makeup_attachment_name",
            "has_attachment", "has_makeup_attachment")}
        for detail in request["details"] or [{"detail_id": "", "original": {}, "proposed": {}}]:
            original, proposed = detail.get("original") or {}, detail.get("proposed") or {}
            remote_key = (request["request_id"], detail["detail_id"])
            event_key = "school-detail:" + json.dumps(remote_key, separators=(",", ":"))
            existing = by_id.get(remote_key)
            possible = pending_by_origin.get(occurrence_key(request["teaching_class_id"], original), [])
            intent = next((d for d in possible if d["id"] not in matched and _same_move(d, request, detail)), None
                          ) if request["status"] in request_order else None
            if intent:
                matched[intent["id"]] = {"ttk_id": remote_key[0], "detail_id": remote_key[1],
                                         "remote_status": request["status"], "status": "pushed",
                                         "message": "教务已有相同调整，已采用教务申请记录。", "already": True}
                if existing and existing["id"] != intent["id"]:
                    conn.execute("DELETE FROM teacher_schedule_edit_drafts WHERE id=?", (existing["id"],))
                existing = intent
            kind = request["kind"]
            if proposed and occurrence_key("", original) == occurrence_key("", proposed):
                kind = "room"
            vals = (event_key, request["teaching_class_id"], request.get("teaching_class_name", ""),
                    request.get("course_name", ""), request.get("class_label", ""), kind,
                    json.dumps(original, ensure_ascii=False), json.dumps(proposed, ensure_ascii=False),
                    request.get("reason", ""), request.get("note", ""), *remote_key, json.dumps(school, ensure_ascii=False))
            if existing:
                retained.add(existing["id"])
                keep_proofs = bool(intent)
                if not keep_proofs:
                    cleanup.append(existing)
                conn.execute("""UPDATE teacher_schedule_edit_drafts SET event_key=?, teaching_class_id=?,
                    teaching_class_name=?,course_name=?,class_label=?,change_kind=?,original_json=?,proposed_json=?,
                    reason=?,note=?,remote_ttk_id=?,remote_detail_id=?,remote_snapshot_json=?,
                    proof_json=CASE WHEN ?=1 THEN proof_json ELSE '[]' END,
                    status='pushed',availability_json='{}',room_status='unknown',remote_conflict_json='{}',
                    remote_message='',remote_label='',updated_at=? WHERE id=?""", (*vals, int(keep_proofs), now, existing["id"]))
            else:
                conn.execute("""INSERT INTO teacher_schedule_edit_drafts
                    (event_key,teaching_class_id,teaching_class_name,course_name,class_label,change_kind,original_json,
                     proposed_json,reason,note,remote_ttk_id,remote_detail_id,remote_snapshot_json,
                     teacher_id,academic_year,academic_term,status,pushed_at,created_at,updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'pushed',?,?,?)""", (*vals, teacher_id, year, term, now, now, now))
            if detail["detail_id"]:
                detail_count += 1
    for draft in local:
        if draft["id"] not in retained:
            conn.execute("DELETE FROM teacher_schedule_edit_drafts WHERE id=? AND teacher_id=?", (draft["id"], teacher_id))
            cleanup.append(draft)
    return matched, cleanup, {"application_count": len(requests), "detail_count": detail_count,
                              "discarded": sum(d["status"] != "pushed" and d["id"] not in retained for d in local)}


def remove_replaced_proofs(teacher_id, drafts):
    for draft in drafts:
        for proof in draft["proofs"]:
            try:
                path = draft_proof_path(teacher_id, draft["id"], proof["stored"])
                path.unlink(missing_ok=True)
                try:
                    path.parent.rmdir()
                except OSError:
                    pass  # Other proof files still use this directory.
            except (ValueError, OSError, KeyError):
                logger.warning("Could not remove a replaced schedule proof for draft %s", draft["id"])
