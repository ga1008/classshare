"""Term, lesson and student comparisons share the same two independent columns."""
from unittest import TestCase
import json

from classroom_app.services import attendance_comparison_local, login_attendance_service as local
from classroom_app.services.login_attendance_access_service import record_access
import test_login_attendance_calendar as fixture


class AttendanceComparisonViewTests(TestCase):
    database = fixture.TeacherCalendarTests.database
    create = fixture.TeacherCalendarTests.create
    smart = fixture.TeacherCalendarTests.smart
    confirmed_pdf = fixture.TeacherCalendarTests.confirmed_pdf
    get = fixture.TeacherCalendarTests.get

    def setUp(self):
        fixture.TeacherCalendarTests.setUp(self)
        self.path = self.base + "/comparison"

    def test_unopened_session_is_visible_with_only_its_own_online_records(self):
        self.smart(students=((1, "CHECKED"), (2, "UNCHECKED")))
        self.confirmed_pdf(((3, "CHECKED"),))
        rows = {r["student_id"]: r for r in self.get("/sessions/21")["rows"]}
        self.assertEqual((None, "PRESENT", True), tuple(rows[1][k] for k in ("local_status", "online_status", "different")))
        self.assertIsNone(rows[3]["online_status"])
        self.assertFalse(rows[3]["different"])

        self.assertEqual(0, self.conn.execute("SELECT count(*) FROM login_attendance_rounds").fetchone()[0])
        class_view = self.get()
        self.assertEqual(3, class_view["session_count"])
        self.assertEqual({"PRESENT": 1}, next(p for p in class_view["students"] if p["student_id"] == 1)["online"])
        personal = self.get("/students/1")["rows"]
        self.assertEqual({21, 22, 25}, {r["session_id"] for r in personal})
        self.assertTrue(all(r["student_id"] == 1 for r in personal))
        self.assertFalse(self.get("/sessions/26")["can_edit"])
        self.assertEqual(404, self.client.get(self.path + "/sessions/23").status_code)
        self.assertEqual(404, self.client.get(self.path + "/students/9999").status_code)

    def test_decision_basis_is_private_and_scoped_to_one_person_in_one_slot(self):
        read = "/sessions/21/students/1/basis"
        self.identity = self.user
        empty = self.get(read)
        self.assertIsNone(empty["observations"])
        self.assertEqual(("pending","no_verified_record"), (empty["source"],empty["school"]["state"]))
        self.assertEqual(404, self.client.get(self.path + "/sessions/23/students/1/basis").status_code)
        self.assertEqual(404, self.client.get(self.path + "/sessions/21/students/9999/basis").status_code)
        self.identity = {"id":99,"role":"teacher"}
        self.assertEqual(403, self.client.get(self.path + read).status_code)
        self.identity = {"id":2,"role":"student"}
        self.assertEqual(403, self.client.get(self.path + read).status_code)
        self.identity = {"id":1,"role":"student"}
        self.assertEqual(empty, self.get(read))

        window = local.rules.resolve_session_window(local._session(self.conn,10,21))
        self.mock_now.return_value = window["ends_at_ms"] + 1
        rid = attendance_comparison_local.refresh_local(self.conn,10,21,self.user)["round_id"]
        self.smart(students=((2,"SICK_LEAVE"), (1,"CHECKED")))
        evidence = {"comparison":True, "mode":"strict", "window":window, "uncertainty":"network_unknown",
                    "network":"SENSITIVE-1", "review_reference":"SENSITIVE-2",
                    "observations":{"operation_count":2,"network_state":"unknown","login_count":0,
                                    "operation_sources":["classroom_question","material_reading","material_check","SENSITIVE-3"],
                                    "material_entry_count":1, "first_material_entry_ms":window["starts_at_ms"]+1000,
                                    "raw_ip":"SENSITIVE-4", "document_ids":["SENSITIVE-5"]}}
        self.conn.execute("UPDATE login_attendance_records SET status='PENDING',evidence_json=? WHERE round_id=? AND student_id=1",
                          (json.dumps(evidence),rid))
        self.conn.commit()
        detail = self.get(read)
        self.assertEqual(("normal","strict","network_unknown",window["starts_at_ms"],window["ends_at_ms"]),
                         tuple(detail[k] for k in ("mode","applied_mode","uncertainty","starts_at_ms","ends_at_ms")))
        self.assertEqual({"operation_count":2,"network_state":"unknown","login_count":0,
                          "material_entry_count":1,"first_material_entry_ms":window["starts_at_ms"]+1000,
                          "operation_sources":["classroom_question","material_check","material_reading"]}, detail["observations"])
        self.assertEqual(("cached","PRESENT"), (detail["school"]["state"],detail["school"]["status"]))
        self.assertEqual("mode_requires_local_evidence",detail["school_comparison"])
        self.assertNotIn("SENSITIVE",str(detail))
        self.assertTrue(self.client.get(self.base+"/sessions/21/me").json()["basis_available"])
        self.conn.execute("UPDATE login_attendance_records SET status='SICK_LEAVE',evidence_json=? WHERE round_id=? AND student_id=1",
                          (json.dumps({**evidence,"review_source":"school_leave","review_school_evidence":"archive",
                                       "review_school_status":"SICK_LEAVE"}),rid))
        self.conn.commit()
        leave = self.get(read)
        self.assertEqual(("school_leave","archive","SICK_LEAVE",None),tuple(leave[k] for k in ("source","school_proof","school_leave_status","leave")))
        self.conn.execute("UPDATE login_attendance_records SET manual_confirmed=1 WHERE round_id=? AND student_id=1", (rid,))
        self.conn.execute("UPDATE class_offering_sessions SET session_date=date(session_date,'+1 day') WHERE id=21")
        self.conn.commit()
        moved = self.get(read)
        self.assertEqual(("manual",None,None), (moved["source"],moved["observations"],moved["school_proof"]))

    def test_only_the_exact_verified_school_observation_explains_missing_local_entry(self):
        window = local.rules.resolve_session_window(local._session(self.conn,10,21))
        self.mock_now.return_value = window["ends_at_ms"] + 1
        rid = attendance_comparison_local.refresh_local(self.conn,10,21,self.user)["round_id"]
        self.smart(students=((1,"CHECKED"),))
        row = self.conn.execute("""SELECT s.id,c.synced_at FROM smart_classroom_checkin_students s
            JOIN smart_classroom_checkin_sessions c ON c.id=s.checkin_session_id WHERE s.student_id=1""").fetchone()
        saved = {"comparison":True,"mode":"normal","window":window,"uncertainty":"activity_missing",
                 "school_unpaired":{"reference":f"api:{row['id']}","synced_at":row["synced_at"]}}
        self.conn.execute("UPDATE login_attendance_records SET status='PENDING',evidence_json=? WHERE round_id=? AND student_id=1",
                          (json.dumps(saved),rid))
        self.conn.commit()
        read = "/sessions/21/students/1/basis"
        self.assertEqual("verified_missing_local_entry", self.get(read)["school_comparison"])
        self.conn.execute("UPDATE smart_classroom_checkin_sessions SET synced_at='2026-11-10T14:00:00'")
        self.conn.execute("UPDATE smart_classroom_checkin_students SET synced_at='2026-11-10T14:00:00'")
        self.conn.commit()
        self.assertEqual("not_established", self.get(read)["school_comparison"])
        self.conn.execute("UPDATE login_attendance_records SET status='PRESENT',manual_confirmed=1 WHERE round_id=?", (rid,))
        self.conn.commit()
        self.assertIsNone(self.get(read)["school_comparison"])

    def test_rescheduled_auto_evidence_hides_immediately_but_retains_manual_school_and_history(self):
        lesson = local._session(self.conn,10,21)
        old = local.rules.resolve_session_window(lesson)
        self.mock_now.return_value = old["ends_at_ms"] + 1
        rid = attendance_comparison_local.refresh_local(self.conn,10,21,self.user)["round_id"]
        self.conn.execute("UPDATE login_attendance_records SET status='PRESENT' WHERE round_id=?", (rid,))
        self.conn.execute("UPDATE login_attendance_records SET status='ABSENT',manual_confirmed=1 WHERE round_id=? AND student_id=2", (rid,))
        self.conn.execute("""UPDATE login_attendance_records SET school_decision_json='{"applied":true,"status":"CHECKED"}'
                          WHERE round_id=? AND student_id=3""", (rid,))
        self.conn.execute("UPDATE class_offering_sessions SET session_date=date(session_date,'+1 day') WHERE id=21")
        self.conn.commit()
        next_start = old["starts_at_ms"] + 86400000
        self.mock_now.return_value = next_start - 1
        people = {r["student_id"]:r for r in self.get("/sessions/21")["rows"]}
        self.assertIsNone(people[1]["local_status"])
        self.assertEqual(("ABSENT","PRESENT"),(people[2]["local_status"],people[3]["local_status"]))
        self.identity = {"id":1,"role":"student"}
        self.assertEqual("NOT_STARTED",self.client.get(self.base+"/sessions/21/me").json()["status"])
        self.assertNotIn(21,self.client.get(self.base+"/dashboard/visibility").json()["local_session_ids"])
        for sid, expected in ((2,"ABSENT"),(3,"PRESENT")):
            self.identity["id"] = sid
            verified = self.client.get(self.base+"/sessions/21/me").json()
            self.assertEqual((expected,False),(verified["status"],verified["can_appeal"]))
        self.identity["id"] = 1
        original = self.client.get(f"{self.base}/rounds/{rid}").json()
        self.assertEqual("PRESENT",next(r["status"] for r in original["records"] if r["student_id"]==1))
        self.mock_now.return_value = next_start
        person = next(r for r in self.get("/students/1")["rows"] if r["session_id"]==21)
        self.assertEqual(("PENDING","schedule_changed"),(person["local_status"],person["uncertainty"]))
        detail = self.client.get(self.base+"/sessions/21/me").json()
        self.assertEqual(("PENDING",False),(detail["status"],detail["can_appeal"]))
        stats = self.client.get(self.base+"/dashboard").json()
        item = next(r for r in stats["sessions"] if r["session_id"]==21)
        self.assertEqual(("PENDING",False),(item["status"],item["can_appeal"]))

    def test_confirmed_actual_window_drives_teacher_and_student_basis_and_leave(self):
        lesson = local._session(self.conn,10,21)
        planned = local.rules.resolve_session_window(lesson)
        self.mock_now.return_value = planned["ends_at_ms"] + 1
        rid = attendance_comparison_local.refresh_local(self.conn,10,21,self.user)["round_id"]
        start, end = planned["starts_at_ms"] - 7200000, planned["starts_at_ms"] - 3600000
        stamp = start + 60000
        record_access(self.conn, student_id=1, ip_address="", source="authenticated_request", class_offering_hint=10,
                      action_kind="operation", observed_at_ms=stamp)
        self.conn.execute("""INSERT INTO attendance_leaves(actor_role,actor_id,request_key,fingerprint,student_id,
            student_name,student_number,class_name,leave_type,reason,starts_at_ms,ends_at_ms,evidence_json,created_at_ms)
            VALUES ('teacher',7,'actual-leave','f',2,'Two','S2','Class','PERSONAL_LEAVE','private',?,?,'{}',?)""",
            (start,end,start))
        for source in ("teacher_confirmed", "server_actual"):
            with self.subTest(source=source):
                self.conn.execute("UPDATE login_attendance_rounds SET starts_at_ms=?,ends_at_ms=?,context_json=? WHERE id=?",
                                  (start,end,json.dumps({"time_source":source}),rid))
                attendance_comparison_local.refresh_local(self.conn,10,21,self.user,force=True)
                self.conn.commit()
                teacher_rows = {row["student_id"]:row for row in self.get("/sessions/21")["rows"]}
                self.assertEqual(("PRESENT","PERSONAL_LEAVE"),(teacher_rows[1]["local_status"],teacher_rows[2]["local_status"]))
                self.identity = self.user
                detail = self.get("/sessions/21/students/1/basis")
                self.assertEqual((start,end),(detail["starts_at_ms"],detail["ends_at_ms"]))
                self.assertEqual((1,stamp),(detail["observations"]["operation_count"],detail["observations"]["first_operation_ms"]))
                leave = self.get("/sessions/21/students/2/basis")
                self.assertEqual({"status":"PERSONAL_LEAVE","actor_role":"teacher"},leave["leave"])
                self.assertNotIn("private",str(leave))
                self.identity = {"id":1,"role":"student"}
                self.assertEqual(detail,self.get("/sessions/21/students/1/basis"))
                own = self.client.get(self.base+"/sessions/21/me").json()
                self.assertEqual(("PRESENT",True),(own["status"],own["basis_available"]))

    def test_manual_decision_and_latest_school_round_count_separately(self):
        self.mock_now.return_value -= 86400000
        rnd = self.create()
        self.smart(students=((1, "CHECKED"), (2, "UNCHECKED")), checkin="2026-11-08T08:00:00")
        self.smart(students=((1, "PERSONAL_LEAVE"),))
        self.conn.execute("UPDATE login_attendance_records SET status='PRESENT',manual_confirmed=1 "
                          "WHERE round_id=? AND student_id=1", (rnd['id'],))
        self.conn.commit()
        row = next(r for r in self.get("/students/1")["rows"] if r["session_id"] == 21)
        self.assertEqual(("PRESENT", "PERSONAL_LEAVE", True), (row["local_status"], row["online_status"], row["different"]))
        self.assertIsNone(next(r for r in self.get("/students/2")["rows"] if r["session_id"] == 21)["online_status"])
        stats = next(p for p in self.get()["students"] if p["student_id"] == 1)
        self.assertEqual(({"PRESENT": 1}, {"PERSONAL_LEAVE": 1}, 1), (stats["local"], stats["online"], stats["differences"]))
        self.user["id"] = 999
        self.assertEqual(403, self.client.get(self.path).status_code)

    def test_200_students_and_32_published_lessons_read_without_per_student_queries(self):
        fixture.TeacherCalendarTests.seed_large_term(self)
        reads = []
        self.conn.set_trace_callback(lambda stmt: reads.append(stmt) if stmt.lstrip().lower().startswith(("select", "with")) else None)
        try:
            result = self.get()
        finally:
            self.conn.set_trace_callback(None)
        self.assertLessEqual(len(reads), 20)
        self.assertEqual(200, len(result["students"]))
        self.assertEqual(35, result["session_count"])
        self.assertEqual(32, result["students"][0]["local"].get("PRESENT"))
        self.assertTrue(all(not p["online"] for p in result["students"]))

    def test_student_uses_teaching_sequence_and_ignores_cancelled_school_records(self):
        self.conn.execute("UPDATE class_offering_sessions SET order_index=CASE id WHEN 21 THEN 2 WHEN 22 THEN 1 ELSE 3 END")
        self.smart(session_id=26, students=((1, "UNCHECKED"),))
        self.conn.commit()
        rows = self.get("/students/1")["rows"]
        self.assertEqual([22, 21, 25], [row["session_id"] for row in rows])
        self.assertEqual([1, 2, 3], [row["order_index"] for row in rows])
        self.assertLess(rows[1]["starts_at_ms"], rows[1]["ends_at_ms"])
        self.assertEqual({}, next(p for p in self.get()["students"] if p["student_id"] == 1)["online"])

    def test_manual_http_edit_requires_the_slot_and_round_reviewed_by_the_teacher(self):
        lesson = self.get("/sessions/21")
        student = next(r for r in lesson["rows"] if r["student_id"] == 1)
        path = self.path + "/sessions/21/local"
        body = {"changes": [{"student_id": 1, "status": "ABSENT", "revision": 0}],
                "expected_round_id": None, "expected_slot_revision": student["slot_revision"]}
        self.assertEqual(422, self.client.patch(path, headers=self.headers, json={"changes": body["changes"]}).status_code)
        result = self.client.patch(path, headers=self.headers, json=body)
        self.assertEqual(200, result.status_code, result.text)
        self.assertEqual(409, self.client.patch(path, headers=self.headers, json=body).status_code)
        refreshed = next(r for r in self.get("/sessions/21")["rows"] if r["student_id"] == 1)
        self.assertEqual((result.json()["round_id"], "ABSENT", None),
                         (refreshed["round_id"], refreshed["local_status"], refreshed["online_status"]))
