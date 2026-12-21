"""A29. Exercise the real interaction writer and the private host projection."""

import os
import unittest
from datetime import datetime
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from classroom_app.database import get_db_connection
from classroom_app.routers import classecho
from classroom_app.services import classecho_identity as auth
from classroom_app.services import classroom_interaction_service as live
from sqlite_database_fixture import isolated_sqlite_database
from tools.classecho_lab.phase_b_fixture import device, seed_activity
from tools.classecho_lab.resource_fixture import BASE, command, headers


TEACHER = {"id": 101, "role": "teacher", "name": "PRIVATE_TEACHER"}


def student(sid):
    return {"id": sid, "role": "student", "name": "PRIVATE_STUDENT"}


def create(c, title, kind="quiz"):
    return live.create_activity(c, 410, TEACHER, {
        "kind": kind, "title": title, "prompt": "PRIVATE_PROMPT",
        "options": [{"label": "PRIVATE_1"}, {"label": "PRIVATE_2", "is_correct": True}],
    })


def vote(c, quiz, sid, index):
    live.respond_to_activity(c, quiz["id"], student(sid), {
        "option_id": quiz["options"][index]["id"], "response_text": "PRIVATE_RESPONSE",
    })


class AssistantInsights(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, CLASSECHO_ENABLED="1", CLASSECHO_ASSISTANT="1", CLASSECHO_INSIGHTS="1",
                                     CLASSECHO_COMPANION_ROLES="teacher", CLASSECHO_COMPANION_OFFERINGS="410"))
        self.enterContext(isolated_sqlite_database())
        app = FastAPI()
        app.include_router(classecho.router)
        self.client = self.enterContext(TestClient(app))
        with get_db_connection() as c:
            seed_activity(c, "synthetic")
            self.teacher = device(c, "teacher", 101, public=True)
            self.other = device(c, "teacher", 101)
            self.student = device(c, "student", 501)
        result = self.post("classroom-runs", offering=410, lesson=510)
        self.path = "runs/" + result["run_id"]
        self.url = BASE + self.path + "/assistant/insights?"
        self.start = auth.now() - 60
        with get_db_connection() as c:
            c.execute("UPDATE ce_runs SET created=?", (self.start,))

    def post(self, path, who=None, **data):
        result = self.client.post(BASE + path, headers=headers((who or self.teacher)["token"]), json=command(**data))
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    def read(self, query="", status=200, *, who=None, frame="epoch=1&version=1"):
        result = self.client.get(self.url + frame + query, headers=headers((who or self.teacher)["token"]))
        self.assertEqual(result.status_code, status, result.text)
        self.assertNotIn("PRIVATE", result.text)
        if status == 200:
            self.assertEqual(result.headers["Cache-Control"], "no-store")
            data = result.json()
            self.assertEqual((data["offering"], data["lesson"]), (410, 510))
            self.assertTrue(0 < data["expires_at_ms"] - data["server_time_ms"] <= 30_000)
            return data

    def test_explicit_selection_last_vote_only_and_no_answer_key(self):
        with get_db_connection() as c:
            first = create(c, "路线选择")
            vote(c, first, 501, 1)
            c.execute("UPDATE classroom_live_activities SET status='closed'")
            second = create(c, "第二问")
            vote(c, second, 501, 0)
            vote(c, second, 501, 1)
            vote(c, second, 502, 0)
        initial = self.read()
        self.assertEqual(initial["eligible"], 2)
        self.assertIsNone(initial["current"])
        self.assertIsNone(initial["previous"])
        self.assertNotIn("correct", str(initial))
        self.assertEqual([a["status"] for a in initial["activities"]], ["active", "closed"])
        query = f"&activity={second['id']}&compare={first['id']}"
        data = self.read(query)
        self.assertEqual(data["current"], dict(id=second["id"], answered=2, correct=1, options=[
            dict(key="A", count=1, correct=False), dict(key="B", count=1, correct=True)]))
        self.assertEqual((data["previous"]["answered"], data["previous"]["correct"]), (1, 1))
        self.assertEqual(data["source_version"], self.read(query)["source_version"])
        self.read(f"&activity={first['id']}&compare={second['id']}", 409)
        with get_db_connection() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM classroom_live_responses").fetchone()[0], 3)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM classroom_live_activities WHERE status='active'")
                             .fetchone()[0], 1)
            c.execute("UPDATE classroom_live_options SET is_correct=0 WHERE activity_id=?", (second["id"],))
        no_key = self.read(query)
        self.assertNotEqual(data["source_version"], no_key["source_version"])
        self.assertIsNone(no_key["current"]["correct"])
        self.assertEqual(no_key["current"]["answered"], 2)
        with get_db_connection() as c:
            c.execute("UPDATE classroom_live_options SET is_correct=1")
        self.assertEqual(self.read(query)["current"]["correct"], 2)

    def test_only_open_question_counts_and_current_signals(self):
        with get_db_connection() as c:
            qid = create(c, "答案 PRIVATE", "qna")["id"]
            for anonymous in (True, False, True, True):
                live.submit_question(c, qid, student(501), dict(question_text="PRIVATE_Q", is_anonymous=anonymous))
            c.execute("UPDATE classroom_live_questions SET status='hidden' WHERE id=3")
            c.execute("UPDATE classroom_live_questions SET status='addressed' WHERE id=4")
            for sid, kind in [(501, "help"), (501, "slow"), (502, "hand")]:
                live.set_help_signal(c, 410, student(sid), dict(signal_type=kind, message="PRIVATE_MSG"))
        self.assertIsNone(self.read()["questions"])
        data = self.read(f"&qna={qid}")
        self.assertEqual(data["questions"], dict(id=qid, open=2, anonymous=1))
        self.assertEqual(data["signals"], dict(hand=1, slow=1, help=0, done=0))
        self.read(f"&activity={qid}", 409)
        with get_db_connection() as c:
            c.execute("UPDATE classroom_live_help_signals SET updated_at='2001-01-01' WHERE student_id=501")
            live.set_help_signal(c, 410, student(502), {"signal_type": "clear"})
        self.assertEqual(sum(self.read()["signals"].values()), 0)

    def test_linked_roster_and_excluded_votes(self):
        with get_db_connection() as c:
            quiz = create(c, "投票")
            vote(c, quiz, 501, 1)
            vote(c, quiz, 502, 0)
            c.execute("INSERT INTO classes (id,name,created_by_teacher_id) VALUES (202,'Other',101)")
            c.execute("UPDATE students SET class_id=202 WHERE id=501")
            c.execute("UPDATE students SET enrollment_status='inactive' WHERE id=502")
        query = f"&activity={quiz['id']}"
        data = self.read(query)
        self.assertEqual((data["eligible"], data["current"]["answered"]), (0, 0))
        with get_db_connection() as c:
            c.execute("INSERT INTO class_offering_class_links(offering_id,class_id,teacher_id) VALUES (410,202,101)")
        linked = self.read(query)
        self.assertEqual((linked["eligible"], linked["current"]["correct"]), (1, 1))
        with get_db_connection() as c:
            c.execute("UPDATE students SET control_mode='ai' WHERE id=501")
        self.assertEqual(self.read(query)["eligible"], 0)

    def test_exclude_history_boundary_draft_archive_and_ambiguous_runs(self):
        with get_db_connection() as c:
            for i, status in enumerate(("closed", "active", "draft", "archived", "active")):
                stamp = datetime.fromtimestamp(self.start + i - 1).isoformat()
                c.execute("""INSERT INTO classroom_live_activities
                             (class_offering_id,kind,title,status,created_by_teacher_id,created_at,started_at)
                             VALUES (410,'quiz','PRIVATE',?,101,?,?)""", (status, stamp, stamp if i != 4 else None))
            c.execute("""INSERT INTO class_offering_sessions(id,class_offering_id,order_index,title,session_date,weekday)
                         VALUES (511,410,2,'Other','2026-12-15',1)""")
        self.assertEqual(self.read()["activities"], [])
        for i in range(1, 6):
            self.read(f"&activity={i}", 409)
        with get_db_connection() as c:
            quiz = create(c, "试题")
        query = f"&activity={quiz['id']}"
        self.read(query)
        self.post("classroom-runs", who=self.other, offering=410, lesson=511)
        self.read(query, 409)
        with get_db_connection() as c:
            c.execute("UPDATE ce_runs SET status='ended',ended=? WHERE lesson=511", (auth.now(),))
        self.read(query, 409)
        self.assertEqual(self.read()["activities"], [])

    def test_invalid_selectors_stale_device_and_exam(self):
        for suffix in ("&epoch=1", "&activity=01", "&qna=-1", "&compare=7", "&lesson=510",
                       "&activity=1&activity=2", "&activity=1&compare=1", "&qna=1&qna=2", "&activity=1.0"):
            self.read(suffix, 422)
        self.read(status=409, frame="epoch=1&version=2")
        self.read(who=self.student, status=403)
        self.read(who=self.other, status=403)
        with patch.dict(os.environ, CLASSECHO_ASSISTANT="0"):
            self.read(status=404)
        with patch.dict(os.environ, CLASSECHO_COMPANION_OFFERINGS="411"):
            self.read(status=403)
        with get_db_connection() as c:
            c.execute("""INSERT INTO assignments(course_id,class_offering_id,title,status,exam_paper_id,
                         assessment_kind,availability_mode,due_at)
                         VALUES(301,410,'PRIVATE','published','exam','final','countdown','2099-12-30')""")
        self.read(status=403)
        with get_db_connection() as c:
            c.execute("UPDATE assignments SET status='closed'")
        self.post(self.path + "/pause", epoch=1, version=1)
        self.read(status=409)
        with get_db_connection() as c:
            c.execute("UPDATE ce_devices SET revoked=?", (auth.now(),))
        self.read(status=401)

    def test_insights_kill_switch_preserves_context(self):
        with patch.dict(os.environ, CLASSECHO_INSIGHTS="0"):
            self.read(status=404)
            result = self.client.get(BASE + self.path + "/assistant/context?epoch=1&version=1",
                                     headers=headers(self.teacher["token"]))
            self.assertEqual(result.status_code, 200)
        self.read()

    def test_missing_interaction_store_does_not_disable_context(self):
        with get_db_connection() as c:
            c.execute("DROP TABLE classroom_live_activities")
        self.read(status=404)
        result = self.client.get(BASE + self.path + "/assistant/context?epoch=1&version=1",
                                 headers=headers(self.teacher["token"]))
        self.assertEqual(result.status_code, 200, result.text)
        self.assertNotIn("activities", result.json())
        with get_db_connection() as c:
            self.assertIsNone(c.execute("SELECT 1 FROM sqlite_master WHERE name='classroom_live_activities'")
                              .fetchone())

    @unittest.skipUnless(os.name == "nt" and os.getenv("LANSHARE_ASSISTANT_INSIGHTS_CLIENT"),
                         "Windows ClassEcho checkout required for the optional wire contract")
    def test_windows_class_echo_wire_contract(self):
        from tools.classecho_lab.assistant_insights import run_probe

        def wire(suffix):
            result = self.client.get(BASE + self.path + suffix, headers=headers(self.teacher["token"]))
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.headers["Cache-Control"], "no-store")
            self.assertNotIn("PRIVATE", result.text)
            return result.text

        with get_db_connection() as c:
            first = create(c, "第一问")
            vote(c, first, 501, 1)
            c.execute("UPDATE classroom_live_activities SET status='closed'")
            second = create(c, "第二问")
            qid = create(c, "实验提问", "qna")["id"]
            live.submit_question(c, qid, student(501), dict(question_text="PRIVATE_Q", is_anonymous=True))
            live.submit_question(c, qid, student(501), dict(question_text="PRIVATE_Q", is_anonymous=False))
        prefix = "/assistant/insights?epoch=1&version=1"
        quiz = prefix + f"&activity={second['id']}"
        pair = quiz + f"&compare={first['id']}"
        complete = pair + f"&qna={qid}"
        frames = dict(bound=wire(""), context=wire("/assistant/context?epoch=1&version=1"),
                      discovery=wire(prefix), empty=wire(quiz), questions=wire(prefix + f"&qna={qid}"),
                      activity=second["id"], compare=first["id"], qna=qid)
        with get_db_connection() as c:
            vote(c, second, 501, 0)
            vote(c, second, 501, 1)
            vote(c, second, 502, 0)
        frames.update(pair=wire(pair), complete=wire(complete))
        with get_db_connection() as c:
            live.set_help_signal(c, 410, student(501), {"signal_type": "help", "message": "PRIVATE_MSG"})
        frames["help"] = wire(complete)
        with get_db_connection() as c:
            live.set_help_signal(c, 410, student(501), {"signal_type": "clear"})
            c.execute("UPDATE classroom_live_options SET is_correct=0 WHERE activity_id=?", (second["id"],))
        frames["unkeyed"] = wire(quiz)
        run_probe(os.environ["LANSHARE_ASSISTANT_INSIGHTS_CLIENT"], frames)
