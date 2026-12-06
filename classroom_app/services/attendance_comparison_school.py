"""Apply one exact school observation to the explicitly selected side of the register."""
from fastapi import HTTPException

from . import login_attendance_school_register_service as register
from . import login_attendance_service as local
from . import smart_classroom_alignment as alignment
from . import smart_classroom_calendar_sync_service as calendar
from . import smart_classroom_reconciliation_service as reconciliation
from . import smart_classroom_workflow_service as flow
from . import smart_classroom_write_service as ledger
from .login_attendance_settlement_service import has_unpublished_settlement


def version(conn, offering_id, session_id):
    row = conn.execute("""SELECT id,revision FROM login_attendance_rounds WHERE class_offering_id=?
        AND session_id=? AND is_current=1 AND state<>'void'""", (offering_id, session_id)).fetchone()
    return (row["id"], row["revision"]) if row else None


def consume(conn, user, offering_id, session_id, student_id, action, key, location, before,
            revision, source, slot, access, snapshot):
    lesson = calendar._session(conn, user, offering_id, session_id, lock=True)
    if lesson["schedule_status"] in {"cancelled", "canceled", "suspended"}:
        raise HTTPException(409, "课次已停课。")
    flow.assert_current_alignment(conn, user, offering_id, session_id, source, slot, revision)
    ledger._account_access(conn, user["id"], source["external_account_key"], access["credential_generation"])
    roster = local._roster(conn, offering_id)
    numbers = [p["student_id_number"] for p in roster if not p.get("confirmed_retake")]
    remote = snapshot["students"]
    if not alignment.roster_authorized(alignment.roster_evidence(numbers, remote), source, ledger._hash(sorted(remote))):
        return {"state": "alignment_required", "message": "学校名单已变化，请核对本课所属教学班。"}
    current = calendar._round(conn, offering_id, session_id)
    record = snapshot.get("record")
    ctx = {"class_offering_id": offering_id, "session_id": session_id,
           "students": [{"student_number": p["student_id_number"], "name": p["name"]} for p in roster]}
    if record:
        flow.persist_remote_snapshot(conn, user, ctx, source, snapshot)
    # The comparison tracks this exact slot independently of historical school
    # rounds, including those supporting an existing student's appeal.
    observed_at = ledger._now()
    conn.execute("""INSERT INTO attendance_comparison_schedule(session_id,next_check_ms,observed_teacher_id,
        observed_checkin_id,observed_at) VALUES(?,0,?,?,?) ON CONFLICT(session_id) DO UPDATE SET
        observed_teacher_id=excluded.observed_teacher_id,observed_checkin_id=excluded.observed_checkin_id,
        observed_at=excluded.observed_at""", (session_id, user["id"], str(record["id"]) if record else None, observed_at))
    if action == "refresh":
        return {"state": "completed", "message": "在线记录已刷新。"}
    if local.load_policy(conn, offering_id).get("closed_at_ms"):
        return {"state": "blocked", "message": "课程已经结课。"}
    if version(conn, offering_id, session_id) != before:
        return {"state": "conflict", "message": "读取智慧课堂期间本地记录已变化，请核对后重试。"}
    if current and (current["state"] != "published" or has_unpublished_settlement(conn, current["id"])):
        return {"state": "blocked", "message": "本课原有点名正在结算，完成后可同步。"}
    selected = None if student_id is None else [student_id]
    if action == "pull":
        if not record:
            return {"state": "school_missing", "message": "智慧课堂暂无本课点名。"}
        matched = register._matched(conn, user["id"], offering_id, session_id, str(record["id"]))
        candidates = ({student_id} if student_id is not None else
                      {p["id"] for p in roster if not p.get("confirmed_retake")} | set(matched))
        if not candidates.intersection(matched):
            return {"state": "partial", "message": "所选学生在学校名单中缺少唯一对应记录。"}
        saved = register.reconcile_snapshot(conn, user, offering_id, session_id, snapshot, selected, use_online=True)
        rows = {r["student_id"]: r for r in local._records(conn, saved["round_id"])} if saved["round_id"] else {}
        skipped = 0
        for sid in candidates:
            row = rows.get(sid)
            actual = remote.get(str(matched[sid]["student_id_number"]).strip()) if sid in matched else None
            if (not row or actual not in local.rules.SCHOOL_STATUS or
                    actual == "UNCHECKED" and record.get("isStop") is not True or
                    local.record_status(row) != local.rules.SCHOOL_STATUS[actual]):
                skipped += 1
        if skipped:
            return {"state": "partial", "message": f"已覆盖可核实的在线记录，另有 {skipped} 人待核对。"}
        return {"state": "completed", "message": "本地已按最新在线记录更新。"}
    if not current:
        return {"state": "blocked", "message": "本课尚无可推送的本地记录。"}
    ctx = ledger.load_read_context(conn, user, current["id"], lock=True)
    selection = {"session_id": session_id, "offering_id": offering_id, "binding_revision": revision,
                 "remote_checkin_id": str(record["id"]) if record else None, "use_local": True, "observed_at": observed_at,
                 "round_id": current["id"], "local_fingerprint": ledger.result_fingerprint(ctx)}
    if not record:
        return reconciliation._create(conn, user, ctx, selection, selected, key, location, access, snapshot)
    if record.get("isStop") is not True:
        return {"state": "blocked", "message": "学校点名仍在进行，结束后可推送本地结果。"}
    people = [p for p in ctx["students"] if student_id is None or p["student_id"] == student_id]
    if not people:
        return {"state": "partial", "message": "所选学生不在本课点名名单中。"}
    selection.update(kind="attendance_calendar_v1",
                     baseline={str(p["student_id"]): remote.get(p["student_number"]) for p in people})
    _, _, rows = calendar.comparisons(ctx, snapshot, selection)
    if all(r["state"] == "confirmed" for r in rows):
        return {"state": "completed", "message": "所选学生的两端记录已一致。"}
    if not any(r["state"] == "needs_teacher_action" for r in rows):
        return {"state": "partial", "message": "所选记录缺少明确状态或对应学生，请先核对。"}
    reconciliation._enqueue(conn, user, selection, key, None)
    return {"state": "queued", "message": "正在逐人更新智慧课堂并回读。"}
