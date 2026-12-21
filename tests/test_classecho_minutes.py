"""End-to-end tests for write-only public devices and private instant minutes."""

import hashlib
import os
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from classroom_app.database import get_db_connection
from classroom_app.db import schema_session_knowledge_trees
from classroom_app.dependencies import get_current_user
from classroom_app.routers.ui_parts import classroom_archive, classroom
from classroom_app.services import classecho_identity as auth
from test_classecho_instant import InstantCase, command


class InstantMinutes(InstantCase):
    def setUp(self):
        # A prior test's connection cannot establish schema readiness for this
        # fresh SQLite database. Exercise the same classroom timeline as web.
        self.enterContext(patch.object(schema_session_knowledge_trees, "_SCHEMA_READY", False))
        super().setUp()
        self.r = self.start(self.public, "临时研讨 · 课程设计")
        self.rid = self.r["run_id"]
        self.rec = uuid4().hex
        self.path = "/instant/" + self.rid + "/recordings/" + self.rec
        self.register = dict(run_id=self.rid, storage_confirmed=True, model_ok=False,
                             request_id=uuid4().hex, base_rev=0)
        self.who = dict(role="teacher", id=101, name="甲", email="teacher-a@example.invalid")
        ui = FastAPI()
        ui.include_router(classroom_archive.router)
        ui.include_router(classroom.router)
        ui.dependency_overrides[get_current_user] = lambda: self.who
        self.web = self.enterContext(TestClient(ui))
        self.link = "/manage/archive/classroom-recordings?offering=" + str(self.r["offering"])

    def publish(self, actor, total=52, rev=1):
        reg = {**self.register, "base_rev": rev-1, "request_id": uuid4().hex}
        for _ in range(2):
            self.assertEqual(self.api(self.path+"/register", actor, reg)["rev"], rev)
        if rev > 1:
            self.assertIn(self.r["title"], self.web.get(self.link).text)
            prior = self.web.get(self.link + "&rec=" + self.rec + "&rev=" + str(rev-1))
            self.assertIn("重点摘录", prior.text)
            self.api("/recordings/"+self.rec+"?rev="+str(rev-1), actor, status=409)
        segments = [
            dict(seq=i, start_ms=i*12000-12000, end_ms=i*12000, origin="unknown", uncertain=True,
                 prior=[], body=f"第{i}段 讨论图书馆设计，如何改进检索？请大家周五提交作业。<script>fail()</script>")
            for i in range(1, total+1)
        ]
        digest = hashlib.sha256("".join(auth.canonical(s)+"\n" for s in segments).encode()).hexdigest()
        seal = dict(request_id=uuid4().hex, total=total, digest=digest, rev=rev, duration_ms=total*12000,
                    notes=[dict(kind="mark", start_ms=500, end_ms=500)])
        self.api(self.path+"/seal", actor, seal, 409)
        for pos in range(0, total, 12):
            cmd = dict(request_id=uuid4().hex, rev=rev, segments=segments[pos:pos+12])
            receipt = self.api(self.path+"/batches", actor, cmd)
            self.assertEqual(receipt["watermark"], min(pos+12,total))
            self.assertEqual(self.api(self.path+"/batches", actor, cmd), receipt)
        self.api(self.path+"/seal", actor, {**seal,"digest":"0"*64}, 409)
        for _ in range(2):
            self.assertTrue(self.api(self.path+"/seal", actor, seal)["sealed"])
        read = self.api(self.path+"?rev="+str(rev), actor)
        self.assertEqual(set(read), {"rev", "digest", "sealed", "watermark"})
        self.assertEqual(read["digest"], digest)

    def test_shared_upload_then_private_web_and_delete(self):
        self.publish(self.public)
        self.api("/recordings/"+self.rec, self.public, status=404)
        self.api(self.path, self.other, status=404)
        self.api(self.path, self.s, status=403)
        self.assertEqual(self.api("/instant", self.public)["items"][0]["recordings"], 1)
        self.end(self.r, self.public)
        url = self.link + "&rec=" + self.rec + "&rev=1"
        self.assertIn(self.r["title"], self.web.get(self.link).text)
        res = self.web.get(url)
        self.assertEqual(res.status_code, 200)
        self.assertIn("no-store", res.headers["cache-control"])
        for word in ("重点摘录", "问题线索", "待办线索", "第1段", "第50段", "下一页", "时间标记"):
            self.assertIn(word, res.text)
        self.assertNotIn("<script>fail()", res.text)
        self.assertIn('id="part-52"', self.web.get(url+"&after=50").text)
        self.who.update(id=102)
        self.assertEqual(self.web.get(self.link).status_code, 404)
        self.assertEqual(self.web.get(url).status_code, 404)
        self.who.update(id=101, session_id="shared")
        with get_db_connection() as c:
            c.execute("INSERT OR REPLACE INTO ce_shared_teacher_web(actor,web_digest) VALUES(?,?)",
                      (101,auth.digest("shared")))
        self.assertEqual(self.web.get(url).status_code, 403)
        self.who.pop("session_id")
        self.publish(self.t, 53, 2)
        self.api(self.path+"?rev=1", self.t, status=409)
        current = self.api("/instant",self.t)["items"][0]
        self.api("/instant/"+self.rid+"/delete", self.t, dict(**command(current), confirmed=True))
        self.api(self.path, self.t, status=410)
        self.assertEqual(self.web.get(url).status_code, 410)
        with get_db_connection() as c:
            for table in ("ce_instant_minutes","ce_segments","ce_capture_context","ce_sync_receipts"):
                self.assertFalse(c.execute(f"SELECT 1 FROM {table} WHERE recording_id=?", (self.rec,)).fetchone())
            self.assertEqual(c.execute("SELECT COUNT(*) FROM ce_evidence_audit WHERE recording_id=?",
                                       (self.rec,)).fetchone()[0], 3)

    def test_classroom_link_and_90_minutes(self):
        from classroom_app.services import behavior_tracking_service as tracking

        self.addCleanup(tracking.stop_behavior_write_pipeline)
        self.publish(self.public, 450)
        self.end(self.r, self.public)
        page = self.web.get("/classroom/"+str(self.r["offering"]))
        tracking.flush_behavior_write_pipeline()
        self.assertEqual(page.status_code, 200)
        self.assertIn(self.link, page.text)
        row = self.api("/recordings/"+self.rec+"?rev=1&after=400", self.t)
        self.assertEqual((row["total"],row["duration_ms"],row["segments"][-1]["seq"]), (450,5400000,450))
        self.assertFalse(row["model_ok"] or row["agent_ok"])
        self.api("/recordings/"+self.rec+"/withdraw", self.t, {})
        with get_db_connection() as c:
            self.assertFalse(c.execute("SELECT 1 FROM ce_instant_minutes WHERE recording_id=?", (self.rec,)).fetchone())
            self.assertFalse(c.execute("SELECT 1 FROM smart_attendance_daily_tasks WHERE class_offering_id=?",
                                       (self.r["offering"],)).fetchone())
        current, = self.api("/instant", self.t)["items"]
        self.api("/instant/"+self.rid+"/delete", self.t, dict(**command(current), confirmed=True))
        with get_db_connection() as c:
            # The platform's page-view audit references the parent via ON DELETE
            # CASCADE. Retain this private shell, never the deleted lesson.
            self.assertFalse(c.execute("SELECT 1 FROM class_offering_sessions WHERE id=?", (self.r["lesson"],)).fetchone())
            self.assertTrue(c.execute("""SELECT 1 FROM classroom_behavior_events
                                       WHERE class_offering_id=? AND user_role='teacher' AND action_type='page_view'""",
                                      (self.r["offering"],)).fetchone())
            self.assertTrue(c.execute("SELECT 1 FROM class_offerings WHERE id=?", (self.r["offering"],)).fetchone())

    def test_public_scope_consent_and_race(self):
        for fields in (dict(storage_confirmed=False), dict(model_ok=True), dict(run_id=uuid4().hex)):
            self.api(self.path+"/register", self.public, {**self.register, **fields}, 403)
        self.api("/recordings/"+self.rec+"/register", self.public, self.register, 403)
        self.api(self.path+"/register", self.other, self.register, 404)
        with patch.dict(os.environ, CLASSECHO_INSTANT="0"):
            self.api(self.path+"/register", self.public, self.register, 403)
        self.end(self.r, self.public)
        second = self.start()
        self.api(self.path+"/register", self.t, self.register)
        other = self.path.replace(self.rid,second["run_id"])
        self.api(other,self.t,status=404)
        self.api(other+"/register", self.t, {**self.register,"run_id":second["run_id"]},404)
        prior = next(i for i in self.api("/instant",self.t)["items"] if i["run_id"] == self.rid)
        with ThreadPoolExecutor(2) as pool:
            a = pool.submit(self.api,self.path+"/register",self.t,self.register,None)
            b = pool.submit(self.api,"/instant/"+self.rid+"/delete",self.t,dict(**command(prior),confirmed=True),None)
            self.assertIn(a.result().status_code, (200,410))
            self.assertEqual(b.result().status_code, 200)
        self.api(self.path+"/register", self.t,self.register,410)
        self.assertEqual(self.api("/instant",self.t)["items"][0]["run_id"],second["run_id"])
