"""Local timetable decisions, scoped restoration and concurrent teacher edits."""
import json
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

    def material_progress(self, sid, *, offering=10, **fields):
        self.conn.execute("""CREATE TABLE IF NOT EXISTS learning_material_progress(class_offering_id INTEGER,student_id INTEGER,
            material_id INTEGER,session_id INTEGER,first_viewed_at TEXT,last_viewed_at TEXT,updated_at TEXT,
            active_seconds INTEGER DEFAULT 0,mastered INTEGER DEFAULT 0,completed INTEGER DEFAULT 0,mastered_at TEXT,
            mastery_source TEXT DEFAULT '',progress_rule_version TEXT DEFAULT 'material_single_tier_fallback_v2',
            mastery_attempts INTEGER DEFAULT 0,mastery_last_attempt_json TEXT DEFAULT '{}',metadata_json TEXT)""")
        values = {"class_offering_id":offering,"student_id":sid,"material_id":17,"session_id":99,
                  "first_viewed_at":"2026-11-08T08:42:10","last_viewed_at":"2026-11-28T12:48:15",
                  "updated_at":"2026-11-28T12:48:15","metadata_json":'{"page_key":"material_render_shell"}', **fields}
        self.conn.execute(f"INSERT INTO learning_material_progress ({','.join(values)}) VALUES({','.join('?' for _ in values)})",
                          tuple(values.values()))

    def test_automatic_normal_and_person_recovery_preserves_unrelated_decisions(self):
        self.event(1, 8, kind="operation")
        self.event(2, 1, kind="login")
        result = self.refresh()
        rid = result["round_id"]
        rows = self.records(rid)
        self.assertEqual("PRESENT", rows[1]["status"])
        self.assertEqual(("activity_missing","仅有登录或访问"), comparison.uncertainty(rows[2]))
        self.assertEqual("collection_gap", comparison.uncertainty(rows[3])[0])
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
        self.assertEqual(["PRESENT","PRESENT","PENDING","PENDING","PENDING"],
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

    def test_only_student_authored_business_actions_count(self):
        inside, outside = "2026-11-08T08:44:15", "2026-11-07T08:44:15"
        self.conn.execute("INSERT INTO classroom_live_questions VALUES(1,?,?)", (inside, outside))
        self.conn.execute("INSERT INTO classroom_live_questions VALUES(2,?,?)", (outside, inside))
        self.conn.execute("INSERT INTO classroom_live_help_signals VALUES(3,?,?)", (inside, outside))
        self.conn.execute("INSERT INTO group_chat_messages VALUES(4,'student',?)", (inside,))
        self.conn.execute("INSERT INTO group_chat_messages VALUES(2,'teacher',?)", (inside,))
        self.conn.execute("INSERT INTO poll_ballots VALUES(5,?,?,1)", (outside, inside))
        rows = self.records(self.refresh()["round_id"])
        for sid, source in ((1, "classroom_question"), (3, "help_signal"), (4, "group_discussion"), (5, "poll_ballot")):
            self.assertEqual("PRESENT", rows[sid]["status"])
            observed = local._load(rows[sid]["evidence_json"])["observations"]
            self.assertEqual([source], observed["operation_sources"])
            self.assertEqual(1, observed["operation_count"])
        self.assertEqual("PENDING", rows[2]["status"])

    def test_class_material_requires_in_window_reading_or_a_verified_check_attempt(self):
        runtime = dict(active_seconds=240, mastered=1, completed=1, mastered_at="2026-11-08T08:47:38",
                       mastery_source="single_tier_fallback")
        self.material_progress(1, **runtime)  # Later revisit only changes last_viewed_at.
        self.material_progress(2, **{**runtime,"mastery_source":"legacy_completed",
                                     "progress_rule_version":"legacy_completed_full_credit"})
        self.material_progress(3, last_viewed_at="2026-11-08T09:14:00", active_seconds=35)
        self.material_progress(4, offering=11, **runtime)  # Another course; same person and time.
        self.material_progress(5, first_viewed_at="2026-11-06T09:22:00", mastery_attempts=1,
            mastery_last_attempt_json=json.dumps({"version":"material_mastery_v2","submitted_at":"2026-11-08T09:12:00",
                                                  "answers":{"q1":"a"},"grading":{"status":"retry"}}))
        rows = self.records(self.refresh()["round_id"])
        self.assertEqual(["PRESENT","PENDING","PRESENT","PENDING","PRESENT"], [rows[i]["status"] for i in range(1,6)])
        for sid, source in [(1, "material_reading"),(3,"material_reading"),(5,"material_check")]:
            self.assertEqual([source],local._load(rows[sid]["evidence_json"])["observations"]["operation_sources"])
        self.assertEqual(0, local._load(rows[4]["evidence_json"])["observations"]["material_entry_count"])

    def test_material_only_first_receipt_can_corroborate_school_but_never_creates_an_operation(self):
        self.material_progress(1)
        self.material_progress(2,first_viewed_at="2026-11-01T09:10:00",mastered_at="2026-11-08T09:45:00",
                               active_seconds=900,mastery_source="single_tier_fallback",mastered=1,completed=1)
        self.material_progress(3,metadata_json='{"page_key":"dashboard"}',active_seconds=900)
        self.material_progress(4,mastered_at="2026-11-08T08:42:10",active_seconds=60,mastery_source="single_tier_fallback",
                               mastered=1,completed=1)
        self.material_progress(5,last_viewed_at="2026-11-08T09:55:00",active_seconds=0)
        rid = self.refresh()["round_id"]
        self.assertEqual(["PENDING"]*5,[self.records(rid)[s]["status"] for s in range(1,6)])
        school = {s: {"source":"school_checked","status":"PRESENT","label":"已签到","reference":f"api:{s}",
                     "school_window":{"starts_at_ms":self.start_ms,"ends_at_ms":self.start_ms + 90 * comparison.MINUTE}}
                  for s in range(1,6)}
        with patch("classroom_app.services.attendance_comparison_evidence.lesson_evidence",return_value=school):
            self.refresh(pending_only=True)
        rows = self.records(rid)
        self.assertEqual(["PRESENT","PENDING","PENDING","PRESENT","PRESENT"],[rows[s]["status"] for s in range(1,6)])
        self.assertEqual(0,local._load(rows[1]["evidence_json"])["observations"]["operation_count"])

    def test_validated_material_interval_requires_sustained_in_window_activity_and_never_proves_a_lan(self):
        for sid, seconds in ((1, 200), (2, 60)):
            start = self.start_ms + 5 * comparison.MINUTE
            meta = {"page_key":"material_render_shell","_collection_coverage_v2":
                    json.dumps({"reference":start+300000,"ranges":{"learning":[[start,start+1000*seconds]]}})}
            self.material_progress(sid,first_viewed_at="2026-11-06T09:22:00",metadata_json=json.dumps(meta))
        rid = self.refresh()["round_id"]
        self.assertEqual(["PRESENT","PENDING"], [self.records(rid)[s]["status"] for s in (1,2)])
        self.mode("strict")
        self.refresh(force=True,student_id=1)
        self.assertEqual("network_unknown",comparison.uncertainty(self.records(rid)[1])[0])

    def test_corroboration_requires_a_personal_in_window_login_or_the_correct_class(self):
        self.event(1, 3, kind="login")
        events = [(2,10,"page_view",'{"page":"classroom_main"}'), (3,20,"page_view",'{"page":"classroom_main"}'),
                  (4,10,"page_focus","{}"), (5,10,"page_enter",'{"page_key":"classroom_discussion"}')]
        self.conn.executemany("""INSERT INTO classroom_behavior_events
            (user_pk,class_offering_id,user_role,created_at,action_type,payload_json)
            VALUES(?,?,'student','2026-11-08T09:13:00',?,?)""", events)
        window = {"starts_at_ms": self.start_ms, "ends_at_ms": self.start_ms + 90 * comparison.MINUTE}
        checked = {i: {"source":"school_checked","status":"PRESENT","label":"已签到","reference":f"api:{i}",
                       "school_window":window,"school_synced_at":"2026-11-08T12:00:00"}
                   for i in range(1,6)}
        with patch("classroom_app.services.attendance_comparison_evidence.lesson_evidence",return_value=checked):
            rows = self.records(self.refresh()["round_id"])
            self.assertEqual(["PRESENT","PRESENT","PENDING","PENDING","PENDING"], [rows[i]["status"] for i in range(1,6)])
            self.assertEqual("school_checked_with_local_entry",local._load(rows[2]["evidence_json"])["review_source"])
            self.assertEqual(0, local._load(rows[3]["evidence_json"])["observations"]["class_entry_count"])
            self.assertEqual({"reference":"api:3","synced_at":"2026-11-08T12:00:00"},
                             local._load(rows[3]["evidence_json"])["school_unpaired"])
            self.assertNotIn("school_unpaired", local._load(rows[2]["evidence_json"]))
            checked[1]["school_window"] = {**window, "starts_at_ms": self.start_ms + 15 * comparison.MINUTE}
            self.refresh(force=True,student_id=1)
            self.assertEqual("PENDING", self.records(rows[1]["round_id"])[1]["status"])
            self.mode("strict")
            self.refresh(force=True)
            self.assertEqual("PENDING", self.records(rows[1]["round_id"])[1]["status"])

    def test_pending_review_uses_current_mode_and_preserves_terminal_rows(self):
        self.event(1, 5, kind="login")
        self.event(2, 4, kind="operation")
        rid = self.refresh()["round_id"]
        before = self.records(rid)
        comparison.manual_local(self.conn,10,21,self.user,changes=[
            {"student_id":3,"revision":before[3]["revision"],"status":"ABSENT"}])
        self.conn.execute("""UPDATE login_attendance_records SET status='ABSENT',evidence_json='{"disputed":true}'
                             WHERE round_id=? AND student_id=4""",(rid,))
        self.event(4, 3, kind="login")
        self.mode("relaxed")
        frozen = self.records(rid)
        result = self.refresh(pending_only=True)
        rows = self.records(rid)
        self.assertEqual((3,2,1), (result["processed"],result["resolved"],result["remaining"]))
        self.assertEqual(("PRESENT","PRESENT","ABSENT","PRESENT","PENDING"),tuple(rows[s]["status"] for s in range(1,6)))
        self.assertEqual(frozen[2], rows[2])
        self.assertEqual(frozen[3], rows[3])
        self.assertEqual("relaxed", local._load(rows[1]["evidence_json"])["mode"])
        self.assertEqual(0, self.refresh(pending_only=True)["changed"])

    def test_pending_legacy_round_prefers_its_actual_time_and_never_expands_a_single_student_review(self):
        rid = self.refresh()["round_id"]
        start = local.rules.to_ms("2026-11-08T07:30:00")
        end = local.rules.to_ms("2026-11-08T08:15:00")
        self.conn.execute("""UPDATE login_attendance_rounds SET starts_at_ms=?,ends_at_ms=?,
            context_json='{"time_source":"teacher_confirmed"}' WHERE id=?""", (start, end, rid))
        self.event(1, -38, kind="operation")
        self.event(2, 5, kind="operation")
        frozen = self.records(rid)
        result = self.refresh(student_id=1, pending_only=True)
        rows = self.records(rid)
        self.assertEqual((1, 1, 0), (result["processed"], result["resolved"], result["remaining"]))
        self.assertEqual("PRESENT", rows[1]["status"])
        self.assertEqual(frozen[2], rows[2])
        facts = local._load(rows[1]["evidence_json"])
        self.assertEqual(start, facts["window"]["starts_at_ms"])
        self.assertEqual(1, self.refresh(student_id=2,pending_only=True)["remaining"])

    def test_scoped_review_of_a_moved_period_keeps_the_full_recalculation_due(self):
        self.event(2, 3, kind="operation")
        self.mock_now.return_value = self.start_ms + 2 * comparison.DAY
        rid = self.refresh()["round_id"]
        old = self.records(rid)
        self.conn.execute("UPDATE class_offering_sessions SET academic_time_text='09:00-10:30' WHERE id=21")
        self.event(1, 40, kind="operation")
        for student in (1, None):
            self.conn.execute("UPDATE attendance_comparison_schedule SET next_check_ms=? WHERE session_id=21",
                              (self.mock_now.return_value + 180 * comparison.DAY,))
            self.refresh(student_id=student,pending_only=True)
            self.assertEqual(self.start_ms,local.load_round(self.conn,rid)["starts_at_ms"])
            self.assertEqual("PRESENT",self.records(rid)[1]["status"])
            self.assertEqual(old[2],self.records(rid)[2])
            self.assertEqual(0,self.conn.execute("SELECT next_check_ms FROM attendance_comparison_schedule WHERE session_id=21").fetchone()[0])
        self.conn.commit()
        with patch.object(jobs,"get_db_connection",self.database):
            self.assertIn(21,jobs.handle_comparison_scan({})["completed"])
        self.assertEqual(local.rules.to_ms("2026-11-08T09:00:00"),local.load_round(self.conn,rid)["starts_at_ms"])
        self.assertEqual("PENDING",self.records(rid)[2]["status"])
        self.assertGreater(self.conn.execute("SELECT next_check_ms FROM attendance_comparison_schedule WHERE session_id=21").fetchone()[0],
                           self.mock_now.return_value)

    def test_pending_review_skips_missing_register_and_finishes_a_fully_settled_register(self):
        self.assertIsNone(self.refresh(pending_only=True)["round_id"])
        rid = self.refresh()["round_id"]
        self.conn.execute("""UPDATE login_attendance_records SET status='PRESENT',manual_confirmed=1
            WHERE round_id=? AND expected=1""", (rid,))
        self.conn.execute("UPDATE attendance_comparison_schedule SET evidence_version=0,next_check_ms=0")
        result = self.refresh(pending_only=True)
        self.assertEqual((0,0,0), (result["changed"],result["resolved"],result["remaining"]))
        schedule = self.conn.execute("SELECT next_check_ms,evidence_version FROM attendance_comparison_schedule").fetchone()
        self.assertGreater(schedule[0], local.now_ms())
        self.assertEqual(comparison.EVIDENCE_VERSION,schedule[1])

    def test_more_evidence_for_the_same_result_does_not_revoke_a_school_write(self):
        self.event(1, 5, kind="operation")
        rid = self.refresh()["round_id"]
        round_version = local.load_round(self.conn, rid)["revision"]
        record_version = self.records(rid)[1]["revision"]
        self.event(1, 8, kind="operation")
        with patch.object(comparison,"settlement_school_guard") as guard, patch.object(comparison,"revoke_for_local_changes") as revoke:
            self.assertEqual(1, self.refresh(student_id=1)["changed"])
            guard.assert_not_called()
            revoke.assert_not_called()
        current = self.records(rid)[1]
        self.assertEqual(record_version, current["revision"])
        self.assertEqual(round_version, local.load_round(self.conn, rid)["revision"])
        self.assertEqual(2, local._load(current["evidence_json"])["observations"]["operation_count"])

    def test_retention_preserves_a_finalized_local_decision_for_the_same_rule_and_window(self):
        self.event(1, 8, kind="operation")
        rid = self.refresh()["round_id"]
        before = self.records(rid)
        self.conn.execute("DELETE FROM login_attendance_access")
        self.mock_now.return_value += 100 * comparison.DAY
        self.refresh()
        self.assertEqual(before[1], self.records(rid)[1])
        self.mode("relaxed")
        self.refresh(force=True)
        self.assertEqual("PENDING", self.records(rid)[1]["status"])

    def test_planned_leave_and_unknown_reach_personal_dashboard_without_evidence_blob(self):
        self.event(1, 5, kind="operation")
        self.conn.execute("""INSERT INTO attendance_leaves(actor_role,actor_id,request_key,fingerprint,student_id,
            student_name,student_number,class_name,leave_type,reason,starts_at_ms,ends_at_ms,evidence_json,created_at_ms)
            VALUES('student',2,'leave-comparison','abc',2,'二','2','A','SICK_LEAVE','核验',?,?,'{}',?)""",
            (self.start_ms, self.start_ms + 90 * comparison.MINUTE, self.start_ms - 100))
        rid = self.refresh()["round_id"]
        self.refresh(force=True)
        for sid, expected in [(2,"SICK_LEAVE"), (3,"PENDING")]:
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
