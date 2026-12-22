"""Apply one exact school observation to the explicitly selected side of the register."""
from collections import Counter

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


def creation_time_problem(lesson):
    try:
        start = local.rules.resolve_session_window(lesson)["starts_at_ms"]
    except (TypeError, ValueError):
        return "请先对齐课次的起止时间。"
    return "本课尚未到上课时间，暂不能新建智慧课堂点名。" if local.now_ms() < start else ""


def push_register_windows(conn, offering_id, session_id):
    query = """SELECT id,session_id,starts_at_ms,ends_at_ms,policy_json FROM login_attendance_rounds
        WHERE class_offering_id=? AND is_current=1 AND state='published'"""
    scoped = session_id is not None
    rows = conn.execute(query + (" AND session_id=?" if scoped else ""),
                        (offering_id,session_id) if scoped else (offering_id,))
    return {str(row["session_id"]):[row["id"],row["starts_at_ms"],row["ends_at_ms"]] for row in rows
            if local._load(row["policy_json"]).get("time_source") == "comparison_register"}


def refresh_moved_register(conn, user, offering_id, session_id, student_id, *, student_ids=None, reviewed=None, lesson=None):
    """A push cannot use a register calculated for a previous timetable window."""
    row = conn.execute("""SELECT id,policy_json,context_json,starts_at_ms,ends_at_ms FROM login_attendance_rounds
        WHERE class_offering_id=? AND session_id=? AND is_current=1 AND state='published'""",
        (offering_id, session_id)).fetchone()
    current = [row["id"], row["starts_at_ms"], row["ends_at_ms"]] if row else None
    refreshed_after_click = reviewed is not None and reviewed != current
    if not refreshed_after_click and (not row or local._load(row["policy_json"]).get("time_source") != "comparison_register"):
        return None
    lesson = lesson or calendar._session(conn, user, offering_id, session_id, lock=True)
    changed, window = local.comparison_window_change(row, lesson) if row else (False, None)
    if not changed and not refreshed_after_click:
        return None
    if not changed:
        message = "课次时段或点名轮次已在提交后更新，请核对最新本地结果后再使用本地。"
    elif not window:
        message = "课次时段已调整，请先核对新的上课时间。"
    elif local.now_ms() < window["starts_at_ms"]:
        message = "课次已调至新的时段，尚未开始；上课后会按新时段统计。"
    elif lesson["schedule_status"] in {"canceled","cancelled","suspended"} or local.load_policy(conn, offering_id).get("closed_at_ms"):
        message = "课次已停课或结课，无法重新统计。"
    else:
        from .attendance_comparison_local import refresh_local
        refresh_local(conn, offering_id, session_id, user)
        message = "课次时段已调整，已按新时段重新统计。请核对本地结果后再使用本地。"
    count = 1 if student_id is not None else len(student_ids) if student_ids else conn.execute(
        "SELECT COUNT(*) FROM login_attendance_records WHERE round_id=? AND expected=1", ((current or reviewed)[0],)).fetchone()[0]
    return {"state":"conflict", "message":message,"counts":{"conflict":count}}


def consume(conn, user, offering_id, session_id, student_id, action, key, location, before,
            revision, source, slot, access, snapshot, *, student_ids=None, allow_create=False, reviewed=None,
            replacement=None):
    lesson = calendar._session(conn, user, offering_id, session_id, lock=True)
    if lesson["schedule_status"] in {"cancelled", "canceled", "suspended"}:
        raise HTTPException(409, "课次已停课。")
    if action == "push":
        moved = refresh_moved_register(conn, user, offering_id, session_id, student_id,
                                       student_ids=student_ids, reviewed=reviewed, lesson=lesson)
        if moved:
            return moved
    flow.assert_current_alignment(conn, user, offering_id, session_id, source, slot, revision)
    ledger._account_access(conn, user["id"], source["external_account_key"], access["credential_generation"])
    roster = local._roster(conn, offering_id)
    numbers = [p["student_id_number"] for p in roster if not p.get("confirmed_retake")]
    remote = snapshot["students"]
    expected = {p["id"] for p in roster if not p.get("confirmed_retake")}
    selected_ids = [student_id] if student_id is not None else (list(student_ids) if student_ids else None)
    selected_set = set(selected_ids) if selected_ids is not None else None
    selected_count = len(selected_set) if selected_set is not None else len(expected)
    if not alignment.roster_authorized(alignment.roster_evidence(numbers, remote), source, ledger._hash(sorted(remote))):
        return {"state": "alignment_required", "message": "学校名单已变化，请核对本课所属教学班。", "counts": {"blocked": selected_count}}
    current = calendar._round(conn, offering_id, session_id)
    if replacement:
        from .smart_classroom_alignment_service import replace_retired_slot
        if version(conn, offering_id, session_id) != before:
            return {"state": "conflict", "message": "核对排课期间本地记录已变化，请刷新重试。", "counts": {"conflict": selected_count}}
        previous = slot
        slot, revision = replace_retired_slot(conn, user, offering_id, session_id, slot, replacement)
        if current:
            pin = slot.get('remote_checkin_id')
            local._audit(conn, current["id"], "school_target_reconciled", user,
                         before={"schedule_id": previous["schedule_id"], "remote_checkin_id": pin},
                         after={"schedule_id": slot["schedule_id"], "remote_checkin_id": pin},
                         reason=("原排课已撤下，学校历史、原点名轮次和名单一致，仅更新排课编号。" if pin else
                                 "原排课已撤下，按最新课表和全班名单核实本课尚未点名。"))
    record = snapshot.get("record")
    ctx = {"class_offering_id": offering_id, "session_id": session_id,
           "students": [{"student_number": p["student_id_number"], "name": p["name"]} for p in roster]}
    if record:
        observed_id = str(record['id'])
        current_slot = {**slot, 'remote_checkin_id': observed_id}
        flow.reconcile_plan_target(conn, user, offering_id, session_id, source, current_slot, snapshot)
        if slot.get('remote_checkin_id') not in (None, observed_id):
            if not flow._proves_lesson(conn, offering_id, session_id, source, current_slot, record):
                raise flow._ownership_error('智慧课堂当前轮次已变化，请核对该课次。')
            from .smart_classroom_alignment_service import _busy
            _busy(conn, offering_id, session_id)
            conn.execute("""UPDATE smart_attendance_session_links SET slot_json=?,revision=revision+1,updated_at=?
                WHERE session_id=? AND owner_teacher_id=? AND revision=?""",
                (ledger._json(current_slot), ledger._now(), session_id, user['id'], revision))
            revision += 1
        flow.persist_remote_snapshot(conn, user, ctx, source, snapshot)
    # The comparison tracks this exact slot independently of historical school
    # rounds, including those supporting an existing student's appeal.
    observed_at = ledger._now()
    conn.execute("""INSERT INTO attendance_comparison_schedule(session_id,next_check_ms,observed_teacher_id,
        observed_checkin_id,observed_at) VALUES(?,0,?,?,?) ON CONFLICT(session_id) DO UPDATE SET
        observed_teacher_id=excluded.observed_teacher_id,observed_checkin_id=excluded.observed_checkin_id,
        observed_at=excluded.observed_at""", (session_id, user["id"], str(record["id"]) if record else None, observed_at))
    if action == "refresh":
        if current and current["state"] == "published":
            # A school read can supply the missing independent observation even
            # when its roll ID did not change. The worker rechecks eligibility
            # under the round lock, outside the authenticated school request.
            conn.execute("""UPDATE attendance_comparison_schedule SET next_check_ms=0
                WHERE session_id=? AND next_check_ms<>0 AND EXISTS (
                    SELECT 1 FROM login_attendance_records a WHERE a.round_id=? AND a.expected=1
                    AND a.manual_confirmed=0 AND a.school_decision_json IS NULL
                    AND (a.status='PENDING' OR a.evidence_json LIKE '%"disputed":true%'
                         OR a.evidence_json LIKE '%"disputed": true%'))""", (session_id, current["id"]))
        if not record:
            return {"state": "completed", "notice": "school_missing", "message": "该课智慧课堂尚未开启点名。",
                    "can_create": bool(snapshot.get("can_checkin")), "counts": {"school_missing": selected_count}}
        matched = register._matched(conn, user["id"], offering_id, session_id, str(record["id"]))
        candidates = selected_set if selected_set is not None else expected | set(matched)
        counts = Counter("confirmed" if sid in matched else "not_enrolled" for sid in candidates)
        return {"state": "completed", "message": "在线记录已刷新。", "counts": dict(counts)}
    if local.load_policy(conn, offering_id).get("closed_at_ms"):
        return {"state": "blocked", "message": "课程已经结课。", "counts": {"blocked": selected_count}}
    if version(conn, offering_id, session_id) != before:
        return {"state": "conflict", "message": "读取智慧课堂期间本地记录已变化，请核对后重试。", "counts": {"conflict": selected_count}}
    if current and (current["state"] != "published" or has_unpublished_settlement(conn, current["id"])):
        return {"state": "blocked", "message": "本课原有点名正在结算，完成后可同步。", "counts": {"blocked": selected_count}}
    selected = selected_ids
    if action == "pull":
        if not record:
            return {"state": "school_missing", "message": "该课智慧课堂尚未开启点名。",
                    "can_create": bool(snapshot.get("can_checkin")), "counts": {"school_missing": selected_count}}
        matched = register._matched(conn, user["id"], offering_id, session_id, str(record["id"]))
        candidates = selected_set if selected_set is not None else expected | set(matched)
        if not candidates.intersection(matched):
            return {"state": "partial", "message": "所选学生在学校名单中缺少唯一对应记录。", "counts": {"not_enrolled": len(candidates)}}
        saved = register.reconcile_snapshot(conn, user, offering_id, session_id, snapshot, selected, use_online=True)
        rows = {r["student_id"]: r for r in local._records(conn, saved["round_id"])} if saved["round_id"] else {}
        counts = Counter()
        for sid in candidates:
            row = rows.get(sid)
            actual = remote.get(str(matched[sid]["student_id_number"]).strip()) if sid in matched else None
            if sid not in matched:
                counts["not_enrolled"] += 1
            elif (not row or actual not in local.rules.SCHOOL_STATUS or
                    actual == "UNCHECKED" and record.get("isStop") is not True or
                    local.record_status(row) != local.rules.SCHOOL_STATUS[actual]):
                counts["blocked"] += 1
            else:
                counts["confirmed"] += 1
        skipped = len(candidates) - counts["confirmed"]
        if skipped:
            return {"state": "partial", "message": f"已覆盖可核实的在线记录，另有 {skipped} 人待核对。", "counts": dict(counts)}
        return {"state": "completed", "message": "本地已按最新在线记录更新。", "counts": dict(counts)}
    if not record and (selected_set is not None or not allow_create or not snapshot.get("can_checkin")):
        return {"state": "school_missing", "message": "该课智慧课堂尚未开启点名。",
                "requires_full_roster": selected_set is not None or not allow_create,
                "can_create": bool(snapshot.get("can_checkin")), "counts": {"school_missing": selected_count}}
    if not record:
        problem = creation_time_problem(lesson)
        if problem:
            return {"state": "blocked", "message": problem, "counts": {"blocked": selected_count}}
    if not current:
        from .attendance_comparison_local import refresh_local
        refresh_local(conn, offering_id, session_id, user, student_id=student_id, student_ids=student_ids)
        current = calendar._round(conn, offering_id, session_id)
    if not current:
        return {"state": "blocked", "message": "本课尚无可推送的本地记录。", "counts": {"blocked": selected_count}}
    ctx = ledger.load_read_context(conn, user, current["id"], lock=True)
    selection = {"session_id": session_id, "offering_id": offering_id, "binding_revision": revision,
                 "remote_checkin_id": str(record["id"]) if record else None, "use_local": True, "observed_at": observed_at,
                 "round_id": current["id"], "local_fingerprint": ledger.result_fingerprint(ctx), "student_count": len(ctx["students"])}
    if not record:
        result = reconciliation._create(conn, user, ctx, selection, selected, key, location, access, snapshot)
        if result["state"] == "queued":
            result["counts"] = {"pending": len(ctx["students"])}
        return result
    if type(record.get("isStop")) is not bool:
        return {"state": "blocked", "message": "无法核实智慧课堂点名状态，请刷新后重试。", "counts": {"blocked": selected_count}}
    people = [p for p in ctx["students"] if selected_set is None or p["student_id"] in selected_set]
    if not people:
        return {"state": "partial", "message": "所选学生不在本课点名名单中。", "counts": {"no_local_record": selected_count}}
    selection.update(kind="attendance_calendar_v1",
                     baseline={str(p["student_id"]): remote.get(p["student_number"]) for p in people})
    _, _, rows = calendar.comparisons(ctx, snapshot, selection)
    counts = dict(Counter("pending" if r["state"] == "needs_teacher_action" else r["state"] for r in rows))
    if all(r["state"] == "confirmed" for r in rows):
        return {"state": "completed", "message": "所选学生的两端记录已一致。", "counts": counts}
    if not any(r["state"] == "needs_teacher_action" for r in rows):
        return {"state": "partial", "message": "所选记录缺少明确状态或对应学生，请先核对。", "counts": counts}
    selection["initial_counts"] = counts
    reconciliation._enqueue(conn, user, selection, key, None)
    return {"state": "queued", "message": "正在逐人更新智慧课堂并回读。", "counts": counts}
