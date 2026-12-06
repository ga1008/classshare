"""Independent teacher-facing attendance columns, scoped to the offering's semester."""
from collections import Counter, defaultdict

from fastapi import HTTPException

from .attendance_comparison_local import CANCELLED, DAY, schedule_viewed_history, uncertainty
from . import attendance_dashboard_service as dashboard
from . import attendance_leave_service as leaves
from . import login_attendance_calendar_service as calendar
from . import login_attendance_service as local


def _lesson(lesson, now, closed):
    starts = ends = None
    try:
        window = local.rules.resolve_session_window(lesson)
        starts, ends = window["starts_at_ms"], window["ends_at_ms"]
        future = starts > now
    except (TypeError, ValueError):
        future = lesson["session_date"] > local.rules.display_time(now)[:10]
    cancelled = lesson["schedule_status"] in CANCELLED
    return {"session_id": lesson["id"], "title": local.session_display_title(lesson),
            "order_index": lesson["order_index"], "starts_at_ms": starts, "ends_at_ms": ends,
            "date": lesson["session_date"], "section_text": lesson["academic_section_text"],
            "slot_revision": calendar._slot_revision(lesson), "round_id": None,
            "is_future": future, "cancelled": cancelled, "can_edit": not (closed or cancelled or future)}


def _different(left, right):
    # The school has one combined category for late arrivals and early departures.
    if left in {"LATE", "EARLY"} and right == "LATE_OR_EARLY":
        return False
    return left != right


def online_status(row):
    status = local.rules.SCHOOL_STATUS.get(row["source_status"], "PENDING")
    if status == "ABSENT" and (row["school_stopped"] is False or (
            not row["stop_time"] and row["school_stopped"] is not True)):
        return "PENDING"
    return status


def comparison(conn, offering_id, user, *, session_id=None, student_id=None):
    offering = local.require_teacher(conn, offering_id, user)
    semester, lessons = calendar.semester_sessions(conn, offering, session_id)
    if session_id is None:
        lessons = sorted((lesson for lesson in lessons if lesson["schedule_status"] not in CANCELLED),
                         key=lambda lesson: (lesson["order_index"] or 0, lesson["session_date"], lesson["id"]))
    policy = local.load_policy(conn, offering_id)
    now = local.now_ms()
    slots = {lesson["id"]: _lesson(lesson, now, policy.get("closed_at_ms")) for lesson in lessons}
    people = calendar._current_roster(conn, offering_id)
    cells = defaultdict(dict)
    awaiting_recalculation = set()
    selected = session_id is not None or student_id is not None
    if lessons:
        dates = [lesson["session_date"] for lesson in lessons]
        dates = (min(dates), max(dates))
        rounds = conn.execute("""SELECT r.id,r.session_id FROM login_attendance_rounds r
            JOIN class_offering_sessions s ON r.session_id=s.id AND r.class_offering_id=s.class_offering_id
            WHERE r.class_offering_id=? AND r.is_current=1 AND r.state<>'void'
            AND s.session_date BETWEEN ? AND ?""" + (" AND s.id=?" if session_id else ""),
            (offering_id, *dates, *((session_id,) if session_id else ())))
        for record in rounds:
            if record["session_id"] in slots:
                slots[record["session_id"]]["round_id"] = record["id"]
        rows = dashboard._local_rows(conn, offering_id, student_id, session_id, dates, evidence=selected)
        for row in rows:
            record = dict(row)
            sid, person_id = record["session_id"], record["student_id"]
            if sid not in slots:
                continue
            people.setdefault(person_id, {k: record[k] for k in ("student_id", "name", "student_number", "class_name")})
            status = local.record_status(record)
            if not record["expected"] and status == "PENDING":
                status = "EXEMPT"
            cell_data = cells[sid, person_id]
            stale = record.get("stale_automatic")
            if not stale:
                cell_data["local_status"] = status
            elif slots[sid]["starts_at_ms"] is not None and not slots[sid]["is_future"]:
                cell_data.update(local_status="PENDING", uncertainty="schedule_changed", uncertainty_label="调课后待重新统计")
                awaiting_recalculation.add(sid)
            if selected:
                cell_data.update(revision=record["revision"], round_id=record["round_id"], manual=bool(record["manual_confirmed"]))
                if not stale:
                    category, category_label = uncertainty(record)
                    cell_data.update(uncertainty=category, uncertainty_label=category_label)
        for row in dashboard._smart_rows(conn, offering_id, offering["teacher_id"], student_id, session_id, dates, comparison=True):
            sid, person_id = row["session_id"], row["student_id"]
            if sid not in slots:
                continue
            people.setdefault(person_id, {"student_id": person_id, "name": row["name"],
                              "student_number": row["student_number"], "class_name": ""})
            cell = cells[sid, person_id]
            status = online_status(row)
            cell.update(online_status="PENDING" if "online_status" in cell else status, online_at=row["synced_at"])
        planned = leaves.planned_for_lessons(conn, offering, lessons, [student_id] if student_id else people)
        for identity, leave in planned.items():
            if identity[1] in people:
                cell = cells[identity]
                if cell.get("uncertainty") == "schedule_changed":
                    cell.update(local_status=leave["leave_type"], uncertainty=None, uncertainty_label=None)
                else:
                    cell.setdefault("local_status", leave["leave_type"])

    if student_id is not None and student_id not in people:
        raise HTTPException(404, "该学生不在本学期课程名单或签到记录中。")
    old_cutoff = local.rules.display_time(now - 190 * DAY)[:10]
    unrecorded = [sid for sid, slot in slots.items() if slot["date"] < old_cutoff and not slot["round_id"]]
    if unrecorded and not policy.get("closed_at_ms"):
        schedule_viewed_history(conn, offering_id, unrecorded, user)

    def cell(sid, person_id):
        data = cells.get((sid, person_id), {})
        left, right = data.get("local_status"), data.get("online_status")
        editable = slots[sid]["can_edit"] and (not slots[sid]["round_id"] or bool(data.get("revision")))
        return {**slots[sid], **people[person_id], "local_editable": editable, "revision": 0, "uncertainty": None, **data,
                "local_status": left, "online_status": right, "different": _different(left, right)}

    course = conn.execute("SELECT name FROM courses WHERE id=?", (offering["course_id"],)).fetchone()
    result = {"offering": {"id": offering_id, "course_name": course["name"] if course else "",
                           "semester": semester["name"]}, "policy": policy}
    if student_id is not None:
        return {**result, "student": people[student_id], "rows": [cell(sid, student_id) for sid in slots]}
    ordered = sorted(people.values(), key=lambda p: (p.get("class_name") or "", p["student_number"] or "", p["student_id"]))
    if session_id is not None:
        return {**result, "session": slots[session_id], "can_edit": slots[session_id]["can_edit"], "can_restore": slots[session_id]["can_edit"], "rows": [cell(session_id, p["student_id"]) for p in ordered]}

    summaries = {p["student_id"]: {"local": Counter(), "online": Counter(), "differences": 0} for p in ordered}
    for (_, person_id), data in cells.items():
        summary = summaries[person_id]
        left, right = data.get("local_status"), data.get("online_status")
        if left:
            summary["local"][left] += 1
        if right:
            summary["online"][right] += 1
        summary["differences"] += int(_different(left, right))
    today = local.rules.display_time(now)[:10]
    pending_local = any(slot["can_edit"] and (not slot["round_id"] or slot["date"] == today or sid in awaiting_recalculation)
                        for sid, slot in slots.items())
    return {**result, "session_count": len(slots), "pending_local": pending_local,
            "students": [{**p, **summaries[p["student_id"]]} for p in ordered]}
