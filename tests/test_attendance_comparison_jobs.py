"""Exact directional actions against a synthetic school, including scheduler resumption."""
import asyncio
import json
import time
from unittest.mock import AsyncMock, patch

from classroom_app.db import schema_scheduler
from classroom_app.routers import attendance_comparison_jobs as routes
from classroom_app.routers import login_attendance as read_routes
from classroom_app.services import attendance_comparison_jobs as jobs
from classroom_app.services import login_attendance_service as local
from classroom_app.services import smart_classroom_auto_sync_service as auto
from classroom_app.services import smart_classroom_calendar_sync_service as calendar
from classroom_app.services import smart_classroom_miniapp_adapter as mini
from tests.test_smart_classroom_workflow_router import WorkflowRouterFixture


class ComparisonJobTests(WorkflowRouterFixture):
    def setUp(self):
        super().setUp()
        self.client.app.include_router(routes.router)
        self.client.app.include_router(read_routes.router)
        for module in (jobs, calendar, routes, read_routes):
            self.enterContext(patch.object(module, "get_db_connection", self.database))
        self.enterContext(patch.object(schema_scheduler, "_SCHEMA_READY", False))
        schema_scheduler.ensure_scheduler_schema(self.conn)
        self.conn.commit()
        self.url = "/api/classrooms/10/login-attendance/comparison/jobs"

    def submit(self, action, key="comparison-key", **scope):
        return self.client.post(self.url, json={"action": action, "idempotency_key": key, **scope}, headers=self.headers)

    def step(self, job_id):
        self.conn.execute("UPDATE scheduled_tasks SET status='running',locked_by='fixture',locked_at='now' WHERE id=?", (job_id,))
        self.conn.commit()
        task = dict(self.conn.execute("SELECT * FROM scheduled_tasks WHERE id=?", (job_id,)).fetchone())
        asyncio.run(jobs.process({**task, "payload": json.loads(task["payload_json"])}))
        return self.client.get(f"{self.url}/{job_id}").json()

    def job(self, action, key="comparison-key", **scope):
        request = self.submit(action, key, **scope)
        self.assertEqual(202, request.status_code, request.text)
        return request.json()["job_id"]

    def read_person(self, student_id):
        response = self.client.get(f"/api/classrooms/10/login-attendance/comparison/students/{student_id}")
        self.assertEqual(200, response.status_code, response.text)
        return response.json()["rows"][0]

    def test_refresh_without_local_round_and_failed_refresh_preserves_snapshot(self):
        job = self.job("refresh", session_id=21)
        self.assertEqual(job, self.job("refresh", "duplicate-key", session_id=21))
        self.assertEqual(409, self.submit("pull", "other-key", session_id=21).status_code)
        self.assertEqual(job, self.client.get(self.url + "/active").json()["job"]["job_id"])
        self.assertEqual("completed", self.step(job)["state"])
        self.assertFalse(self.conn.execute("SELECT 1 FROM login_attendance_rounds").fetchone())
        self.assertEqual(2, self.conn.execute("SELECT COUNT(*) FROM smart_classroom_checkin_students").fetchone()[0])
        self.assertEqual((None, "ABSENT"), tuple(self.read_person(1)[k] for k in ("local_status", "online_status")))
        mini.read_slot.side_effect = TimeoutError()
        failed = self.step(self.job("pull", "newer-key", session_id=21, student_id=2))
        self.assertEqual(("failed", 1), (failed["state"], failed["done"]))
        self.assertFalse(self.conn.execute("SELECT 1 FROM login_attendance_rounds").fetchone())
        self.assertEqual(2, self.conn.execute("SELECT COUNT(*) FROM smart_classroom_checkin_students").fetchone()[0])
        self.assertIsNone(self.client.get(self.url + "/active").json()["job"])

    def test_pull_overrides_newer_local_for_one_student_only(self):
        self.seed_round()
        self.conn.execute("UPDATE login_attendance_records SET decided_at_ms=2300000000000")
        self.conn.commit()
        result = self.step(self.job("pull", student_id=1, session_id=21))
        self.assertEqual("completed", result["state"], result)
        self.assertEqual([("ABSENT", 0), ("ABSENT", 1)], [tuple(r) for r in self.conn.execute(
            "SELECT status,manual_confirmed FROM login_attendance_records ORDER BY student_id")])
        mini.change_student.assert_not_awaited()

    def test_push_resumes_through_pinned_worker_and_preserves_other_students(self):
        self.seed_round()
        self.remote["S2"] = "SICK_LEAVE"
        mini.change_student.side_effect = lambda _, rid, number, state: self.remote.update({number: state})
        job = self.job("push", student_id=2)
        first = self.step(job)
        self.assertEqual(("running", 0), (first["state"], first["done"]), first)
        self.assertEqual("confirmed", asyncio.run(auto.process_auto_sync(7, 31))["state"])
        self.assertEqual({"S1": "UNCHECKED", "S2": "UNCHECKED"}, self.remote)
        self.assertEqual("completed", self.step(job)["state"])
        target = self.read_person(2)
        self.assertEqual(("ABSENT", "ABSENT", False), (target["local_status"], target["online_status"], target["different"]))
        lesson = self.client.get("/api/classrooms/10/login-attendance/comparison/sessions/21")
        self.assertEqual(200, lesson.status_code, lesson.text)
        self.assertEqual(["ABSENT", "ABSENT"], [r["online_status"] for r in lesson.json()["rows"]])
        self.assertEqual(1, mini.change_student.await_count)
        self.assertEqual(1, self.conn.execute("SELECT COUNT(*) FROM smart_attendance_sync_operations").fetchone()[0])
        self.assertEqual(job, self.job("push", student_id=2))
        self.assertEqual(409, self.submit("pull", student_id=2).status_code)

    def test_scope_authorization_and_failed_school_alignment(self):
        self.assertEqual(404, self.submit("refresh", session_id=99).status_code)
        self.assertEqual(404, self.submit("refresh", student_id=99).status_code)
        job = self.job("refresh", session_id=21)
        self.user = {"role": "teacher", "id": 8}
        self.assertEqual(403, self.client.get(f"{self.url}/{job}").status_code)
        self.assertEqual(403, self.submit("refresh", session_id=21).status_code)
        self.user = {"role": "teacher", "id": 7}
        self.access = None
        failed = self.step(job)
        self.assertEqual("failed", failed["state"])
        self.assertEqual("alignment_required", failed["problems"][0]["state"])
        self.assertEqual(0, self.conn.execute("SELECT COUNT(*) FROM login_attendance_rounds").fetchone()[0])

    def test_semester_refresh_resumes_at_next_lesson_after_partial_source_failure(self):
        self.conn.execute("""INSERT INTO class_offering_sessions(id,class_offering_id,order_index,title,session_date,
            weekday,week_index,academic_section_text,academic_course_code)
            VALUES(22,10,2,'Second','2026-11-09',0,11,'4-5','E1')""")
        self.conn.commit()
        mini.list_schedules.return_value["items"].append({"id": "second", "courseCode": "E1", "sections": "4-5",
                                                         "xqj": 1, "weeks": [11]})
        job = self.job("refresh")
        first = self.step(job)
        self.assertEqual(("running", 1, 2, 22), (first["state"], first["done"], first["total"], first["current_session_id"]))
        mini.read_slot.side_effect = TimeoutError()
        final = self.step(job)
        self.assertEqual(("partial", 2, 22), (final["state"], final["done"], final["problems"][0]["session_id"]))
        self.assertEqual([21], [r[0] for r in self.conn.execute("SELECT session_id FROM smart_classroom_checkin_sessions")])
        mini.change_student.assert_not_awaited()

    def test_verified_empty_slot_removes_superseded_cache_without_changing_local(self):
        self.seed_round()
        self.assertEqual("completed", self.step(self.job("refresh", session_id=21))["state"])
        self.conn.execute("UPDATE attendance_comparison_schedule SET next_check_ms=123456789 WHERE session_id=21")
        self.conn.commit()
        self.record = None
        self.assertEqual("completed", self.step(self.job("refresh", "second-key", session_id=21))["state"])
        self.assertEqual("matched", self.conn.execute("SELECT match_status FROM smart_classroom_checkin_sessions").fetchone()[0])
        self.assertEqual((123456789, None), tuple(self.conn.execute(
            "SELECT next_check_ms,observed_checkin_id FROM attendance_comparison_schedule WHERE session_id=21").fetchone()))
        self.assertIsNone(self.read_person(1)["online_status"])
        self.assertEqual(["PRESENT", "ABSENT"], [r[0] for r in self.conn.execute(
            "SELECT status FROM login_attendance_records ORDER BY student_id")])

    def test_running_school_absence_does_not_replace_confirmed_local_attendance(self):
        self.seed_round()
        self.record["isStop"] = False
        result = self.step(self.job("pull", student_id=1, session_id=21))
        self.assertEqual("partial", result["state"])
        self.assertEqual(("PRESENT", 1), tuple(self.conn.execute(
            "SELECT status,manual_confirmed FROM login_attendance_records WHERE student_id=1").fetchone()))
        mini.change_student.assert_not_awaited()

    def test_lost_school_acknowledgement_is_read_back_before_a_new_push(self):
        self.seed_round()
        job = self.job("push", session_id=21, student_id=1)
        self.assertEqual("running", self.step(job)["state"])

        def accepted_without_reply(_client, _checkin, number, desired):
            self.remote[number] = desired
            raise TimeoutError()

        mini.change_student.side_effect = accepted_without_reply
        self.assertEqual("outcome_unknown", asyncio.run(auto.process_auto_sync(7, 31))["state"])
        result = self.step(job)
        self.assertEqual("outcome_unknown", result["problems"][0]["state"])
        replay = self.step(self.job("push", "recover-key", session_id=21, student_id=1))
        self.assertEqual("completed", replay["state"], replay)
        self.assertEqual(1, mini.change_student.await_count)

    def test_person_pull_without_register_never_confirms_other_students(self):
        result = self.step(self.job("pull", session_id=21, student_id=2))
        self.assertEqual("completed", result["state"], result)
        other, target = self.read_person(1), self.read_person(2)
        self.assertEqual(("PRESENT", "PRESENT"), (target["local_status"], target["online_status"]))
        self.assertEqual(("PENDING", "ABSENT"), (other["local_status"], other["online_status"]))
        self.assertEqual(("PENDING", 0, None), tuple(self.conn.execute("""SELECT status,manual_confirmed,decided_at_ms
            FROM login_attendance_records WHERE student_id=1""").fetchone()))
        self.assertFalse(self.conn.execute("SELECT 1 FROM login_attendance_records WHERE student_id=1 AND school_decision_json<>'' AND school_decision_json<>'{}'").fetchone())
        mini.change_student.assert_not_awaited()

    def test_first_person_pull_preserves_classmate_leave_without_scheduling_school_writes(self):
        self.conn.execute("""INSERT INTO attendance_leaves(actor_role,actor_id,request_key,fingerprint,student_id,
            student_name,student_number,class_name,leave_type,reason,starts_at_ms,ends_at_ms,
            scope_offering_id,scope_session_id,evidence_json,created_at_ms)
            VALUES('teacher',7,'leave-key','leave',1,'One','S1','Class','SICK_LEAVE','synthetic',?,?,10,21,'{}',1)""",
            (local.rules.to_ms("2026-11-09T00:00"), local.rules.to_ms("2026-11-10T00:00")))
        self.conn.commit()
        schedule = self.enterContext(patch.object(local, "schedule_published_decisions"))
        result = self.step(self.job("pull", session_id=21, student_id=2))
        self.assertEqual("completed", result["state"], result)
        self.assertEqual("SICK_LEAVE", self.read_person(1)["local_status"])
        self.assertEqual("PRESENT", self.read_person(2)["local_status"])
        schedule.assert_not_called()
        mini.change_student.assert_not_awaited()

    def test_person_restore_replaces_imported_value_using_local_evidence_while_offline(self):
        from classroom_app.db.schema_behavior_collection_health import ensure_behavior_collection_health_schema
        from classroom_app.db.schema_behavior_inbox import ensure_behavior_inbox_schema
        from classroom_app.services.login_attendance_access_service import record_access

        self.assertEqual("completed", self.step(self.job("pull", session_id=21, student_id=1))["state"])
        ensure_behavior_inbox_schema(self.conn, engine="sqlite")
        ensure_behavior_collection_health_schema(self.conn, engine="sqlite")
        record_access(self.conn, student_id=1, ip_address="10.1.1.8", source="authenticated_request",
                      class_offering_hint=10, action_kind="operation", observed_at_ms=local.rules.to_ms("2026-11-09T08:40"))
        self.conn.commit()
        self.access = None
        mini.read_slot.reset_mock()
        result = self.step(self.job("restore", "restore-key", session_id=21, student_id=1))
        self.assertEqual("completed", result["state"], result)
        person = self.read_person(1)
        self.assertEqual(("PRESENT", "ABSENT", True), (person["local_status"], person["online_status"], person["different"]))
        self.assertEqual("PENDING", self.read_person(2)["local_status"])
        mini.read_slot.assert_not_awaited()
        mini.change_student.assert_not_awaited()

    def test_verified_new_school_roll_updates_empty_slot_pointer_and_comparison(self):
        template, self.record = self.record, None
        self.seed_round()

        def start(*args):
            self.record = {**template, "id": "created", "isStop": False}
            self.remote = {"S1": "UNCHECKED", "S2": "UNCHECKED"}
            return self.record

        self.enterContext(patch.object(mini, "read_history", AsyncMock(side_effect=lambda *_: [self.record.copy()] if self.record else [])))
        started = self.enterContext(patch.object(mini, "start_checkin", AsyncMock(side_effect=start)))
        self.enterContext(patch.object(mini, "stop_checkin", AsyncMock(side_effect=lambda *_: self.record.update(isStop=True))))
        location = {"latitude": 1.25, "longitude": 2.8, "captured_at_ms": int(time.time() * 1000)}
        job = self.job("push", session_id=21, location=location)
        self.assertEqual("running", self.step(job)["state"])
        self.assertIsNone(self.read_person(1)["online_status"])
        self.assertEqual("confirmed", asyncio.run(auto.process_auto_sync(7, 31))["state"])
        self.assertEqual("completed", self.step(job)["state"])
        self.assertEqual("created", self.conn.execute("SELECT observed_checkin_id FROM attendance_comparison_schedule").fetchone()[0])
        self.assertEqual("PRESENT", self.read_person(1)["online_status"])
        started.assert_awaited_once()
