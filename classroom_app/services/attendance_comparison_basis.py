"""Scoped, read-only evidence for one student's decision in one timetable slot."""
from fastapi import HTTPException

from . import attendance_dashboard_service as dashboard, attendance_leave_service as leaves
from . import login_attendance_calendar_service as calendar, login_attendance_service as attendance
from .attendance_comparison_local import LABELS, MODES, uncertainty
from .attendance_comparison_view import online_status


PROOFS = {"leave_student", "leave_teacher", "approved_appeal", "school_checked_with_local_entry", "school_leave"}
SOURCES = {"business_operation", "task_open", "learning_action", "submission", "classroom_response",
           "classroom_question", "help_signal", "group_discussion", "poll_ballot", "material_reading", "material_check"}


def _observations(evidence):
    raw = evidence.get("observations")
    if not isinstance(raw, dict):
        return None
    safe = {}
    for key in ("login_count", "operation_count", "matched_operation_count", "matched_login_count",
                "matched_logout_count", "class_entry_count", "first_class_entry_ms", "material_entry_count",
                "first_material_entry_ms", "measured_study_seconds",
                "logout_count", "first_login_ms", "first_operation_ms", "last_operation_ms", "last_logout_ms",
                "max_operation_gap_ms", "login_window_start_ms", "login_window_end_ms", "logout_window_start_ms",
                "logout_window_end_ms"):
        value = raw.get(key)
        if type(value) is int and value >= 0:
            safe[key] = value
    if raw.get("network_state") in ("not_required", "unknown", "matched", "unverified"):
        safe["network_state"] = raw["network_state"]
    for key in ("collection_gap", "retention_expired"):
        if type(raw.get(key)) is bool:
            safe[key] = raw[key]
    if isinstance(raw.get("operation_sources"), list):
        safe["operation_sources"] = sorted({item for item in raw["operation_sources"] if isinstance(item, str) and item in SOURCES})
    return safe or None


def _decision(record, evidence, leave):
    if not record:
        if leave:
            return "leave_teacher" if leave["actor_role"] == "teacher" else "leave_student"
        return "pending"
    if record["manual_confirmed"]:
        return "manual"
    if attendance.school_status(record):
        return "school_applied"
    proof = evidence.get("review_source")
    if isinstance(proof, str) and proof in PROOFS:
        return proof
    if not record["expected"]:
        return "exempt"
    return "automatic" if evidence.get("comparison") else "historical"


def _school_snapshot(rows, head):
    remote = rows[0] if len(rows) == 1 else None
    checked = bool(head and head["observed_at"] and head["observed_checkin_id"])
    if len(rows) > 1:
        state = "ambiguous"
    elif remote:
        state = "observed" if checked else "cached"
    else:
        state = "no_student_record" if checked else "no_verified_record"
    return {
        "state": state,
        "status": online_status(remote) if remote else None,
        "stopped": (bool(remote["stop_time"]) or remote["school_stopped"]) if remote else None,
        "at": head["observed_at"] if checked else remote["synced_at"] if remote else None,
    }


def _school_comparison(rows, evidence, mode):
    if len(rows) != 1 or online_status(rows[0]) != "PRESENT":
        return None
    if mode in MODES and mode != "normal":
        return "mode_requires_local_evidence"
    saved = evidence.get("school_unpaired")
    row = rows[0]
    if (isinstance(saved, dict) and saved.get("reference") == f"api:{row['source_id']}"
            and saved.get("synced_at") and saved["synced_at"] == row["synced_at"]):
        return "verified_missing_local_entry"
    return "not_established"


def basis(conn, offering_id, session_id, student_id, user):
    offering, _ = dashboard._scope(conn, offering_id, user, student_id)
    _, lessons = calendar.semester_sessions(conn, offering, session_id)
    lesson = lessons[0]
    rows = dashboard._local_rows(conn, offering_id, student_id, session_id, evidence=True)
    record = rows[0] if rows else None
    school = dashboard._smart_rows(conn, offering_id, offering["teacher_id"], student_id, session_id, comparison=True)
    if user["role"] == "teacher" and not record and not school:
        # Allow the current roster and confirmed retakes even before their first record.
        try:
            dashboard._scope(conn, offering_id, {"role": "student", "id": student_id})
        except HTTPException as exc:
            if exc.status_code not in {403, 404}:
                raise
            raise HTTPException(404, "学生不在本课名单中。") from exc

    policy = attendance.load_policy(conn, offering_id)
    current = record or conn.execute("""SELECT context_json, starts_at_ms, ends_at_ms FROM login_attendance_rounds
        WHERE class_offering_id=? AND session_id=? AND is_current=1 AND state<>'void'""",
        (offering_id, session_id)).fetchone()
    try:
        _, window = attendance.comparison_evidence_window(current, lesson)
    except (ValueError, TypeError):
        window = {}
    if window:
        lesson = {**lesson, "_confirmed_window": (window["starts_at_ms"], window["ends_at_ms"])}
    leave = leaves.planned_for_lessons(conn, offering, [lesson], [student_id]).get((session_id, student_id))

    stale = bool(record and record.get("stale_automatic"))
    evidence = attendance._load(record["evidence_json"]) if record and not stale else {}
    if not isinstance(evidence, dict):
        evidence = {}
    missing = evidence.get("uncertainty")
    if missing is not None and (not isinstance(missing, str) or missing not in LABELS):
        evidence["uncertainty"] = "unclassified"
    saved_window = evidence.get("window")
    timing_changed = bool(record and "current_window" in record) or (isinstance(saved_window, dict) and any(
        saved_window.get(key) != window.get(key) for key in ("starts_at_ms", "ends_at_ms")))
    category, label = uncertainty(record, evidence) if record and not stale else (None, None)
    if stale:
        if window and attendance.now_ms() < window["starts_at_ms"]:
            category, label = None, None
        else:
            category, label = "schedule_changed", "课次时段已调整，等待重新统计"
    saved_mode = None if timing_changed else evidence.get("mode")
    decision = _decision(None if stale else record, evidence, leave)
    school_proof = evidence.get("review_school_evidence") if decision in {"school_checked_with_local_entry", "school_leave"} else None
    school_leave_status = evidence.get("review_school_status") if decision == "school_leave" else None
    head = conn.execute("""SELECT observed_at, observed_checkin_id FROM attendance_comparison_schedule
        WHERE session_id=? AND observed_teacher_id=?""", (session_id, offering["teacher_id"])).fetchone()
    return {
        "session_id": session_id, "student_id": student_id, "mode": policy["mode"],
        "applied_mode": saved_mode if isinstance(saved_mode, str) and saved_mode in MODES else None,
        "starts_at_ms": window.get("starts_at_ms"), "ends_at_ms": window.get("ends_at_ms"),
        "source": decision, "uncertainty": category, "uncertainty_label": label,
        "school_proof": school_proof if school_proof in ("observed", "archive") else None,
        "school_leave_status": school_leave_status if school_leave_status in ("SICK_LEAVE", "PERSONAL_LEAVE") else None,
        "school_comparison": _school_comparison(school, evidence, saved_mode or policy["mode"])
                             if category and not stale and not timing_changed else None,
        "observations": None if timing_changed else _observations(evidence),
        "leave": {"status": leave["leave_type"], "actor_role": leave["actor_role"]} if leave else None,
        "school": _school_snapshot(school, head),
    }
