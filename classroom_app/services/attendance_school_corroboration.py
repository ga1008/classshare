"""A school's checked status can corroborate a separate local classroom entry."""
from collections import Counter

from . import smart_classroom_checkin_sync_service as imports
from . import smart_classroom_alignment as alignment
from . import smart_classroom_miniapp_adapter as mini
from . import login_attendance_service as local
from .login_attendance_settlement_guard import _exists


def _school_round(conn, offering, lesson):
    teacher, course, sid = offering["teacher_id"], offering["id"], lesson["id"]
    head = conn.execute("""SELECT observed_teacher_id,observed_at,observed_checkin_id
        FROM attendance_comparison_schedule WHERE session_id=?""", (sid,)).fetchone()
    observed = bool(head and head["observed_at"])
    if observed and (head["observed_teacher_id"] != teacher or not head["observed_checkin_id"]):
        return None
    sql = """SELECT c.remote_checkin_id,c.id,c.metadata_json,c.remote_schedule_id,c.stop_time,c.synced_at,
        i.metadata_json AS schedule_json,i.remote_teaching_class_id,i.sections_text FROM smart_classroom_checkin_sessions c
        JOIN smart_classroom_schedule_items i ON i.id=c.schedule_item_id AND i.teacher_id=c.teacher_id
        AND i.class_offering_id=c.class_offering_id AND i.platform_code=c.platform_code
        WHERE c.teacher_id=? AND c.class_offering_id=? AND c.session_id=?
        AND c.platform_code='gxufl_smart_classroom' AND c.match_status='matched'"""
    params = (teacher, course, sid)
    if observed:
        sql += " AND c.remote_checkin_id=?"
        params += (head["observed_checkin_id"],)
    candidates = conn.execute(sql+" LIMIT 2", params).fetchall()
    if len(candidates) != 1:
        return None
    candidate = candidates[0]
    metadata = local._load(candidate["metadata_json"])
    record = {**(metadata.get("record") or {}), **((metadata.get("detail") or {}).get("checkinCourse") or {})}
    schedule = local._load(candidate["schedule_json"])
    stopped = mini.school_timestamp_ms(record.get("stopTime") or candidate["stop_time"])
    if (not record.get("id") or str(record["id"]) != candidate["remote_checkin_id"] or record.get("isStop") is False
            or (record.get("isStop") is not True and (not stopped or stopped > local.now_ms()))
            or not record.get("courseId") or str(record["courseId"]) != str(schedule.get("courseId"))
            or not record.get("claId") or str(record["claId"]) != str(candidate["remote_teaching_class_id"])
            or not record.get("year") or str(record["year"]) != str(schedule.get("year"))
            or not record.get("semester") or str(record["semester"]) != str(schedule.get("semester"))
            or not record.get("week") or not record.get("dayOfWeek") or not record.get("section")):
        return None
    sessions = imports._load_sessions_for_offering(conn, course)
    current, _ = imports._match_session(sessions, record, {})
    sections = mini.sections(lesson.get("academic_section_text"))
    if not current or current["id"] != sid or not sections or str(sections[0]) != str(record["section"]):
        return None
    if not observed:
        if (str(record.get("teacherScheduleId") or "") != candidate["remote_schedule_id"]
                or mini.sections(schedule.get("sections") or candidate["sections_text"]) != sections):
            return None
    bound, _ = imports._match_offering(schedule, imports._load_offering_candidates(conn, teacher))
    if not bound or bound.id != course:
        return None
    return candidate["id"], str(record["id"]), record, observed, candidate["synced_at"]


def _possible_writes(conn, offering, lesson, remote_id, record):
    """Exclude local starts (including unresolved starts) and persistent per-person submit intents."""
    for row in conn.execute("""SELECT remote_checkin_id,intent_json FROM smart_attendance_auto_sync
        WHERE class_offering_id=? AND session_id=?""", (offering["id"], lesson["id"])):
        intent = local._load(row["intent_json"])
        if (str(intent.get("created_id") or "") == remote_id or
                (intent.get("operation") == "start" and not row["remote_checkin_id"] and not intent.get("verified")) or
                (row["remote_checkin_id"] == remote_id and (intent.get("new_remote_round") or intent.get("calendar_create")))):
            return None
    # Read all historical ledgers for this id, including retired bindings. A
    # prior version may have written this pupil even if the current plan did not.
    bindings = conn.execute("""SELECT b.id,b.remote_snapshot_json,r.created_at_ms AS local_created_ms
        FROM smart_attendance_write_bindings b LEFT JOIN login_attendance_rounds r ON CAST(r.id AS TEXT)=b.local_round_id
        WHERE b.remote_checkin_id=?""", (remote_id,)).fetchall()
    school_created = mini.school_timestamp_ms(record.get("createTime"))
    for binding in bindings:
        origin = local._load(binding["remote_snapshot_json"]).get("local_origin")
        if origin == "created_here":
            return None
        if origin != "already_open":
            # Old bindings have no origin marker. Accept only a round whose
            # school creation predates the local authorization's day. This
            # clock comparison establishes possible authorship, never attendance.
            if (not school_created or not binding["local_created_ms"] or
                    local.rules.display_time(school_created)[:10] >= local.rules.display_time(binding["local_created_ms"])[:10]):
                return None
    if not bindings:
        return set()
    excluded = set()
    for row in conn.execute("""SELECT o.student_number FROM smart_attendance_write_bindings b
        JOIN smart_attendance_sync_runs r ON r.binding_id=b.id
        JOIN smart_attendance_sync_operations o ON o.run_id=r.id WHERE b.remote_checkin_id=?
        AND (o.state='outcome_unknown' OR (o.state='confirmed'
             AND COALESCE(o.baseline_status,'')<>o.target_status))""", (remote_id,)):
        excluded.add(row["student_number"])
    for event in conn.execute("""SELECT e.event_type,e.detail_json,sc.student_number
        FROM smart_attendance_write_bindings b JOIN smart_attendance_sync_runs r ON r.binding_id=b.id
        JOIN smart_attendance_sync_events e ON e.run_id=r.id LEFT JOIN smart_attendance_student_corrections sc ON sc.run_id=r.id
        WHERE b.remote_checkin_id=? AND e.event_type IN ('student_submit_intent','student_push_outcome_unknown')""",
        (remote_id,)):
        detail = local._load(event["detail_json"])
        if event["event_type"] == "student_push_outcome_unknown":
            excluded.add(event["student_number"])
        else:
            excluded.add(detail.get("student_id"))
    return excluded


def school_checks(conn, offering, lesson, records):
    required = ("smart_classroom_checkin_sessions", "smart_classroom_schedule_items", "smart_attendance_write_bindings",
                "smart_attendance_auto_sync", "smart_attendance_student_corrections")
    if not records or any(not _exists(conn, table) for table in required):
        return {}
    confirmed = _school_round(conn, offering, lesson)
    if not confirmed:
        return {}
    checkin_id, remote_id, record, observed, synced_at = confirmed
    excluded = _possible_writes(conn, offering, lesson, remote_id, record)
    if excluded is None:
        return {}
    rows = conn.execute("""SELECT h.id,h.student_id,h.student_number,h.status,h.local_match_status,
        s.student_id_number FROM smart_classroom_checkin_students h LEFT JOIN students s ON s.id=h.student_id
        WHERE h.checkin_session_id=? AND h.teacher_id=? AND h.class_offering_id=? AND h.session_id=?
          AND h.synced_at=?""", (checkin_id, offering["teacher_id"], offering["id"], lesson["id"], synced_at)).fetchall()
    local_numbers = [r["student_number"] for r in conn.execute(
        "SELECT student_number FROM login_attendance_records WHERE round_id=? AND expected=1", (records[0]["round_id"],))]
    remote_numbers = [r["student_number"] for r in rows]
    if not alignment.roster_evidence(local_numbers, remote_numbers)["accepted"]:
        return {}
    people = {r["student_id"]: r["student_number"] for r in records}
    counts, school_counts = Counter(local_numbers), Counter(remote_numbers)
    result = {}
    for row in rows:
        number, sid = row["student_number"], row["student_id"]
        if (row["status"] in {"CHECKED", "SICK_LEAVE", "PERSONAL_LEAVE"} and
                row["local_match_status"] == "matched" and people.get(sid) == number
                and number and number == str(row["student_id_number"] or "").strip()
                and counts[number] == school_counts[number] == 1 and number not in excluded and sid not in excluded):
            attendance = row["status"] == "CHECKED"
            status = local.rules.SCHOOL_STATUS[row["status"]]
            result[sid] = {"status": status, "source":"school_checked" if attendance else "school_leave",
                           "label":"智慧课堂出勤与本地课中登录或进入课堂相符" if attendance else "智慧课堂已登记" + local.rules.STATUS_LABELS[status],
                           "reference":f"api:{row['id']}", "school_evidence":"observed" if observed else "archive",
                           "school_synced_at":synced_at}
    return result
