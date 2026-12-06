"""Term, lesson and student comparisons share the same two independent columns."""
from unittest import TestCase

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
        self.assertEqual(4, class_view["session_count"])
        self.assertEqual({"PRESENT": 1}, next(p for p in class_view["students"] if p["student_id"] == 1)["online"])
        personal = self.get("/students/1")["rows"]
        self.assertEqual({21, 22, 25, 26}, {r["session_id"] for r in personal})
        self.assertTrue(all(r["student_id"] == 1 for r in personal))
        self.assertFalse(next(r["can_edit"] for r in personal if r["session_id"] == 26))
        self.assertEqual(404, self.client.get(self.path + "/sessions/23").status_code)
        self.assertEqual(404, self.client.get(self.path + "/students/9999").status_code)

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
        self.assertEqual(36, result["session_count"])
        self.assertEqual(32, result["students"][0]["local"].get("PRESENT"))
        self.assertTrue(all(not p["online"] for p in result["students"]))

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
