"""One uploaded or teacher-entered leave through recognition, local decisions, queue and future seeding."""
from contextlib import contextmanager
import io
import json
from unittest import TestCase
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi import HTTPException
from PIL import Image

from classroom_app.routers import attendance_leave as api
from classroom_app.services import attendance_leave_recognition as vision
from classroom_app.services import login_attendance_service as local
import test_login_attendance_router as fixture


def evidence(**changes):
    return {"single_request": True, "certain": True, "approved": True, "name": "Measured",
            "student_number": "S1", "class_name": "Primary", "leave_type": "SICK_LEAVE", "reason": "就医",
            "start_at": "2026-11-08T08:00", "end_at": "2026-11-08T12:00", "missing_fields": [], **changes}


class RecognitionTests(TestCase):
    def test_incomplete_unreadable_mixed_and_unapproved_require_supplement(self):
        for change, field in [({"class_name": ""}, "班级"), ({"missing_fields": ["reason"]}, "事由"),
                              ({"approved": False}, "审批通过记录"), ({"student_number": ""}, "学号"),
                              ({"certain": False}, None), ({"single_request": False}, None),
                              ({"start_at": "2026-11-08"}, "开始时间"), ({"end_at":"2026-11-07T20:00"}, "结束时间")]:
            with self.subTest(change=change), self.assertRaises(HTTPException) as caught:
                vision.normalize(evidence(**change), "student")
            self.assertEqual(422, caught.exception.status_code)
            if field:
                self.assertIn(field, caught.exception.detail["missing_fields"])

    def test_untrusted_files_and_teacher_resolution_contract(self):
        with self.assertRaises(HTTPException):
            vision.prepare_image(b"not an image")
        teacher = vision.normalize(evidence(student_number="", class_name="", lesson_number=1,
                                            start_at="", end_at=""), "teacher")
        self.assertNotIn("start_at_ms", teacher)
        self.assertEqual(1, teacher["lesson_number"])


class LeaveRouteTests(TestCase):
    create = fixture.AttendanceRouterTests.create

    @contextmanager
    def database(self):
        with self.conn:
            yield self.conn

    def setUp(self):
        fixture.AttendanceRouterTests.setUp(self)
        self.client.app.include_router(api.router)
        self.client.app.dependency_overrides[api.get_current_user] = lambda: self.identity
        self.enterContext(patch.object(api, "get_db_connection", self.database))
        self.conn.execute("ALTER TABLE teachers ADD COLUMN is_active INTEGER DEFAULT 1")
        self.conn.execute("UPDATE class_offering_sessions SET order_index=2 WHERE id=22")
        self.conn.commit()
        blob = io.BytesIO()
        Image.new("RGB", (12, 12), color="white").save(blob, format="PNG")
        self.png = blob.getvalue()

    def send(self, *, key=None, files=True, **fields):
        parts = [("request_key", (None, key or str(uuid4())))] + [(k,(None,v)) for k,v in fields.items()]
        if files:
            parts.extend([("files", ("proof.png", self.png, "image/png"))] * 2)
        return self.client.post("/api/attendance/leave", files=parts, headers=self.headers)

    def test_student_multiphoto_published_active_future_dedup_and_outbox(self):
        self.conn.execute("""INSERT INTO class_offering_sessions(id,class_offering_id,title,session_date,academic_time_text,order_index)
            VALUES (23,10,'Future','2026-11-08','11:10-11:50',3),(24,10,'At end','2026-11-08','12:00-12:30',4),
                   (25,10,'Cancelled','2026-11-08','10:00-10:30',5),(26,10,'Unknown','2026-11-08','',6)""")
        self.conn.execute("UPDATE class_offering_sessions SET schedule_status='cancelled' WHERE id=25")
        self.conn.commit()
        first = self.create()
        self.conn.execute("UPDATE login_attendance_rounds SET state='published' WHERE id=?", (first['id'],))
        second = local.create_round(self.conn, 10, 22, self.user, {"request_key": "second-round-key", "duration_minutes":90})
        self.conn.commit()
        mock = self.enterContext(patch.object(vision, "recognize", new_callable=AsyncMock,
                                               return_value=vision.normalize(evidence(), "student")))
        key = str(uuid4())
        response = self.send(key=key)
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        result = response.json()
        self.assertEqual((3,1,1,1,1), tuple(result[k] for k in ("matched_sessions","published_sessions","active_sessions",
                                                                 "scheduled_sessions","unresolved_sessions")))
        self.assertEqual(2, len(mock.await_args.args[2]))
        self.assertEqual(240, result["duration_minutes"])
        self.assertEqual(result, self.send(key=key).json())
        mock.assert_awaited_once()
        self.assertEqual(2, self.conn.execute("""SELECT count(*) FROM login_attendance_records WHERE student_id=1
            AND status='SICK_LEAVE' AND manual_confirmed=1 AND reason<>'就医'""").fetchone()[0])
        jobs = self.conn.execute("SELECT payload_json FROM scheduled_tasks WHERE task_kind='attendance_school_dispatch'").fetchall()
        self.assertIn([1], [json.loads(r[0]).get("student_ids") for r in jobs])
        self.assertEqual("running", local.load_round(self.conn, second["id"])["state"])
        future = local.create_round(self.conn, 10, 23, self.user, {"request_key": "future-round-key", "duration_minutes":90})
        self.assertEqual("SICK_LEAVE", next(s for s in future["records"] if s["student_id"] == 1)["status"])
        self.assertEqual(1, self.conn.execute("SELECT count(*) FROM attendance_leaves").fetchone()[0])

    def test_teacher_text_uses_verified_roster_and_exact_course_session(self):
        self.identity = self.user
        raw = evidence(student_number="", class_name="", start_at="", end_at="", lesson_number=2)
        self.enterContext(patch.object(vision, "recognize", new_callable=AsyncMock,
                                       return_value=vision.normalize(raw, "teacher")))
        response = self.send(files=False, description="请登记本班第二课次病假", offering_id="10")
        self.assertEqual(200, response.status_code, response.text)
        receipt = response.json()
        self.assertEqual(("S1","Primary",1,90), tuple(receipt[k] for k in
                                                      ("student_number","class_name","matched_sessions","duration_minutes")))
        self.conn.execute("UPDATE class_offerings SET teacher_id=8 WHERE id=10")
        self.conn.commit()
        self.assertEqual(403, self.send(files=False, description="请假", offering_id="10").status_code)

    def test_teacher_can_name_a_day_and_period_and_ambiguous_days_do_not_apply(self):
        self.identity = self.user
        raw = evidence(student_number="", start_at="", end_at="", session_date="2026-11-08")
        parse = self.enterContext(patch.object(vision, "recognize", new_callable=AsyncMock,
                                               return_value=vision.normalize(raw, "teacher")))
        result = self.send(files=False, description="当天的课请假", offering_id="10")
        self.assertEqual(422, result.status_code)
        parse.return_value = vision.normalize({**raw, "section_numbers":[2,3]}, "teacher")
        result = self.send(files=False, description="当天第2、3节请假", offering_id="10")
        self.assertEqual(200, result.status_code, result.text)
        self.assertEqual("2026-11-08T08:30:00+08:00", result.json()["start_at"])

    def test_settlement_snapshot_and_duplicate_submission_preserve_the_latest_decision(self):
        rnd = self.create()
        computed = local.compute_evaluation(local.collect_evaluation(self.conn, local.load_round(self.conn,rnd["id"]),
                                                                      timestamp=rnd["settle_at_ms"]))
        mock = self.enterContext(patch.object(vision, "recognize", new_callable=AsyncMock,
                                               return_value=vision.normalize(evidence(), "student")))
        self.assertEqual(200,self.send().status_code)
        local.apply_evaluation(self.conn, local.load_round(self.conn,rnd["id"],lock=True), computed)
        record = self.conn.execute("SELECT * FROM login_attendance_records WHERE round_id=? AND student_id=1",(rnd["id"],)).fetchone()
        self.assertEqual("SICK_LEAVE",record["status"])
        local.change_records(self.conn, rnd["id"], self.user, {"records":[{"student_id":1,"status":"PRESENT",
            "revision":record["revision"]}], "reason":"Returned to class"}, include_round=False)
        self.conn.commit()
        result = self.send()
        self.assertTrue(result.json()["already_registered"])
        mock.assert_awaited_once()
        self.assertEqual("PRESENT",self.conn.execute("SELECT status FROM login_attendance_records WHERE id=?",(record["id"],)).fetchone()[0])

    def test_student_identity_mismatch_bad_files_and_key_conflict_never_write(self):
        mock = self.enterContext(patch.object(vision, "recognize", new_callable=AsyncMock,
                        return_value=vision.normalize(evidence(name="Other"), "student")))
        self.assertEqual(422,self.send().status_code)
        mock.return_value=vision.normalize(evidence(), "student")
        key = str(uuid4())
        self.assertEqual(200, self.send(key=key).status_code)
        self.png = b"synthetic nonimage"
        self.assertEqual(409, self.send(key=key).status_code)
        self.assertEqual(422, self.send().status_code)
        self.assertEqual(422, self.send(files=False).status_code)
        self.assertEqual(1, self.conn.execute("SELECT count(*) FROM attendance_leaves").fetchone()[0])

    def test_scoped_teacher_duplicate_names_need_disambiguation(self):
        self.identity=self.user
        self.conn.execute("UPDATE students SET name='Measured' WHERE id=3")
        self.conn.commit()
        raw = evidence(student_number="", class_name="", start_at="", end_at="", lesson_number=1)
        self.enterContext(patch.object(vision, "recognize", new_callable=AsyncMock, return_value=vision.normalize(raw,"teacher")))
        result=self.send(files=False, description="登记病假",offering_id="10")
        self.assertEqual(422,result.status_code)
        self.assertEqual("leave_identity_unmatched", result.json()["detail"]["code"])
        self.assertEqual(0,self.conn.execute("SELECT count(*) FROM attendance_leaves").fetchone()[0])
