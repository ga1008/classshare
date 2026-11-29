"""Classroom participation lifecycle for an explicitly removed student account."""

import json

from ..db.connection import get_configured_db_engine
from ..time_utils import local_iso
from .account_control_service import table_exists
from .group_assignment_service import lock_group_grading_for_student, try_finalize_group


def lock_student_classrooms(conn, student_id, class_id):
    """Lock the same parents as attendance and membership writers, in ID order."""
    if get_configured_db_engine() == "postgres":
        conn.execute("""
            SELECT id FROM class_offerings
            WHERE class_id=? OR id IN (
                SELECT offering_id FROM class_offering_class_links WHERE class_id=?
                UNION SELECT class_offering_id FROM classroom_retake_students WHERE student_id=?
                UNION SELECT g.class_offering_id FROM study_group_members m
                      JOIN study_groups g ON g.id=m.group_id WHERE m.student_id=?
                UNION SELECT r.class_offering_id FROM login_attendance_records a
                      JOIN login_attendance_rounds r ON r.id=a.round_id WHERE a.student_id=?
            ) ORDER BY id FOR NO KEY UPDATE
        """, (class_id, class_id, student_id, student_id, student_id)).fetchall()
        # Complete in-flight group grading and school publication before taking
        # the student row's exclusive lock. Both writers may need its FK lock.
        assignments = conn.execute("""
            SELECT b.assignment_id FROM assignment_group_bindings b JOIN study_groups g ON g.scheme_id=b.scheme_id
            JOIN study_group_members m ON m.group_id=g.id WHERE m.student_id=? AND m.status='active' AND b.status='active'
            UNION SELECT assignment_id FROM group_assignment_member_results WHERE student_pk_id=? ORDER BY assignment_id
        """, (student_id,student_id)).fetchall()
        for row in assignments:
            lock_group_grading_for_student(conn, row["assignment_id"], student_id)
        from .attendance_withdrawal_service import lock_school_roster
        lock_school_roster(conn, writing_removal=True)



def _remaining_baseline(raw_baseline, entries, expected_ids):
    """Rebuild legacy cohort statistics using the observations in this evaluation."""
    from .login_attendance_rules import cohort_baseline

    baseline = json.loads(raw_baseline)
    if "member_ids" not in baseline:
        return raw_baseline
    observations = [e for e in entries if e["student_id"] in expected_ids]
    first = {e["student_id"]: e.get("first_seen_ms") for e in observations}
    result = cohort_baseline(first, len(expected_ids))
    if "later_access" in baseline:
        last = {e["student_id"]: e.get("last_seen_ms") for e in observations}
        result["later_access"] = cohort_baseline(last, len(expected_ids))
    return json.dumps(result, ensure_ascii=False)


def _remove_local_attendance(conn, student_id):
    from .approval_workflow_service import auto_cancel_requests

    records = conn.execute("SELECT id,round_id FROM login_attendance_records WHERE student_id=? ORDER BY round_id",
                           (student_id,)).fetchall()
    if records:
        auto_cancel_requests(conn, request_type="login_attendance_appeal",
                             subject_ids=[str(row["id"]) for row in records], note="学生已从班级名册移除。")
    conn.execute("""DELETE FROM login_attendance_audit WHERE record_id IN
                    (SELECT id FROM login_attendance_records WHERE student_id=?)""", (student_id,))
    conn.execute("DELETE FROM login_attendance_access WHERE student_id=?", (student_id,))
    conn.execute("DELETE FROM login_attendance_attention WHERE student_id=?", (student_id,))
    conn.execute("DELETE FROM login_attendance_records WHERE student_id=?", (student_id,))

    for record in records:
        round_id = record["round_id"]
        remaining = {r["student_id"]: dict(r) for r in conn.execute(
            "SELECT student_id,expected,first_seen_ms,last_seen_ms FROM login_attendance_records WHERE round_id=?",
            (round_id,)).fetchall()}
        expected = {sid for sid, row in remaining.items() if row["expected"]}
        evaluations = conn.execute("SELECT id,baseline_json,results_json FROM login_attendance_evaluations WHERE round_id=?",
                                   (round_id,)).fetchall()
        for evaluation in evaluations:
            entries = json.loads(evaluation["results_json"])
            retained = [e for e in entries if e["student_id"] != student_id]
            if len(retained) != len(entries):
                conn.execute("UPDATE login_attendance_evaluations SET results_json=?,baseline_json=? WHERE id=?",
                             (json.dumps(retained, ensure_ascii=False),
                              _remaining_baseline(evaluation["baseline_json"], retained, expected), evaluation["id"]))
        row = conn.execute("SELECT baseline_json FROM login_attendance_rounds WHERE id=?", (round_id,)).fetchone()
        conn.execute("UPDATE login_attendance_rounds SET revision=revision+1,baseline_json=? WHERE id=?",
                     (_remaining_baseline(row["baseline_json"], remaining.values(), expected), round_id))


def remove_student_participation(conn, student_id):
    """Revoke current and archived participation while preserving shared class work."""
    from .attendance_withdrawal_service import record_removed_student
    from .collaboration_service import replace_departed_group_leader

    record_removed_student(conn, student_id)
    _remove_local_attendance(conn, student_id)
    group_assignments = conn.execute("""
        SELECT DISTINCT b.assignment_id,g.id AS group_id FROM study_group_members m
        JOIN study_groups g ON m.group_id=g.id
        JOIN assignment_group_bindings b ON b.scheme_id=g.scheme_id AND b.status='active'
        WHERE m.student_id=? AND m.status='active' ORDER BY b.assignment_id,g.id
    """, (student_id,)).fetchall()
    leaders = conn.execute("SELECT id FROM study_groups WHERE leader_student_id=? ORDER BY id", (student_id,)).fetchall()
    conn.execute("DELETE FROM study_group_members WHERE student_id=?", (student_id,))
    for group in leaders:
        replace_departed_group_leader(conn, group["id"], local_iso())
    conn.execute("DELETE FROM group_invitations WHERE invitee_student_id=? OR inviter_student_id=?", (student_id, student_id))
    conn.execute("DELETE FROM project_topic_archived_roster WHERE student_id=?", (student_id,))
    conn.execute("DELETE FROM group_assignment_member_results WHERE student_pk_id=?", (student_id,))
    conn.execute("DELETE FROM peer_reviews WHERE reviewer_student_id=? OR reviewee_student_id=?", (student_id, student_id))
    conn.execute("DELETE FROM classroom_retake_students WHERE student_id=?", (student_id,))
    conn.execute("DELETE FROM teacher_academic_roster_memberships WHERE student_id=?", (student_id,))

    conn.execute("DELETE FROM poll_votes WHERE voter_id=?", (student_id,))
    conn.execute("DELETE FROM poll_ballots WHERE voter_id=?", (student_id,))
    conn.execute("DELETE FROM poll_participants WHERE student_id=?", (student_id,))
    conn.execute("DELETE FROM group_chat_messages WHERE sender_role='student' AND sender_user_pk=?", (student_id,))
    conn.execute("DELETE FROM group_chat_attachments WHERE uploaded_by_role='student' AND uploaded_by_user_pk=?", (student_id,))
    # Remove cached quotations without disturbing the reply or a teacher with the same numeric id.
    actor_text = str(student_id)
    conn.execute("""UPDATE chat_logs SET quote_message_id=NULL,quote_payload_json=NULL WHERE quote_message_id IN
                    (SELECT id FROM chat_logs WHERE user_role='student' AND user_id=?)""", (actor_text,))
    conn.execute("DELETE FROM chat_logs WHERE user_role='student' AND user_id=?", (actor_text,))
    conn.execute("DELETE FROM discussion_attachments WHERE uploaded_by_role='student' AND uploaded_by_user_id=?", (actor_text,))
    for table in ("classroom_behavior_profiles", "classroom_behavior_states", "classroom_behavior_events"):
        conn.execute(f"DELETE FROM {table} WHERE user_role='student' AND user_pk=?", (student_id,))
    # Some native PostgreSQL projections predate student foreign keys.
    for table in ("learning_progress_snapshots", "cultivation_score_events", "cultivation_score_event_archives",
                  "cultivation_weekly_snapshots", "cultivation_alerts", "classroom_live_responses",
                  "classroom_live_questions", "classroom_live_help_signals"):
        conn.execute(f"DELETE FROM {table} WHERE student_id=?", (student_id,))
    # Optional, lazily installed participation projections.
    for table in ("student_point_ledger", "student_activity_days", "student_activity_streaks", "student_achievements"):
        if table_exists(conn, table):
            conn.execute(f"DELETE FROM {table} WHERE student_id=?", (student_id,))

    conn.execute("DELETE FROM students WHERE id=?", (student_id,))
    for row in group_assignments:
        try_finalize_group(conn, assignment_id=row["assignment_id"], group_id=row["group_id"])
