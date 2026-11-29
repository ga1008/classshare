"""Class management deletion across a merged classroom using an isolated application DB."""
import json
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from classroom_app.database import get_db_connection
from classroom_app.routers.manage_parts.classes_courses_classes import api_delete_class_student
from classroom_app.services import collaboration_service as groups
from classroom_app.services import classroom_interaction_service as activities
from classroom_app.services import poll_service
from classroom_app.services.login_attendance_access_service import record_access
from classroom_app.services import login_attendance_service as attendance
from tests.sqlite_database_fixture import isolated_sqlite_database


class StudentClassroomWithdrawalTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(isolated_sqlite_database())
        self.teacher = {"id": 733, "role": "teacher", "name": "教师"}
        with get_db_connection() as conn:
            conn.execute("INSERT INTO teachers (id,email,name,hashed_password,is_active) VALUES (733,'qa@example.invalid','教师','x',1),(799,'other@example.invalid','其他','x',1)")
            conn.execute("INSERT INTO courses (id,name,created_by_teacher_id) VALUES (733,'Python',733)")
            conn.execute("INSERT INTO classes (id,name,created_by_teacher_id) VALUES (733,'A',733),(734,'B',733)")
            conn.execute("INSERT INTO class_offerings (id,course_id,class_id,teacher_id) VALUES (733,733,733,733)")
            conn.execute("INSERT INTO class_offering_class_links (offering_id,class_id,teacher_id) VALUES (733,734,733)")
            conn.executemany("INSERT INTO students (id,name,student_id_number,class_id) VALUES (?,?,?,?)",
                             [(n, f"学生{n}", f"QA{n}", 733 if n == 735 else 734) for n in (733, 734, 735, 736)])
            scheme = groups.create_group_scheme(conn, 733, self.teacher, dict(allocation_mode="self", group_count=2,
                                                                              min_members=1, max_members=3))
            self.scheme = scheme["id"]
            self.group = scheme["groups"][0]["id"]
            for sid in (733, 734):
                groups.teacher_assign_to_scheme_group(conn, self.group, self.teacher, sid)
            groups.assign_scheme_leader(conn, self.group, self.teacher, 733)
            conn.commit()

    def test_group_leader_waitlist_attendance_and_interactions(self):
        student = {"id": 733, "role": "student", "name": "学生733"}
        with get_db_connection() as conn:
            quiz = activities.create_activity(conn, 733, self.teacher, {
                "kind": "quiz", "title": "测验", "prompt": "请选择", "options": [
                    {"label": "A", "is_correct": True}, {"label": "B", "is_correct": False}]})
            correct = conn.execute("SELECT id FROM classroom_live_options WHERE activity_id=? AND is_correct=1",
                                   (quiz["id"],)).fetchone()[0]
            activities.respond_to_activity(conn, quiz["id"], student, {"option_id": correct})
            conn.execute("""INSERT INTO polls(id,title,owner_role,owner_user_pk) VALUES (60,'课堂投票','teacher',733)""")
            conn.executemany("INSERT INTO poll_ballots(poll_id,voter_id) VALUES(60,?)", [(733,), (734,)])
            conn.executemany("INSERT INTO poll_votes(poll_id,voter_id,option_id) VALUES(60,?,1)", [(733,), (734,)])
            conn.execute("INSERT INTO poll_participants(poll_id,student_id) VALUES(60,733)")
            conn.execute("INSERT INTO group_invitations(group_id,class_offering_id,inviter_student_id,invitee_student_id) VALUES(?,733,734,735)", (self.group,))
            conn.executemany("""INSERT INTO group_chat_messages(group_id,sender_role,sender_user_pk,content)
                                VALUES(?,?,733,'消息')""", [(self.group, "student"), (self.group, "teacher")])
            conn.execute("""INSERT INTO login_attendance_rounds(id,class_offering_id,teacher_id,request_key,starts_at_ms,ends_at_ms,
                         window_start_ms,window_end_ms,settle_at_ms,created_at_ms,next_evaluation_ms,policy_json,context_json)
                         VALUES(30,733,733,'qa',1,100,1,100,200,1,200,'{}','{}')""")
            conn.executemany("""INSERT INTO login_attendance_records(round_id,student_id,student_number,name,updated_at_ms)
                                VALUES(30,?,?,?,1)""", [(sid, f"QA{sid}", str(sid)) for sid in (733,734,735,736)])
            conn.execute("""INSERT INTO login_attendance_evaluations(round_id,evaluated_at_ms,algorithm_version,
                         input_hash,baseline_json,watermark_json,results_json) VALUES(30,200,'test','hash','{}','{}',?)""",
                         (json.dumps([{"student_id": sid} for sid in (733,734,735,736)]),))
            record_access(conn, student_id=733, ip_address='192.0.2.1', source='login')
            conn.commit()

        self.assertEqual(api_delete_class_student(733, self.teacher)["status"], "success")
        self.assertEqual(api_delete_class_student(735, self.teacher)["status"], "success")
        with get_db_connection() as conn:
            view = groups._serialize_scheme(conn, groups._load_scheme(conn, self.scheme), self.teacher)
            self.assertEqual((view["total_students"], view["grouped_count"], view["ungrouped_count"]), (2,1,1))
            group = next(g for g in view["groups"] if g["id"]==self.group)
            self.assertEqual(group["leader_student_id"], 734)
            self.assertEqual(conn.execute("SELECT member_role FROM study_group_members WHERE group_id=? AND student_id=734", (self.group,)).fetchone()[0], "leader")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM group_invitations WHERE group_id=?", (self.group,)).fetchone()[0], 0)
            self.assertEqual([r[0] for r in conn.execute("SELECT voter_id FROM poll_votes WHERE poll_id=60")], [734])
            self.assertEqual([r[0] for r in conn.execute("SELECT sender_role FROM group_chat_messages WHERE group_id=?", (self.group,))], ["teacher"])
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM classroom_live_responses WHERE activity_id=?", (quiz["id"],)).fetchone()[0], 0)
            self.assertEqual([r["student_id"] for r in attendance._records(conn, 30)], [734,736])
            self.assertEqual(json.loads(conn.execute("SELECT results_json FROM login_attendance_evaluations WHERE round_id=30").fetchone()[0]),
                             [{"student_id":734},{"student_id":736}])
            record_access(conn, student_id=733, ip_address='192.0.2.1', source='authenticated_request')
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM login_attendance_access WHERE student_id=733").fetchone()[0], 0)
            poll_service._write_participants(conn, 60, [733, 734, 735])
            self.assertEqual([r[0] for r in conn.execute("SELECT student_id FROM poll_participants WHERE poll_id=60")], [734])
            with self.assertRaises(HTTPException):
                poll_service.vote(conn, 60, student, [1])

    def test_stale_school_roster_cannot_recreate_removed_account(self):
        from classroom_app.services.academic_roster_sync_service import (
            AcademicRosterStudent, AcademicTeachingClassRoster, _upsert_student,
        )
        from classroom_app.services.attendance_withdrawal_service import is_removed_student_number

        api_delete_class_student(735, self.teacher)
        with get_db_connection() as conn:
            incoming = AcademicRosterStudent(student_number="QA735", name="学生735", class_name="A")
            roster = AcademicTeachingClassRoster(teaching_class_id="QA", teaching_class_name="QA", course_name="Python")
            result = _upsert_student(conn, teacher_id=733, class_id=733, student=incoming, roster=roster,
                                     synced_at="2026-11-29", stats={}, warnings=[], prepared_authority_ids=frozenset())
            self.assertIsNone(result)
            self.assertTrue(is_removed_student_number(conn, "QA735"))
            conn.execute("INSERT INTO students (id,name,student_id_number,class_id) VALUES (800,'重新登记','QA735',733)")
            self.assertFalse(is_removed_student_number(conn, "QA735"))

    def test_withdrawal_history_does_not_block_removing_an_empty_class(self):
        from classroom_app.services.teaching_lifecycle_service import build_teaching_delete_review

        with get_db_connection() as conn:
            conn.execute("INSERT INTO classes (id,name,created_by_teacher_id) VALUES (801,'曾有学生的班',733)")
            conn.execute("INSERT INTO students (id,name,student_id_number,class_id) VALUES (801,'退学学生','QA801',801)")
            conn.commit()
        api_delete_class_student(801, self.teacher)
        with get_db_connection() as conn:
            review = build_teaching_delete_review(conn, kind="class", resource_id=801, user=self.teacher)
            self.assertTrue(review["can_execute"], review["blockers"])
            self.assertIsNotNone(conn.execute("SELECT student_number FROM student_withdrawals WHERE student_number='QA801'").fetchone())

    def test_owner_check_and_failed_deletion_preserve_data(self):
        with self.assertRaises(HTTPException) as error:
            api_delete_class_student(733, {"id":799,"role":"teacher"})
        self.assertEqual(error.exception.status_code, 404)
        with patch("classroom_app.services.account_credentials_service.actor_authority_changed", side_effect=RuntimeError("rollback check")):
            with self.assertRaisesRegex(RuntimeError, "rollback check"):
                api_delete_class_student(733, self.teacher)
        with get_db_connection() as conn:
            self.assertIsNotNone(conn.execute("SELECT id FROM students WHERE id=733").fetchone())
            self.assertEqual(conn.execute("SELECT leader_student_id FROM study_groups WHERE id=?", (self.group,)).fetchone()[0], 733)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM study_group_members WHERE group_id=?", (self.group,)).fetchone()[0], 2)
