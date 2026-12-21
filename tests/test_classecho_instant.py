"""End-to-end instant classrooms on an isolated, complete LanShare schema."""

import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from classroom_app.database import get_db_connection
from classroom_app.routers import classecho
from classroom_app.services import classecho_identity as auth
from classroom_app.time_utils import local_now
from sqlite_database_fixture import isolated_sqlite_database
from tools.classecho_lab.phase_b_fixture import device


def command(row=None):
    version = {k: row[k] for k in ("epoch", "version")} if row else {}
    return {"command_id": uuid4().hex, "deadline": auth.now() + 90, **version}


class InstantCase(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, CLASSECHO_ENABLED="1", CLASSECHO_INSTANT="1",
                                     CLASSECHO_EVIDENCE="1", CLASSECHO_COMPACT="1"))
        self.enterContext(patch("classroom_app.services.assignment_student_window_service._SCHEMA_READY", False))
        self.enterContext(isolated_sqlite_database())
        with get_db_connection() as c:
            c.execute("""INSERT INTO teachers(id,name,email,hashed_password) VALUES
                       (101,'甲','teacher-a@example.invalid','fake'),(102,'乙','teacher-b@example.invalid','fake')""")
            c.execute("INSERT INTO classes(id,name,created_by_teacher_id) VALUES(901,'开会',102)")
            c.execute("""INSERT INTO students(id,name,class_id,student_id_number,hashed_password)
                         VALUES(101,'学员',901,'fake101','fake')""")
            self.t = device(c, actor=101)
            self.other = device(c, actor=102)
            self.public = device(c, actor=101, public=True)
            self.s = device(c, role="student", actor=101)
        app = FastAPI()
        app.include_router(classecho.router)
        self.http = self.enterContext(TestClient(app))

    def api(self, path, actor=None, body=None, status=200):
        token = actor["token"] if isinstance(actor, dict) else actor or ""
        response = self.http.request("GET" if body is None else "POST", "/api/classecho/v1" + path,
                                     headers={"Authorization": "Bearer " + token}, json=body)
        if status is None:
            return response
        self.assertEqual(response.status_code, status, (path, response.text[:200]))
        return response.json()

    def start(self, actor=None, title="研讨会"):
        return self.api("/instant/create", actor or self.t, {**command(), "title": title})

    def end(self, r, actor=None):
        return self.api("/runs/" + r["run_id"] + "/end", actor or self.t, command(r))


class InstantFlow(InstantCase):
    def test_private_native_lifecycle(self):
        self.assertEqual(self.api("/capabilities")["instant"], 1)
        r = self.start()
        self.assertTrue(r["is_host"] and r["host_valid"] and r["instant"])
        self.assertEqual(r["status"], "live")
        url = "/runs/" + r["run_id"]
        for suffix in ("", "?compact=true"):
            state = self.api(url + suffix, self.t)
            self.assertTrue(state["instant"])
            self.assertEqual(state["title"], r["title"])
        day = "/lessons?day=" + local_now().date().isoformat()
        row, = self.api(day, self.t)["items"]
        self.assertTrue(row["instant"])
        self.assertEqual(row["title"], "研讨会")
        self.assertEqual(self.api("/instant", self.other)["items"], [])
        self.api("/instant", self.s, status=403)
        with get_db_connection() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM students").fetchone()[0], 1)
            self.assertFalse(c.execute("SELECT 1 FROM course_lessons WHERE course_id=?", (r["course_id"],)).fetchone())
            room = c.execute("""SELECT o.*,l.schedule_source AS source,g.scope_level AS g_scope,
                                      t.scope_level AS t_scope,l.course_lesson_id,l.is_non_periodic
                                   FROM class_offerings o JOIN classes g ON g.id=o.class_id
                                   JOIN courses t ON t.id=o.course_id
                                   JOIN class_offering_sessions l ON l.class_offering_id=o.id
                                   WHERE o.id=? AND l.id=?""", (r["offering"], r["lesson"])).fetchone()
            self.assertEqual((room["g_scope"], room["t_scope"]), ("private", "private"))
            self.assertEqual((room["semester_id"], room["course_lesson_id"], room["is_non_periodic"]), (None, None, 1))
            self.assertEqual(room["source"], "classecho_instant")
            self.assertEqual(room["teacher_id"], 101)
        ended = self.end(r)
        self.assertFalse(self.api(day, self.t)["items"])
        self.api("/classroom-runs", self.t, {**command(), "offering": r["offering"], "lesson": r["lesson"]}, 409)
        self.api(url, self.t, status=410)
        again = self.start(title="")
        self.assertEqual(again["offering"], r["offering"])
        self.assertNotEqual(again["lesson"], r["lesson"])
        self.assertTrue(again["title"].startswith("临时课堂"))
        self.assertEqual([i["status"] for i in self.api("/instant", self.t)["items"]], ["live", "ended"])
        path = "/instant/" + r["run_id"] + "/delete"
        self.api(path, self.other, {**command(ended), "confirmed": True}, 404)
        self.api(path, self.t, {**command(ended), "confirmed": False}, 400)
        self.api(path, self.t, {**command(r), "confirmed": True}, 409)
        body = {**command(ended), "confirmed": True}
        self.assertTrue(self.api(path, self.t, body)["deleted"])
        self.assertTrue(self.api(path, self.t, body)["deleted"])
        self.assertTrue(self.api("/runs/" + again["run_id"], self.t)["instant"])
        self.api("/instant/" + again["run_id"] + "/delete", self.t, {**command(again), "confirmed": True})
        self.assertEqual(self.api("/instant", self.t)["items"], [])
        with get_db_connection() as c:
            for table, field, value in (("class_offering_sessions", "class_offering_id", r["offering"]),
                                        ("class_offerings", "id", r["offering"]),
                                        ("class_offering_class_links", "offering_id", r["offering"]),
                                        ("classes", "id", room["class_id"]), ("courses", "id", r["course_id"])):
                self.assertIsNone(c.execute(f"SELECT 1 FROM {table} WHERE {field}=?", (value,)).fetchone(), table)
            self.assertFalse(c.execute("SELECT 1 FROM ce_instant_runs WHERE title<>''").fetchone())
            self.assertFalse(c.execute("PRAGMA foreign_key_check").fetchall())

    def test_duplicate_requests_public_recovery_and_expired_device(self):
        body = {**command(), "title": "跨设备"}
        first = self.api("/instant/create", self.public, body)
        self.assertEqual(self.api("/instant/create", self.public, body)["run_id"], first["run_id"])
        # A lost response may be retried on a second device. It does not silently seize hosting.
        with ThreadPoolExecutor(6) as pool:
            replies = list(pool.map(lambda i: self.api("/instant/create", self.t,
                                body if i % 2 else command(), status=None), range(6)))
        self.assertEqual([x.status_code for x in replies], [409, 200, 409, 200, 409, 200])
        for reply in replies[1::2]:
            self.assertEqual(reply.json()["run_id"], first["run_id"])
            self.assertFalse(reply.json()["is_host"])
        self.api("/instant/create", self.t, {**body, "title": "改名"}, 409)
        url = "/runs/" + first["run_id"]
        self.api(url + "/recover", self.t, command(first), 403)
        self.api(url + "/join", self.t, command(first))
        takeover = command(first)
        paused = self.api(url + "/recover", self.t, takeover)
        self.assertEqual(self.api(url + "/recover", self.t, takeover), paused)
        self.assertEqual(paused["status"], "paused")
        self.api(url, self.public, status=401)
        self.assertTrue(self.api(url, self.t)["is_host"])
        self.end(self.api(url + "/resume", self.t, command(paused)))
        with get_db_connection() as c:
            fresh = device(c, actor=101, public=True)
        self.assertEqual(self.api("/instant", fresh)["items"][0]["run_id"], first["run_id"])
        second = self.start(fresh)
        bound, = self.api("/instant", fresh)["items"]
        self.assertEqual(bound["run_id"], second["run_id"])
        self.api("/instant/create", fresh, body, 403)
        path = "/instant/" + second["run_id"] + "/delete"
        deletion = {**command(second), "confirmed": True}
        self.api(path, fresh, deletion)
        self.api("/instant", fresh, status=401)
        self.assertTrue(self.api(path, fresh, deletion)["deleted"])
        self.api(path, fresh, {**command(second), "confirmed": True}, 410)
        self.assertEqual(len(self.api("/instant", self.t)["items"]), 1)

    def test_fail_closed_and_rollback(self):
        self.api("/instant/create", self.s, command(), 403)
        self.api("/instant/create", self.t, {**command(), "course_id": 1}, 422)
        self.api("/instant/create", self.t, {**command(), "deadline": auth.now()-1}, 409)
        for value in ("a\nb", "b"*101, "a\u202eb"):
            self.api("/instant/create", self.t, {**command(), "title": value}, 422)
        for flag in ("CLASSECHO_EVIDENCE", "CLASSECHO_INSTANT"):
            with patch.dict(os.environ, {flag: "0"}):
                self.assertNotIn("instant", self.api("/capabilities"))
                self.api("/instant/create", self.t, command(), 403)
        with patch("classroom_app.services.classecho_runs._event", side_effect=RuntimeError("lost event")):
            with self.assertRaisesRegex(RuntimeError, "lost event"):
                self.start()
        with get_db_connection() as c:
            for table in ("ce_runs", "ce_instant_runs", "ce_participants", "ce_members",
                          "class_offerings", "class_offering_sessions", "class_offering_class_links", "courses"):
                self.assertIsNone(c.execute(f"SELECT 1 FROM {table}").fetchone(), table)
            self.assertFalse(c.execute("SELECT 1 FROM classes WHERE id<>901").fetchone())
        key = command()
        r = self.api("/instant/create", self.public, key)
        ended = self.end(r, self.public)
        path = "/instant/" + r["run_id"] + "/delete"
        body = {**command(ended), "confirmed": True}
        self.api(path, self.public, body, 401)
        self.api(path, self.t, body)
        self.api("/instant/create", self.t, key, 410)
        self.assertFalse(self.api("/instant", self.t)["items"])

    def test_history_paging_expiry_and_protection_of_adopted_content(self):
        # Keep synthetic history out of the current minute's creation budget.
        stamp = auth.now() - 600
        ids = []
        for i in range(21):
            with patch.object(auth, "now", return_value=stamp+i*7):
                r = self.start(title=f"第{i+1}次")
                ids.append(r["run_id"])
                if i != 20:
                    self.end(r)
        page = self.api("/instant", self.t)
        self.assertTrue(page["has_more"])
        self.assertEqual([x["run_id"] for x in page["items"]], ids[::-1][:20])
        self.assertEqual([x["run_id"] for x in self.api("/instant?page=1", self.t)["items"]], ids[:1])
        self.api("/instant?page=-1", self.t, status=422)
        with get_db_connection() as c:
            c.execute("UPDATE ce_runs SET expires=1 WHERE run_id=?", (r["run_id"],))
        self.assertEqual(self.api("/instant", self.t)["items"][0]["status"], "ended")
        live = self.start()
        with get_db_connection() as c:
            c.execute("""UPDATE students SET class_id=(SELECT class_id FROM class_offerings WHERE id=?)
                         WHERE id=101""", (live["offering"],))
        self.api("/runs/" + live["run_id"] + "/join", self.s, command(live), 403)
        self.assertEqual(self.api("/lessons?day=" + local_now().date().isoformat(), self.s)["items"], [])
        self.api("/instant/" + live["run_id"] + "/delete", self.t, {**command(live), "confirmed": True}, 409)
        self.assertEqual(self.api("/runs/" + live["run_id"], self.t)["status"], "live")
        self.end(live)
        self.assertNotEqual(self.start()["offering"], live["offering"])

    def test_regular_rooms_keep_capacity_privileges_and_data(self):
        day = local_now().date()
        with get_db_connection() as c:
            c.execute("INSERT INTO courses(id,name,created_by_teacher_id) VALUES(903,'临时课堂',101)")
            c.execute("""INSERT INTO class_offerings(id,teacher_id,class_id,course_id,semester)
                         VALUES(904,101,901,903,'临时课堂')""")
            c.executemany("""INSERT INTO class_offering_sessions(id,class_offering_id,order_index,title,session_date,weekday)
                             VALUES(?,904,?,'常规课',?,?)""",
                          [(i+1000, i+1, day.isoformat(), day.weekday()) for i in range(150)])
        path = "/lessons?day=" + day.isoformat()
        normal = self.api(path, self.t)["items"]
        self.assertEqual(len(normal), 150)
        r = self.start()
        self.assertNotEqual(r["offering"], 904)
        self.assertEqual(self.api(path, self.t)["items"][1:], normal)
        regular = self.api("/classroom-runs", self.t, {**command(), "offering": 904, "lesson": 1000})
        url = "/runs/" + regular["run_id"]
        self.assertNotIn("instant", self.api(url, self.t))
        self.api(url+"/join", self.public, command(regular))
        self.api(url+"/recover", self.public, command(regular), 409)
        self.api("/instant/" + regular["run_id"] + "/delete", self.t, {**command(regular), "confirmed": True}, 404)
        self.api("/instant/" + r["run_id"] + "/delete", self.t, {**command(r), "confirmed": True})
        self.assertEqual(self.api(url, self.t)["status"], "live")
        self.end(regular)
        self.assertEqual(self.api(path, self.t)["items"], normal)

    def test_attendance_exclusion_and_audit_retention(self):
        from classroom_app.services import login_attendance_jobs as jobs

        r = self.start()
        with patch.object(jobs, "enabled", return_value=True):
            self.assertEqual(jobs.handle_comparison_scan({}), {"completed": [], "retry_pending": []})
        with get_db_connection() as c:
            c.execute("""INSERT INTO classroom_behavior_events
                         (class_offering_id,user_pk,user_role,action_type,summary_text)
                         VALUES(?,101,'teacher','page_click','教学审计')""", (r["offering"],))
        self.api("/instant/" + r["run_id"] + "/delete", self.t, {**command(r), "confirmed": True})
        with get_db_connection() as c:
            self.assertFalse(c.execute("SELECT 1 FROM class_offering_sessions WHERE id=?", (r["lesson"],)).fetchone())
            self.assertTrue(c.execute("SELECT 1 FROM class_offerings WHERE id=?", (r["offering"],)).fetchone())
            self.assertEqual(c.execute("SELECT summary_text FROM classroom_behavior_events WHERE class_offering_id=?",
                                       (r["offering"],)).fetchone()[0], "教学审计")
            self.assertFalse(c.execute("PRAGMA foreign_key_check").fetchall())
        self.assertEqual(self.start()["offering"], r["offering"])
