"""Scoped, durable leave decisions applied under the same offering/round locks as attendance."""
from __future__ import annotations

from datetime import timedelta, datetime
import json
import sqlite3
import unicodedata

from fastapi import HTTPException

from . import login_attendance_service as local
from .academic_session_identity_service import _sections
from .attendance_leave_recognition import GUIDE, invalid
from .login_attendance_rules import SCHOOL_PERIODS, SHANGHAI, display_time, resolve_session_window, to_ms
from .offering_membership_service import student_offering_where

CANCELLED = {"cancelled", "canceled", "suspended"}


def _clean(value):
    return "".join(unicodedata.normalize("NFKC", str(value or "")).split()).casefold()


def _available(conn):
    # Some isolated, legacy attendance fixtures build just their own subsystem.
    return not isinstance(conn, sqlite3.Connection) or bool(conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='attendance_leaves'").fetchone())


def receipt(conn, user, key, fingerprint):
    row = conn.execute("""SELECT fingerprint,receipt_json FROM attendance_leaves
        WHERE actor_role=? AND actor_id=? AND request_key=?""", (user["role"], user["id"], key)).fetchone()
    if not row:
        if user["role"] == "student":
            previous = conn.execute("""SELECT receipt_json FROM attendance_leaves
                WHERE actor_role='student' AND actor_id=? AND fingerprint=? ORDER BY id LIMIT 1""",
                (user["id"], fingerprint)).fetchone()
            if previous:
                return {**json.loads(previous["receipt_json"]), "already_registered": True}
        return None
    if row["fingerprint"] != fingerprint:
        raise HTTPException(409, {"code": "leave_key_conflict", "message": "材料已更改，请作为新的提交处理。"})
    return json.loads(row["receipt_json"])


def _offerings(conn, student, user, requested):
    # Include confirmed retakes and sealed historical rosters after class transfers.
    clause = student_offering_where(offering_alias="o")
    args = [student["class_id"], student["class_id"], student["id"], student["id"]]
    sql = f"""SELECT o.id,o.teacher_id,c.name AS course_name FROM class_offerings o
        JOIN courses c ON c.id=o.course_id WHERE ({clause} OR EXISTS
        (SELECT 1 FROM classroom_retake_students t WHERE t.class_offering_id=o.id AND t.student_id=? AND t.status='confirmed')
        OR EXISTS (SELECT 1 FROM login_attendance_records s JOIN login_attendance_rounds r ON r.id=s.round_id
        WHERE s.student_id=? AND r.class_offering_id=o.id AND r.is_current=1 AND r.state<>'void'))"""
    if user["role"] == "teacher":
        sql += " AND o.teacher_id=?"
        args.append(user["id"])
        if requested:
            sql += " AND o.id=?"
            args.append(requested)
    return [dict(r) for r in conn.execute(sql + " ORDER BY o.id", tuple(args))]


def _identify(conn, user, data, requested):
    if user["role"] == "teacher" and not conn.execute(
            "SELECT 1 FROM teachers WHERE id=? AND COALESCE(is_active,1)=1", (user["id"],)).fetchone():
        raise HTTPException(403, "当前教师账号已停用，请重新登录。")
    sql = """SELECT s.id,s.name,s.student_id_number,s.class_id,c.name AS class_name FROM students s
        JOIN classes c ON c.id=s.class_id WHERE COALESCE(s.enrollment_status,'active')='active'"""
    if user["role"] == "student":
        candidates = conn.execute(sql + " AND s.id=?", (user["id"],)).fetchall()
    elif data["student_number"]:
        candidates = conn.execute(sql + " AND s.student_id_number=?", (data["student_number"],)).fetchall()
    else:
        candidates = conn.execute(sql + " AND s.name=?", (data["name"],)).fetchall()
    found = []
    for row in candidates:
        student = dict(row)
        if any(data[k] and _clean(data[k]) != _clean(student[col]) for k, col in
               (("name", "name"), ("class_name", "class_name"), ("student_number", "student_id_number"))):
            continue
        offerings = _offerings(conn, student, user, requested)
        if user["role"] == "teacher" and data["course_name"]:
            offerings = [o for o in offerings if _clean(o["course_name"]) == _clean(data["course_name"])]
        if offerings or user["role"] == "student":
            found.append((student, offerings))
    if len(found) != 1:
        hint = "识别资料与当前登录学生不一致。" + GUIDE if user["role"] == "student" else "在您的授课名单内无法唯一匹配，请核对姓名、班级、学号和课程。"
        raise invalid(hint, ["姓名", "学号", "班级"], code="leave_identity_unmatched")
    return found[0]


def _days(day):
    try:
        start = datetime.fromisoformat(str(day)[:10]).replace(tzinfo=SHANGHAI)
        return to_ms(start), to_ms(start + timedelta(days=1))
    except (ValueError, OverflowError, OSError):
        return None


def _window(lesson):
    try:
        window = resolve_session_window(lesson)
        return window["starts_at_ms"], window["ends_at_ms"]
    except (ValueError, TypeError):
        sections = _sections(lesson.get("academic_section_text"))
        if (sections and all(section in SCHOOL_PERIODS for section in sections)
                and sections == tuple(range(sections[0], sections[-1] + 1)) and _days(lesson["session_date"])):
            day = str(lesson["session_date"])[:10]
            return to_ms(f"{day}T{SCHOOL_PERIODS[sections[0]][0]}"), to_ms(f"{day}T{SCHOOL_PERIODS[sections[-1]][1]}")
        left, right = lesson.get("round_start"), lesson.get("round_end")
        if left is not None and right is not None and left < right and display_time(left)[:10] == str(lesson["session_date"])[:10]:
            return left, right
        return None


def _covers(leave, lesson):
    if lesson.get("schedule_status") in CANCELLED:
        return False
    if leave["actor_role"] == "teacher" and leave["actor_id"] != lesson["teacher_id"]:
        return False
    if leave["scope_offering_id"] and leave["scope_offering_id"] != lesson["class_offering_id"]:
        return False
    if leave["scope_session_id"] and leave["scope_session_id"] != lesson["id"]:
        return False
    left, right = leave["starts_at_ms"], leave["ends_at_ms"]
    day = lesson.get("_leave_day") or _days(lesson["session_date"])
    if not day or left >= day[1] or right <= day[0]:
        return False
    window = lesson.get("_confirmed_window") or _window(lesson)
    if window:
        return left < window[1] and right > window[0]
    if left <= day[0] and right >= day[1]:
        return True
    return None


def _lesson_rows(conn, offerings, data):
    if not offerings:
        return []
    ids = [o["id"] for o in offerings]
    sql = f"""SELECT l.id,l.class_offering_id,l.session_date,l.academic_time_text,l.academic_section_text,
        l.schedule_status,o.teacher_id,r.id AS round_id,r.starts_at_ms AS round_start,
        r.ends_at_ms AS round_end FROM class_offering_sessions l JOIN class_offerings o ON o.id=l.class_offering_id
        LEFT JOIN login_attendance_rounds r ON r.session_id=l.id AND r.class_offering_id=o.id AND r.is_current=1 AND r.state<>'void'
        WHERE l.class_offering_id IN ({','.join('?' for _ in ids)}) AND COALESCE(l.schedule_status,'') NOT IN ('cancelled','canceled','suspended')"""
    args = list(ids)
    if "start_at_ms" in data:
        sql += " AND l.session_date BETWEEN ? AND ?"
        args.extend([display_time(data["start_at_ms"])[:10], display_time(data["end_at_ms"] - 1)[:10]])
    if data["lesson_number"]:
        sql += " AND l.order_index=?"
        args.append(data["lesson_number"])
    if data["session_date"]:
        sql += " AND l.session_date=?"
        args.append(data["session_date"])
    rows = [dict(r) for r in conn.execute(sql + " ORDER BY l.class_offering_id,l.id", tuple(args))]
    if data["section_numbers"]:
        periods = set(data["section_numbers"])
        rows = [r for r in rows if periods.issubset(_sections(r["academic_section_text"]))]
    return rows


def _write_record(conn, row, record, leave, now):
    # Keep the private reason in the restricted leave ledger. Class-wide projections
    # may include a general decision label, never the student's medical explanation.
    reason = "请假材料已核验" if leave["actor_role"] == "student" else "任课教师已登记请假"
    conn.execute("""UPDATE login_attendance_records SET status=?,manual_confirmed=1,reason=?,decided_by=?,
        decided_at_ms=?,revision=revision+1,updated_at_ms=? WHERE id=?""",
        (leave["leave_type"], reason, leave["actor_id"] if leave["actor_role"] == "teacher" else None,
         now, now, record["id"]))
    local._audit(conn, row["id"], "manual_decision", {"id": leave["actor_id"]}, record_id=record["id"],
                 before={"status": local.record_status(record), "revision": record["revision"]},
                 after={"status": leave["leave_type"], "revision": record["revision"]+1, "leave_id": leave["id"],
                        "actor_role": leave["actor_role"]}, reason=reason)


def _recorded_for_lessons(conn, lessons, student_ids):
    if not lessons or not student_ids or not _available(conn):
        return {}
    lessons = [{**lesson, "_leave_day": day} for lesson in lessons
               if (day := lesson.get("_confirmed_window") or _days(lesson["session_date"]))]
    if not lessons:
        return {}
    since = min(r["_leave_day"][0] for r in lessons)
    until = max(r["_leave_day"][1] for r in lessons)
    result = {}
    for offset in range(0, len(student_ids), 500):
        group = student_ids[offset:offset+500]
        rows = conn.execute(f"""SELECT id,actor_id,actor_role,student_id,leave_type,starts_at_ms,ends_at_ms,
            scope_offering_id,scope_session_id,created_at_ms FROM attendance_leaves
            WHERE student_id IN ({','.join('?' for _ in group)}) AND ends_at_ms>? AND starts_at_ms<? ORDER BY id""",
            (*group, since, until))
        for row in rows:
            leave = dict(row)
            for lesson in lessons:
                if _covers(leave, lesson):
                    result[lesson["id"], leave["student_id"]] = leave
    return result


def planned_for_lessons(conn, offering, lessons, student_ids):
    scoped = [{**lesson, "class_offering_id": offering["id"], "teacher_id": offering["teacher_id"]} for lesson in lessons]
    return _recorded_for_lessons(conn, scoped, list(student_ids))


def planned_session_ids(conn, offering, student_id):
    if not _available(conn):
        return set()
    bounds = conn.execute("""SELECT MIN(starts_at_ms) AS first_ms,MAX(ends_at_ms) AS last_ms
        FROM attendance_leaves WHERE student_id=? AND (scope_offering_id IS NULL OR scope_offering_id=?)""",
        (student_id, offering["id"])).fetchone()
    if bounds["first_ms"] is None:
        return set()
    lessons = [dict(row) for row in conn.execute("""SELECT id,session_date,academic_section_text,academic_time_text,
        schedule_status FROM class_offering_sessions l WHERE class_offering_id=? AND session_date BETWEEN ? AND ?
        AND NOT EXISTS (SELECT 1 FROM login_attendance_rounds r WHERE r.session_id=l.id AND r.is_current=1
        AND r.state<>'void')""", (offering["id"], display_time(bounds["first_ms"])[:10],
                                  display_time(bounds["last_ms"] - 1)[:10]))]
    return {sid for sid, _student in planned_for_lessons(conn, offering, lessons, [student_id])}


def seed_round(conn, round_id, now, student_ids):
    if not _available(conn):
        return
    if not conn.execute("SELECT 1 FROM attendance_leaves LIMIT 1").fetchone():
        return
    row = local.load_round(conn, round_id)
    lesson = local._session(conn, row["class_offering_id"], row["session_id"])
    lesson.update(teacher_id=row["teacher_id"], round_start=row["starts_at_ms"], round_end=row["ends_at_ms"])
    leaves = _recorded_for_lessons(conn, [lesson], student_ids)
    if not leaves:
        return
    changed = []
    for record in local._records(conn, round_id):
        leave = leaves.get((lesson["id"], record["student_id"]))
        # A later explicit correction survives reopening the round.
        if leave and not (record["manual_confirmed"] and (record["decided_at_ms"] or 0) >= leave["created_at_ms"]):
            _write_record(conn, row, record, leave, now)
            changed.append(record["student_id"])
    if changed and row["state"] == "published" and local._load(row["context_json"]).get("time_source") != "comparison_register":
        local.schedule_published_decisions(conn, round_id, student_ids=changed)


def _registered_now(conn, student, offering_id):
    sql = f"""SELECT 1 FROM class_offerings o WHERE o.id=? AND
        ({student_offering_where(offering_alias='o')} OR EXISTS (SELECT 1 FROM classroom_retake_students t
          WHERE t.class_offering_id=o.id AND t.student_id=? AND t.status='confirmed'))"""
    return bool(conn.execute(sql, (offering_id, student["class_id"], student["class_id"], student["id"])).fetchone())


def register(conn, user, key, fingerprint, data, hashes, requested=None):
    local._begin(conn)
    previous = receipt(conn, user, key, fingerprint)
    if previous is not None:
        return previous
    student, offerings = _identify(conn, user, data, requested)
    # A concurrent opener always holds its offering lock while seeding. Lock in
    # ascending ID order, then re-read live sessions so neither operation misses the other.
    for item in offerings:
        local.require_teacher(conn, item["id"], {"role": "teacher", "id": item["teacher_id"]}, lock=True)
    if local.get_configured_db_engine() == "postgres":
        conn.execute("SELECT id FROM students WHERE id=? FOR NO KEY UPDATE", (student["id"],)).fetchone()
    student, current = _identify(conn, user, data, requested)
    if current != offerings:
        raise HTTPException(409, {"code":"leave_roster_changed","message":"课堂名单已变化，请重试。"})
    previous = receipt(conn, user, key, fingerprint)
    if previous is not None:
        return previous
    lessons = _lesson_rows(conn, offerings, data)
    scope_offering = requested if user["role"] == "teacher" else None
    scope_session = None
    if data["lesson_number"] or data["session_date"] or data["section_numbers"]:
        if len(lessons) != 1:
            raise invalid("课次未能唯一匹配，请补充课程名称、所在课堂或日期范围。", ["课次"])
        scope_session = lessons[0]["id"]
        if "start_at_ms" not in data:
            window = _window(lessons[0])
            if not window:
                raise invalid("该课次尚无明确上课时间，请在描述中补充请假起止时间。", ["开始时间", "结束时间"])
            data = {**data, "start_at_ms": window[0], "end_at_ms": window[1]}
    if data["course_name"]:
        scoped = {lesson["class_offering_id"] for lesson in lessons}
        if len(scoped) != 1:
            raise invalid("课程未能唯一匹配，请从对应课堂登记或补充具体班级、日期。", ["课程"])
        scope_offering = scoped.pop()
    if user["role"] == "student":
        # A re-photographed approval is still the same interval. Replaying it must
        # preserve any subsequent, deliberate teacher correction.
        same = conn.execute("""SELECT receipt_json FROM attendance_leaves WHERE actor_role='student' AND
            student_id=? AND starts_at_ms=? AND ends_at_ms=? AND leave_type=? ORDER BY id LIMIT 1""",
            (student["id"], data["start_at_ms"], data["end_at_ms"], data["leave_type"])).fetchone()
        if same:
            return {**json.loads(same["receipt_json"]), "already_registered": True}
    now = local.now_ms()
    leave = {"student_id": student["id"], "actor_role": user["role"], "actor_id": user["id"],
             "starts_at_ms": data["start_at_ms"], "ends_at_ms": data["end_at_ms"], "scope_offering_id": scope_offering,
             "scope_session_id": scope_session, "leave_type": data["leave_type"], "created_at_ms": now}
    result = {"ok": True, "leave_type": data["leave_type"], "start_at": display_time(leave["starts_at_ms"]),
              "end_at": display_time(leave["ends_at_ms"]), "duration_minutes": (leave["ends_at_ms"] - leave["starts_at_ms"]) // 60_000,
              "student_name": student["name"], "student_number": student["student_id_number"], "class_name": student["class_name"],
              "reason": data["reason"], "matched_sessions": 0, "scheduled_sessions": 0, "active_sessions": 0,
              "published_sessions": 0, "unresolved_sessions": 0}
    # Unique request key fences concurrent duplicate teacher requests even across different students.
    inserted = conn.execute("""INSERT INTO attendance_leaves(actor_role,actor_id,request_key,fingerprint,student_id,
        student_name,student_number,class_name,leave_type,reason,starts_at_ms,ends_at_ms,scope_offering_id,scope_session_id,
        evidence_json,created_at_ms) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(actor_role,actor_id,request_key) DO NOTHING RETURNING id""",
        (user["role"], user["id"], key, fingerprint, student["id"], student["name"], student["student_id_number"],
         student["class_name"], data["leave_type"], data["reason"], leave["starts_at_ms"], leave["ends_at_ms"],
         scope_offering, scope_session, json.dumps({"sha256": hashes}), now)).fetchone()
    if not inserted:
        return receipt(conn, user, key, fingerprint)
    leave["id"] = inserted["id"]
    enrolled = {o["id"]: _registered_now(conn, student, o["id"]) for o in offerings}
    for lesson in lessons:
        match = _covers(leave, lesson)
        if match is False:
            continue
        rid = lesson["round_id"]
        if rid:
            row = local.load_round(conn, rid, lock=True)
            record = conn.execute("SELECT * FROM login_attendance_records WHERE round_id=? AND student_id=?",
                                  (rid, student["id"])).fetchone()
            if not record:
                continue
        elif not enrolled[lesson["class_offering_id"]]:
            continue
        if match is None:
            result["unresolved_sessions"] += 1
            continue
        result["matched_sessions"] += 1
        if not rid:
            result["scheduled_sessions"] += 1
            continue
        _write_record(conn, row, dict(record), leave, now)
        conn.execute("UPDATE login_attendance_rounds SET revision=revision+1 WHERE id=?", (rid,))
        local._cancel_appeals(conn, rid, {student["id"]}, user, "请假材料已登记，本次考勤已更新。")
        if row["state"] == "published":
            local.schedule_published_decisions(conn, rid, student_ids=[student["id"]])
            result["published_sessions"] += 1
        else:
            result["active_sessions" if row["state"] != "scheduled" else "scheduled_sessions"] += 1
    if user["role"] == "teacher" and not result["matched_sessions"]:
        raise invalid("没有匹配到该学生在您课堂的有效课次，请核对课次及起止时间。", ["课次"])
    conn.execute("UPDATE attendance_leaves SET receipt_json=? WHERE id=?", (local._json(result), leave["id"]))
    return result
