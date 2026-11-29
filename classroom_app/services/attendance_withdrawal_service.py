"""Exclude explicitly removed accounts from school roll calls, including later imports."""

from collections import Counter
import json

from ..database import get_db_connection
from ..db.connection import get_configured_db_engine


_COUNTS = {"checked": "CHECKED", "unchecked": "UNCHECKED", "sickLeave": "SICK_LEAVE",
           "personalLeave": "PERSONAL_LEAVE", "lateOrEarly": "LATE_OR_EARLY"}
_REMOVED = """SELECT w.student_number FROM student_withdrawals w WHERE NOT EXISTS (
    SELECT 1 FROM students s WHERE s.student_id_number=w.student_number
    AND COALESCE(s.enrollment_status,'active')='active')"""


def removed_student_numbers(conn):
    return {r[0] for r in conn.execute(_REMOVED).fetchall()}


def is_removed_student_number(conn, student_number):
    return bool(conn.execute(_REMOVED + " AND w.student_number=?", (student_number,)).fetchone())


def current_removed_numbers():
    with get_db_connection() as conn:
        return removed_student_numbers(conn)


def lock_school_roster(conn, *, writing_removal=False):
    """Concurrent imports share the lock. Removal fences only the short publication transaction."""
    if get_configured_db_engine() == "postgres":
        function = "pg_advisory_xact_lock" if writing_removal else "pg_advisory_xact_lock_shared"
        conn.execute(f"SELECT {function}(hashtext('lanshare:school-roster-withdrawals'))")


def school_number(row):
    return str(row.get("no") or row.get("studentNo") or row.get("studentNumber") or row.get("username") or "").strip()


def filter_detail(detail, excluded):
    rows = detail.get("stuList")
    if not excluded or not isinstance(rows, list):
        return detail
    kept = [row for row in rows if not isinstance(row, dict) or school_number(row) not in excluded]
    if len(kept) == len(rows):
        return detail
    counts = Counter(str(row.get("status") or "").upper() for row in kept if isinstance(row, dict))
    result = {**detail, "stuList": kept, "statusCounts": {key: counts[status] for key, status in _COUNTS.items()}}
    if "computedStatusCounts" in result:
        result["computedStatusCounts"] = dict(counts)
    if isinstance(result.get("checkinCourse"), dict):
        result["checkinCourse"] = {**result["checkinCourse"], "checkedRate": ""}
    return result


def filter_manifest(manifest, excluded):
    details = manifest.get("details") or []
    kept = [filter_detail(detail, excluded) for detail in details]
    if all(original is filtered for original, filtered in zip(details, kept)):
        return manifest
    return {**manifest, "details": kept, "roster_filtered": True}


def _remove_school_sessions(conn, student_id, number):
    touched = conn.execute("""SELECT DISTINCT checkin_session_id FROM smart_classroom_checkin_students
                              WHERE student_id=? OR student_number=NULLIF(?, '')""", (student_id, number)).fetchall()
    conn.execute("DELETE FROM smart_classroom_checkin_students WHERE student_id=? OR student_number=NULLIF(?, '')", (student_id, number))
    for touched_row in touched:
        session_id = touched_row[0]
        row = conn.execute("SELECT metadata_json FROM smart_classroom_checkin_sessions WHERE id=?", (session_id,)).fetchone()
        metadata = json.loads(row[0] or "{}")
        metadata["detail"] = filter_detail(metadata.get("detail") or {}, {number})
        metadata["record"] = {**(metadata.get("record") or {}), "checkedRate": ""}
        counts = {r[0]: r[1] for r in conn.execute("""SELECT status,COUNT(*) FROM smart_classroom_checkin_students
                                                       WHERE checkin_session_id=? GROUP BY status""", (session_id,)).fetchall()}
        conn.execute("""UPDATE smart_classroom_checkin_sessions SET checked_count=?,unchecked_count=?,
                     sick_leave_count=?,personal_leave_count=?,late_or_early_count=?,total_count=?,
                     checked_rate='',metadata_json=? WHERE id=?""",
                     (*(counts.get(status, 0) for status in _COUNTS.values()), sum(counts.values()),
                      json.dumps(metadata, ensure_ascii=False), session_id))


def _remove_report_rows(conn, student_id, number):
    from .attendance_report_service import validate_attendance_run

    rows = conn.execute("""SELECT id,parse_run_id FROM attendance_report_students
                           WHERE local_student_id=? OR student_number=NULLIF(?, '')""", (student_id, number)).fetchall()
    for student_row in rows:
        conn.execute("DELETE FROM attendance_report_cells WHERE student_row_id=?", (student_row["id"],))
        conn.execute("DELETE FROM attendance_report_students WHERE id=?", (student_row["id"],))
    for run_id in {row["parse_run_id"] for row in rows}:
        validation = validate_attendance_run(conn, run_id)
        conn.execute("UPDATE attendance_parse_runs SET validation_json=?,revision=revision+1 WHERE id=?",
                     (json.dumps(validation, ensure_ascii=False), run_id))


def record_removed_student(conn, student_id):
    row = conn.execute("SELECT student_id_number FROM students WHERE id=?", (student_id,)).fetchone()
    if row is None:
        return
    number = str(row["student_id_number"] or "").strip()
    if number:
        conn.execute("INSERT INTO student_withdrawals(student_number) VALUES (?) ON CONFLICT(student_number) DO NOTHING",
                     (number,))
    _remove_school_sessions(conn, student_id, number)
    _remove_report_rows(conn, student_id, number)
    conn.execute("DELETE FROM smart_attendance_sync_operations WHERE student_id=?", (student_id,))
    conn.execute("DELETE FROM smart_attendance_student_corrections WHERE student_id=?", (student_id,))
