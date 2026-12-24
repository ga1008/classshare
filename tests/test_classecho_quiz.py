"""Private teacher-only quiz flow exercised against the production services, never a business database."""

import asyncio
import os
import secrets
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import httpx
import test_classecho_insights as fx

from classroom_app.database import get_db_connection
from classroom_app.routers import classroom_interactions as router
from classroom_app.services import ai_durable_job_service as jobs
from classroom_app.services import classecho_quiz as quiz
from classroom_app.services import classecho_quiz_jobs as generate
from classroom_app.services import classroom_interaction_service as live
from classroom_app.services import durable_process_job_worker as worker
from tools.classecho_lab.companion.fixture import web
from tools.classecho_lab.resource_fixture import BASE, headers

Q = {
    "title": "路由选择",
    "prompt": "两条路由同时匹配，先比较什么？",
    "options": ["跳数", "前缀长度"],
    "correct": 1,
}
WEB = "classrooms/410/assistant-drafts"


def rid():
    return secrets.token_hex(16)


class Quiz(unittest.TestCase):
    post = fx.AssistantInsights.post

    def setUp(self):
        fx.AssistantInsights.setUp(self)
        self.enterContext(patch.object(quiz.store.config, "SECRET_KEY", secrets.token_hex(32)))
        self.enterContext(
            patch.object(quiz.dependencies, "_session_cache_state", return_value=(None, 0, False))
        )
        self.enterContext(patch.object(quiz.dependencies, "_cache_session_snapshot"))
        self.enterContext(
            patch.dict(
                os.environ,
                CLASSECHO_QUIZ_DRAFTS="1",
                CLASSECHO_QUIZ_GENERATION="1",
                CLASSECHO_LESSON_REVIEW="1",
            )
        )
        with get_db_connection() as c:
            self.cookie = web(c, 101)
            self.pupil = web(c, 501, "student")
        self.frame = {"run_id": self.path.split("/")[-1], "epoch": 1, "version": 1}
        self.record = self.enterContext(patch.object(router, "_record_interaction_behavior"))
        self.notify = self.enterContext(patch.object(router, "_broadcast_changed"))

    def request(self, path, body=None, expected=200, method=None, who=None, personal=False):
        h = {
            "Origin": "http://testserver",
            "X-ClassEcho-Intent": "quiz-v1",
            "Cookie": "access_token=" + (who or self.cookie),
        }
        if personal:
            h["X-ClassEcho-Personal"] = "confirmed" if personal is True else personal
        response = self.client.request(
            method or ("GET" if body is None else "POST"), BASE + path, json=body, headers=h
        )
        self.assertEqual(response.status_code, expected, response.text[:240])
        self.assertEqual(response.headers["cache-control"], "no-store")
        return response.json()

    def make(self, question=Q, **more):
        return self.request(WEB, dict(self.frame, quiz=question, command_id=rid(), reviewed=True, **more))

    def prepare(self, q):
        path = "assistant-drafts/" + q["draft_id"]
        prev = self.request(path + "/preview", {"revision": q["revision"]})
        return path, {
            "command_id": rid(),
            "revision": q["revision"],
            "confirmation": prev["confirmation"],
            "confirmed": True,
        }

    def test_privacy_revisions_and_roster(self):
        self.assertTrue(self.request(WEB)["features"]["drafts"])
        body = {
            "epoch": 1,
            "version": 1,
            "reviewed": True,
            "command_id": rid(),
            "quiz": dict(Q, prompt="字" * 500, options=list("一二三四五六七八"), correct=7),
        }
        url = BASE + self.path + "/assistant/drafts"
        for _ in range(2):
            res = self.client.post(url, json=body, headers=headers(self.teacher["token"]))
            self.assertEqual(res.status_code, 200, res.text)
        item = res.json()
        self.assertEqual(len(self.request(WEB)["items"]), 1)
        path, prev = self.prepare(item)
        self.request(path, expected=403, who=self.pupil)
        self.request(WEB, expected=403, who=self.pupil)
        with get_db_connection() as c:
            self.assertNotIn("路由", str(live.load_interaction_snapshot(c, 410, fx.student(501))))
        for bad in (
            dict(Q, options=["A", "ａ"]),
            dict(Q, prompt="文" * 501),
            dict(Q, title="标" * 81),
            dict(Q, options=["1", "0" * 121]),
            dict(Q, correct=2),
        ):
            self.request(path, {"action": "save", "quiz": bad, "revision": 1}, 422, "PATCH")
        edit = {"action": "save", "quiz": Q, "revision": 1}
        revised = self.request(path, edit, method="PATCH")
        self.request(path, edit, 409, "PATCH")
        self.request(path + "/publish", prev, 409)
        path, prev = self.prepare(revised)
        with get_db_connection() as c:
            c.execute("UPDATE students SET enrollment_status='inactive' WHERE id=502")
        self.request(path + "/publish", prev, 409)
        self.assertEqual(self.request(path)["quiz"]["prompt"], Q["prompt"])

    def test_atomic_publish_and_retry(self):
        path, prev = self.prepare(self.make())
        with get_db_connection() as c:
            c.execute("""CREATE TRIGGER fail_option BEFORE INSERT ON classroom_live_options
               WHEN new.sort_order=1 BEGIN SELECT RAISE(ABORT, 'option'); END""")
        with self.assertRaisesRegex(Exception, "option"):
            self.request(path + "/publish", prev)
        with get_db_connection() as c:
            self.assertFalse(c.execute("SELECT 1 FROM classroom_live_activities").fetchone())
            c.execute("DROP TRIGGER fail_option")
        self.notify.side_effect = OSError("missed")
        with ThreadPoolExecutor(max_workers=10) as pool:
            items = list(pool.map(lambda _: self.request(path + "/publish", prev)["activity_id"], range(100)))
        self.assertEqual(len(set(items)), 1)
        self.assertEqual(
            self.request(path + "/publish", dict(prev, command_id=rid()))["activity_id"], items[0]
        )
        self.assertEqual(self.request(path + "/receipt")["activity_id"], items[0])
        self.record.assert_called_once()
        self.notify.assert_awaited_once()

    def test_sixth_slot(self):
        path, prev = self.prepare(self.make())
        with get_db_connection() as c:
            for i in range(5):
                fx.create(c, str(i))

        def old():
            try:
                with get_db_connection() as c:
                    fx.create(c, "old")
                return 200
            except quiz.HTTPException as e:
                return e.status_code

        def new():
            return self.client.post(
                BASE + path + "/publish",
                json=prev,
                headers={
                    "Origin": "http://testserver",
                    "X-ClassEcho-Intent": "quiz-v1",
                    "Cookie": "access_token=" + self.cookie,
                },
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as p:
            self.assertEqual(sorted(f.result() for f in [p.submit(old), p.submit(new)]), [200, 400])
        with get_db_connection() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM classroom_live_activities").fetchone()[0], 6)

    def test_comparison_and_shutdown(self):
        path, prev = self.prepare(self.make())
        aid = self.request(path + "/publish", prev)["activity_id"]
        with get_db_connection() as c:
            c.executemany(
                """INSERT INTO students(id,student_id_number,name,class_id,hashed_password,password_reset_required)
             VALUES(?,?,?,201,'x',0)""",
                [(i, str(i), "test") for i in range(503, 533)],
            )
            first = live.load_activity_detail(c, aid, fx.TEACHER)
            for i in range(18):
                fx.vote(c, first, 501 + i, int(i < 7))
            fx.vote(c, first, 501, 0)
            fx.vote(c, first, 501, 1)
            data = live.load_activity_detail(c, aid, fx.student(501))
            self.assertNotIn("is_correct", str(data))
        next_path, body = self.prepare(self.make(dict(Q, prompt="换一条路径呢？"), parent=aid))
        second = self.request(next_path + "/publish", body)["activity_id"]
        with get_db_connection() as c:
            other = live.load_activity_detail(c, second, fx.TEACHER)
            fx.vote(c, other, 529, 1)
        data = self.request(next_path + "/comparison")
        old = data["previous"]
        self.assertEqual([old[k] for k in ("eligible", "answered", "correct", "unanswered")], [32, 18, 7, 14])
        self.assertEqual(data["current"]["answered"], 1)
        self.assertEqual(old["options"][1]["count"], 7)
        with get_db_connection() as c:
            c.execute("UPDATE classroom_live_options SET is_correct=0 WHERE activity_id=?", (aid,))
        self.assertIsNone(self.request(next_path + "/comparison")["previous"]["correct"])
        with patch.dict(os.environ, CLASSECHO_QUIZ_DRAFTS="0", CLASSECHO_ASSISTANT="0"):
            self.assertEqual(self.request(path + "/receipt")["activity_id"], aid)
            with get_db_connection() as c:
                fx.vote(c, first, 502, 0)
                live.close_activity(c, aid, fx.TEACHER)
                self.assertNotIn("leaderboard", live.load_activity_detail(c, aid, fx.student(502)))

    def test_exact_confirmation_and_replay_scope(self):
        q = self.make()
        path, old = self.prepare(q)
        _, latest = self.prepare(q)
        self.assertNotEqual(old["confirmation"], latest["confirmation"])
        self.request(path + "/publish", old, 409)
        self.request(path + "/publish", dict(latest, confirmed=1), 422)
        self.request(path + "/publish", latest)
        other, body = self.prepare(self.make())
        self.request(other + "/publish", dict(body, command_id=latest["command_id"]), 409)
        self.assertEqual(self.request(other + "/receipt")["state"], "draft")

    @patch.dict(os.environ, CLASSECHO_DRAW="1")
    def test_only_presented_oral_reviews(self):
        run = self.frame["run_id"]
        keys = [rid() for _ in range(4)]
        group = rid()
        with get_db_connection() as c:
            c.execute("INSERT INTO ce_draw_rounds VALUES(?,?,'oral',0,0)", (group, run))
            for i, (key, state) in enumerate(zip(keys, ["skip", "timeout", "oral", "ready"])):
                c.execute(
                    """INSERT INTO ce_draw_results(result_id,run_id,round_id,command_id,actor,ordinal,offering,semester,created_ms)
                 VALUES(?,?,?,?,?,?,410,'test',0)""",
                    (key, run, group, rid(), 501 + i, i + 1),
                )
                c.execute(
                    """INSERT INTO ce_draw_deliveries(result_id,run_id,epoch,version,state,revision,expires_ms,shown)
                 VALUES(?,?,1,1,?,1,0,?)""",
                    (key, run, state, int(i in (0, 3))),
                )
        self.assertEqual(
            self.request(WEB)["oral"], [{"result_id": keys[i], "ordinal": i + 1} for i in (3, 2)]
        )
        for i, key in enumerate(keys):
            self.request(
                WEB + "/review",
                dict(self.frame, reviewed=True, command_id=rid(), oral_id=key, decision="covered"),
                409 if i < 2 else 200,
            )
        self.assertEqual(self.request(WEB)["oral"], [])
        with get_db_connection() as c:
            self.assertEqual(c.execute("SELECT SUM(confirmed) FROM ce_draw_results").fetchone()[0], 0)

    def test_review_password_session_boundary(self):
        from classroom_app.routers import classecho
        self.enterContext(patch.dict(os.environ,CLASSECHO_TEACHER_REMOTE="1"))
        def note():
            key=self.request(WEB+"/review",dict(self.frame,command_id=rid(),reviewed=True,note="本课要点"))["draft_id"]
            return "assistant-drafts/"+key
        path,other=note(),note()
        with get_db_connection() as c:
            c.execute("UPDATE ce_runs SET status='ended'")
        self.request(path,expected=409,personal=True)
        with patch.object(classecho,"verify_login_password",return_value=True):
            proof=self.request(path+"/verify",{"password":"synthetic"})["proof"]
        self.assertEqual(self.request(path,personal=proof)["note"],"本课要点")
        self.request(other,expected=409,personal=proof)
        with get_db_connection() as c:
            digest=quiz.auth.digest(quiz.dependencies.decode_token_payload(self.cookie)["session_id"])
            for token in (digest, "next"):
                quiz.auth.mark_shared_web(c,dict(public_device=1,actor=101,role="teacher"),token)
        self.assertFalse(self.request(WEB)["items"])
        self.request(path,expected=403,personal=proof)
        self.request(path+"/verify",{"password":"synthetic"},expected=403)

    def test_review_cleanup(self):
        body = dict(self.frame, command_id=rid(), reviewed=True, note="下次先讲前缀长度")
        self.request(WEB + "/review", dict(body, note="学号：123456789"), 422)
        key = self.request(WEB + "/review", body)["draft_id"]
        path = "assistant-drafts/" + key
        self.request(path + "/preview", {"revision": 1}, 409)
        with get_db_connection() as c:
            c.execute("UPDATE ce_runs SET status='ended'")
        self.assertTrue(self.request(WEB)["manage_review"])
        self.assertIsNone(self.request(WEB)["frame"])
        self.request(path, expected=409)
        self.assertEqual(self.request(path, personal=True)["note"], body["note"])
        import sqlite3
        from contextlib import closing

        with get_db_connection() as c, closing(sqlite3.connect(":memory:")) as restored:
            c.backup(restored)
            restored.row_factory = sqlite3.Row
            self.assertEqual(quiz.view(quiz.item(restored, 101, key))["note"], body["note"])
            with self.assertRaises(quiz.HTTPException):
                quiz.item(restored, 102, key)
            restored.execute("UPDATE class_offerings SET teacher_id=102 WHERE id=410")
            with self.assertRaises(quiz.HTTPException):
                quiz.read_owned(restored, 101, key)
        self.request(path, {"revision": 1, "action": "covered"}, method="PATCH", personal=True)
        self.assertNotIn("note", self.request(path))
        with get_db_connection() as c:
            quiz.sweep(c, quiz.auth.now() + 90000)
            self.assertFalse(c.execute("SELECT 1 FROM ce_assistant_drafts").fetchone())

    def generate(self):
        generate.advertise()
        q = self.make(None, excerpt="两条路由都匹配时，应比较前缀长度。")
        self.assertEqual(q["state"], "generating")
        return "assistant-drafts/" + q["draft_id"]

    def claim(self, delivery=False):
        return (jobs.claim_result_ready_ai_jobs if delivery else jobs.claim_due_ai_jobs)(
            task_types=(quiz.TASK,), worker_id="quiz-test"
        )[0]

    def run_worker(self, job):
        async def mock(client, endpoint, **kw):
            self.assertEqual(kw["priority"], "P1")
            self.assertEqual(kw["json_payload"]["task_type"], "deep_text_reasoning")
            self.assertNotIn("PRIVATE", str(kw))
            return await client.post(endpoint)

        async def send(*a, **kw):
            return httpx.Response(
                200,
                request=httpx.Request("POST", "https://test.invalid"),
                json={"status": "success", "response_json": dict(Q, quote="应比较前缀长度。")},
            )

        with (
            patch.object(generate, "ai_gateway_post", mock),
            patch.object(generate.ai_client, "_post_without_gateway", send),
        ):
            asyncio.run(worker._execute(job))

    def expire(self):
        with get_db_connection() as c:
            c.execute("UPDATE ai_jobs SET lease_expires_at='1999'")

    def test_private_store_and_end_cleanup(self):
        with patch.object(quiz.store.config, "SECRET_KEY", "weak"):
            self.assertFalse(quiz.flags())
            self.request(WEB, dict(self.frame, command_id=rid(), reviewed=True, quiz=Q), 404)
        path, body = self.prepare(self.make())
        aid = self.request(path + "/publish", body)["activity_id"]
        draft = self.make()
        gen = self.generate()
        self.run_worker(self.claim())
        with get_db_connection() as c:
            from classroom_app.services import classecho_runs

            rows = c.execute("SELECT content FROM ce_assistant_drafts").fetchall()
            self.assertTrue(all(r[0] and "前缀" not in r[0] for r in rows))
            self.assertIn("sealed", c.execute("SELECT result_json FROM ai_job_results").fetchone()[0])
            run = dict(c.execute("SELECT * FROM ce_runs").fetchone())
            classecho_runs._transition(c, run, "ended", status="ended")
            self.assertFalse(c.execute("SELECT 1 FROM ce_assistant_drafts WHERE content<>''").fetchone())
            self.assertEqual(c.execute("SELECT result_json FROM ai_job_results").fetchone()[0], "{}")
            self.assertEqual(c.execute("SELECT activity_id FROM ce_activity_links").fetchone()[0], aid)
            quiz.sweep(c, quiz.auth.now() + 8 * quiz.DAY)
        self.request(gen, expected=404)
        self.request("assistant-drafts/" + draft["draft_id"], expected=404)
        self.assertEqual(self.request(path + "/receipt")["activity_id"], aid)
        with get_db_connection() as c:
            c.execute("DELETE FROM classroom_live_activities WHERE id=?", (aid,))
            self.assertFalse(c.execute("SELECT 1 FROM ce_activity_links").fetchone())
        self.assertEqual(self.request(path + "/receipt")["status"], "deleted")

    def test_worker_recovery(self):
        self.request(WEB, dict(self.frame, excerpt="路由", command_id=rid(), reviewed=True), 503)
        path = self.generate()
        stale = self.claim()
        self.expire()
        self.run_worker(self.claim())
        with self.assertRaises(RuntimeError):
            jobs.store_ai_job_result(stale, {}, require_valid_lease=True)
        delivery = self.claim(True)
        self.expire()
        with self.assertRaises(RuntimeError):
            generate.deliver(delivery)
        current = self.claim(True)
        asyncio.run(worker._finish_result_ready(current))
        with self.assertRaises(RuntimeError):
            generate.deliver(current)
        q = self.request(path)
        self.assertEqual(q["revision"], 2)
        self.assertEqual(q["quiz"]["correct"], 1)
        self.assertEqual(q["quote"], "应比较前缀长度。")
        with get_db_connection() as c:
            self.assertFalse(c.execute("SELECT 1 FROM classroom_live_activities").fetchone())
            self.assertEqual(c.execute("SELECT result_json FROM ai_job_results").fetchone()[0], "{}")
            self.assertNotIn("路由", c.execute("SELECT payload_json FROM ai_jobs").fetchone()[0])

    def test_edited_revoked_and_uncertain(self):
        path = self.generate()
        self.run_worker(self.claim())
        delivery = self.claim(True)
        self.request(
            path, {"action": "save", "revision": 1, "quiz": dict(Q, title="人工修改")}, method="PATCH"
        )
        with self.assertRaises(RuntimeError):
            generate.deliver(delivery)
        self.assertEqual(self.request(path)["quiz"]["title"], "人工修改")
        other = self.generate()
        self.run_worker(self.claim())
        with patch.dict(os.environ, CLASSECHO_QUIZ_GENERATION="0"):
            generate.deliver(self.claim(True))
        self.assertEqual(self.request(other)["state"], "failed")
        third = self.generate()
        generate._source(self.claim(), sending=True)
        self.expire()
        self.run_worker(self.claim())
        generate.deliver(self.claim(True))
        self.assertEqual(self.request(third)["state"], "failed")
        last = self.generate()
        self.request(last, {"revision": 1, "action": "cancel"}, method="PATCH")
        self.assertFalse(jobs.claim_due_ai_jobs(task_types=(quiz.TASK,)))
