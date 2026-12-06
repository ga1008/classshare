"""Local timetable decisions, scoped restoration and concurrent teacher edits."""
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from classroom_app.services import attendance_comparison_local as comparison
from classroom_app.services import login_attendance_service as local
from classroom_app.services.login_attendance_access_service import record_access
from classroom_app.services import attendance_dashboard_service as dashboard
from classroom_app.services import login_attendance_jobs as jobs
import test_login_attendance_calendar as calendar_fixture


class LocalComparisonTests(unittest.TestCase):
    database = calendar_fixture.TeacherCalendarTests.database
    setUp = calendar_fixture.TeacherCalendarTests.setUp

    def event(self, sid, minute, *, kind, ip="10.2.3.22"):
        record_access(self.conn, student_id=sid, ip_address=ip,
                      source="login" if kind == "login" else "authenticated_request",
                      class_offering_hint=10, action_kind="" if kind == "login" else kind,
                      observed_at_ms=self.start_ms + minute * comparison.MINUTE)

    def mode(self, mode, ip="10.2.3.81"):
        revision = local.load_policy(self.conn, 10)["revision"]
        return comparison.configure_mode(self.conn, 10, self.user, mode, revision, ip)

    def refresh(self, **kwargs):
        return comparison.refresh_local(self.conn, 10, 21, self.user, **kwargs)

    def records(self, rid):
        return {row["student_id"]: row for row in local._records(self.conn, rid)}

    def test_automatic_normal_and_person_recovery_preserves_unrelated_decisions(self):
        self.event(1, 8, kind="operation")
        self.event(2, 1, kind="login")
        result = self.refresh()
        rid = result["round_id"]
        rows = self.records(rid)
        self.assertEqual("PRESENT", rows[1]["status"])
        self.assertEqual(("activity_missing","仅有登录或访问"), comparison.uncertainty(rows[2]))
        self.assertEqual("ABSENT", rows[3]["status"])
        self.assertEqual(0, self.refresh()["changed"])
        comparison.manual_local(self.conn, 10, 21, self.user, category="activity_missing",
                                changes=[dict(student_id=2, revision=rows[2]["revision"], status="PRESENT")])
        self.assertEqual(0, self.refresh()["changed"])
        with self.assertRaises(HTTPException):
            comparison.manual_local(self.conn, 10, 21, self.user, category="activity_missing",
                                    changes=[dict(student_id=2, revision=rows[2]["revision"], status="ABSENT")])
        self.refresh(force=True, student_id=2)
        current = self.records(rid)
        self.assertEqual("PENDING", current[2]["status"])
        self.assertEqual(rows[1], current[1])
        self.assertEqual(0, current[2]["manual_confirmed"])

    def test_modes_and_frozen_network_do_not_infer_historical_teacher_location(self):
        self.event(1, 0, kind="login")
        self.event(1, 4, kind="operation")
        self.event(2, 4, kind="operation", ip="10.9.9.8")
        self.mode("relaxed")
        rid = self.refresh()["round_id"]
        self.assertEqual("PRESENT", self.records(rid)[1]["status"])
        self.mode("strict")
        self.refresh(force=True)
        self.assertEqual("network_unknown", comparison.uncertainty(self.records(rid)[1])[0])
        self.mock_now.return_value = self.start_ms + comparison.MINUTE
        comparison.observe_teacher_network(self.conn, 10, 21, self.user, "10.2.3.1")
        self.mock_now.return_value = self.start_ms + 110 * comparison.MINUTE
        self.refresh(force=True)
        self.assertEqual("PRESENT", self.records(rid)[1]["status"])
        self.assertEqual("network_unknown", comparison.uncertainty(self.records(rid)[2])[0])
        self.assertIsNone(self.mode("strict", "8.8.8.8")["teacher_network"])
        self.refresh(force=True)
        self.assertEqual("PRESENT", self.records(rid)[1]["status"])

    def test_exceptional_requires_verified_exit_and_continuity(self):
        self.mock_now.return_value = self.start_ms + 2 * comparison.MINUTE
        self.mode("exceptional")
        for sid in (1,2,3):
            self.event(sid, -5, kind="login")
            for minute in (10,30,50,70,85):
                if sid != 2 or minute != 50:
                    self.event(sid, minute, kind="operation")
            if sid != 3:
                self.event(sid, 88, kind="logout")
        self.mock_now.return_value = self.start_ms + 100 * comparison.MINUTE
        rows = self.records(self.refresh()["round_id"])
        self.assertEqual("PRESENT", rows[1]["status"])
        self.assertEqual("activity_gap", comparison.uncertainty(rows[2])[0])
        self.assertEqual("logout_window", comparison.uncertainty(rows[3])[0])

    def test_absence_needs_retained_evidence_and_finished_class(self):
        self.mock_now.return_value = self.start_ms - 1
        self.assertIsNone(self.refresh()["round_id"])
        self.mock_now.return_value = self.start_ms + comparison.MINUTE
        rid = self.refresh()["round_id"]
        self.assertEqual("in_progress", comparison.uncertainty(self.records(rid)[1])[0])
        self.mock_now.return_value = self.start_ms + comparison.DAY
        self.refresh()
        self.assertEqual("collection_gap", comparison.uncertainty(self.records(rid)[1])[0])
        self.event(2, 8, kind="operation")
        self.mock_now.return_value += 100 * comparison.DAY
        self.refresh(force=True)
        self.assertEqual("collection_gap", comparison.uncertainty(self.records(rid)[1])[0])


    def test_student_business_receipts_count_only_in_the_effective_period(self):
        self.conn.executemany("""INSERT INTO submissions(student_pk_id,submitted_at,submitted_by_role,answers_json)
            VALUES(?,?,?,?)""", [(1,"2026-11-08T08:40:00","student","{}"),
                                 (3,"2026-11-08T08:40:00","teacher","{}"),
                                 (4,"2026-11-08T08:40:00","student",None),
                                 (5,"2026-11-08T10:00:00","student","{}")])
        self.conn.execute("INSERT INTO classroom_live_responses VALUES(2,'2026-11-01T08:40:00','2026-11-08 09:10:00')")
        rid = self.refresh()["round_id"]
        self.assertEqual(["PRESENT","PRESENT","ABSENT","ABSENT","ABSENT"],
                         [self.records(rid)[sid]["status"] for sid in range(1,6)])
        self.conn.execute("UPDATE class_offering_sessions SET academic_time_text='13:00-14:30' WHERE id=21")
        self.refresh()
        self.assertEqual("collection_gap", comparison.uncertainty(self.records(rid)[1])[0])
        self.assertEqual(local.rules.to_ms("2026-11-08T13:00:00"), local.load_round(self.conn,rid)["starts_at_ms"])

    def test_legacy_exam_visit_is_an_operation_and_a_classroom_landing_is_only_access(self):
        self.conn.executemany("""INSERT INTO classroom_behavior_events
            (class_offering_id,user_pk,user_role,action_type,payload_json,created_at)
            VALUES(10,?,'student','page_view',?,'2026-11-08T09:13:00')""",
            [(1,'{"page":"exam_take","assignment_id":"a"}'), (2,'{"page":"classroom_main"}')])
        rows = self.records(self.refresh()["round_id"])
        self.assertEqual("PRESENT", rows[1]["status"])
        self.assertEqual("activity_missing", comparison.uncertainty(rows[2])[0])

    def test_retention_preserves_a_finalized_local_decision_for_the_same_rule_and_window(self):
        self.event(1, 8, kind="operation")
        rid = self.refresh()["round_id"]
        before = self.records(rid)
        self.conn.execute("DELETE FROM login_attendance_access")
        self.mock_now.return_value += 100 * comparison.DAY
        self.assertEqual(0, self.refresh()["changed"])
        self.assertEqual(before, self.records(rid))
        self.mode("relaxed")
        self.refresh(force=True)
        self.assertEqual("PENDING", self.records(rid)[1]["status"])

    def test_planned_leave_and_absence_reach_personal_dashboard_without_evidence_blob(self):
        self.event(1, 5, kind="operation")
        self.conn.execute("""INSERT INTO attendance_leaves(actor_role,actor_id,request_key,fingerprint,student_id,
            student_name,student_number,class_name,leave_type,reason,starts_at_ms,ends_at_ms,evidence_json,created_at_ms)
            VALUES('student',2,'leave-comparison','abc',2,'二','2','A','SICK_LEAVE','核验',?,?,'{}',?)""",
            (self.start_ms, self.start_ms + 90 * comparison.MINUTE, self.start_ms - 100))
        rid = self.refresh()["round_id"]
        self.refresh(force=True)
        for sid, expected in [(2,"SICK_LEAVE"), (3,"ABSENT")]:
            projected = dict(dashboard._local_rows(self.conn, 10, sid, 21)[0])
            self.assertNotIn("evidence_json", projected)
            self.assertEqual(expected, local.confirmed_record_status(projected, "published"))
            self.assertEqual(expected, local.student_view(self.conn, 10, 21, {"id":sid,"role":"student"})["status"])
            self.assertFalse(self.records(rid)[sid]["manual_confirmed"])

    def test_missing_time_retries_later_and_class_in_progress_blocks_student_appeal(self):
        self.mock_now.return_value = self.start_ms + comparison.MINUTE
        self.conn.execute("UPDATE class_offering_sessions SET academic_section_text='',academic_time_text='' WHERE id=22")
        with patch.object(jobs, "get_db_connection", self.database):
            first = jobs.handle_comparison_scan({})
            second = jobs.handle_comparison_scan({})
        self.assertIn(21, first["completed"])
        self.assertIn(22, [f["session_id"] for f in first["retry_pending"]])
        self.assertNotIn(22, [f["session_id"] for f in second["retry_pending"]])
        student = local.student_view(self.conn, 10, 21, {"id": 1,"role":"student"})
        self.assertFalse(student["can_appeal"])
        self.identity = {"id":1, "role":"student"}
        term = self.client.get(self.base+"/dashboard").json()
        self.assertFalse(next(row for row in term["sessions"] if row["session_id"] == 21)["can_appeal"])
        self.mock_now.return_value = self.start_ms + 90 * comparison.MINUTE
        self.assertTrue(local.student_view(self.conn,10,21,{"id":1,"role":"student"})["can_appeal"])

    def test_teacher_network_conflict_and_denied_or_passive_operations(self):
        from classroom_app.services.login_attendance_access_service import completed_operation
        from test_login_attendance_network import request
        from starlette.responses import Response
        self.mock_now.return_value = self.start_ms + comparison.MINUTE
        comparison.observe_teacher_network(self.conn, 10, 21, self.user,"10.2.3.10")
        comparison.observe_teacher_network(self.conn, 10, 21, self.user,"10.3.3.10")
        net = self.conn.execute("SELECT * FROM attendance_comparison_schedule WHERE session_id=21").fetchone()
        self.assertTrue(net["network_conflict"])
        for path, status, active in [("/api/polls/2/vote",200,True),("/api/polls/2/vote",403,False),
                                     ("/api/classrooms/10/behavior/batch",202,False),("/api/unread",200,False)]:
            req = request()
            req.scope["path"] = path
            req.state.attendance_user = {"id":1,"role":"student"}
            self.assertEqual(active, bool(completed_operation(req, Response(status_code=status))))

    def test_closed_course_rejects_explicit_recovery_and_manual_updates(self):
        rid = self.refresh()["round_id"]
        record = self.records(rid)[1]
        local.close_attendance_for_course(self.conn, 10, self.user)
        for mutation in (lambda: self.refresh(force=True), lambda: comparison.manual_local(
                self.conn, 10, 21, self.user, changes=[{"student_id":1,"revision":record["revision"],"status":"PRESENT"}])):
            with self.assertRaises(HTTPException) as error:
                mutation()
            self.assertEqual(409, error.exception.status_code)
        self.assertEqual(record, self.records(rid)[1])

    def test_manual_change_fences_replaced_round_and_rescheduled_lesson(self):
        rid = self.refresh()["round_id"]
        record = self.records(rid)[1]
        lesson = local._session(self.conn, 10, 21)
        slot = comparison.calendar._slot_revision(lesson)
        update = dict(changes=[{"student_id":1, "revision":record["revision"], "status":"PRESENT"}])
        with self.assertRaises(HTTPException) as replaced:
            comparison.manual_local(self.conn,10,21,self.user,expected_round_id=None,expected_slot_revision=slot,**update)
        self.assertEqual(409,replaced.exception.status_code)
        self.conn.execute("UPDATE class_offering_sessions SET academic_time_text='09:00-10:30' WHERE id=21")
        with self.assertRaises(HTTPException) as rescheduled:
            comparison.manual_local(self.conn,10,21,self.user,expected_round_id=rid,expected_slot_revision=slot,**update)
        self.assertEqual(409,rescheduled.exception.status_code)
        self.assertEqual(record,self.records(rid)[1])

    def test_viewed_old_term_queues_only_missing_owned_lessons_once(self):
        self.mock_now.return_value = self.start_ms + comparison.DAY * 250
        comparison.schedule_viewed_history(self.conn,10,[21,21,24],self.user)
        comparison.schedule_viewed_history(self.conn,10,[21],self.user)
        comparison.schedule_viewed_history(self.conn,10,[22],{"role":"teacher","id":8})
        self.assertEqual([21],[r[0] for r in self.conn.execute("SELECT session_id FROM attendance_comparison_schedule")])
        self.conn.commit()
        with patch.object(jobs,"get_db_connection",self.database):
            self.assertIn(21,jobs.handle_comparison_scan({})["completed"])
        self.assertEqual([21],[r[0] for r in self.conn.execute("SELECT session_id FROM login_attendance_rounds")])
        local.close_attendance_for_course(self.conn,10,self.user)
        comparison.schedule_viewed_history(self.conn,10,[22],self.user)
        self.assertIsNone(self.conn.execute("SELECT 1 FROM attendance_comparison_schedule WHERE session_id=22").fetchone())

    def test_upgraded_evidence_is_scanned_once_even_when_previous_check_is_months_away(self):
        rid = self.refresh()["round_id"]
        self.conn.execute("UPDATE attendance_comparison_schedule SET evidence_version=0 WHERE session_id=21")
        self.event(1, 8, kind="operation")
        with patch.object(jobs, "get_db_connection", self.database):
            self.assertIn(21, jobs.handle_comparison_scan({})["completed"])
            self.assertNotIn(21, jobs.handle_comparison_scan({})["completed"])
        self.assertEqual("PRESENT", self.records(rid)[1]["status"])
