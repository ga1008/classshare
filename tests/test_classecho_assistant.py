"""R1b contract against synthetic devices in an owned application database."""

import json
import os
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from classroom_app.database import get_db_connection
from classroom_app.db import schema_session_knowledge_trees, schema_session_learning_materials
from classroom_app.routers import classecho
from classroom_app.services import classecho_identity as auth
from classroom_app.services import material_search_schema, session_knowledge_tree_service
from classroom_app.services.material_text_extraction_service import EXTRACTOR_VERSION
from sqlite_database_fixture import isolated_sqlite_database
from tools.classecho_lab.phase_b_fixture import device, seed_activity
from tools.classecho_lab.resource_fixture import BASE, command, headers


class AssistantContext(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, CLASSECHO_ENABLED="1", CLASSECHO_ASSISTANT="1",
                                     CLASSECHO_COMPANION_ROLES="teacher", CLASSECHO_COMPANION_OFFERINGS="410"))
        self.enterContext(patch.object(schema_session_knowledge_trees, "_SCHEMA_READY", False))
        self.enterContext(patch.object(material_search_schema, "_READY_ENGINES", set()))
        self.enterContext(isolated_sqlite_database())
        app = FastAPI()
        app.include_router(classecho.router)
        self.client = self.enterContext(TestClient(app))
        with get_db_connection() as c:
            seed_activity(c, "synthetic")
            schema_session_learning_materials.ensure_session_learning_materials_schema(c)
            self.teacher = device(c, "teacher", 101, public=True)
            self.second = device(c, "teacher", 101)
            self.student = device(c, "student", 501)
        opened = self.client.post(BASE + "classroom-runs", headers=headers(self.teacher["token"]),
                                  json=command(offering=410, lesson=510))
        self.assertEqual(opened.status_code, 200, opened.text)
        self.rid = opened.json()["run_id"]
        self.url = BASE + "runs/" + self.rid

    def get(self, status=200, *, who=None, query="epoch=1&version=1", url=None):
        result = self.client.get((url or self.url) + "/assistant/context?" + query,
                                 headers=headers((who or self.teacher)["token"]))
        self.assertEqual(result.status_code, status, result.text[:160])
        if status == 200:
            self.assertEqual(result.headers["cache-control"], "no-store")
        return result

    @staticmethod
    def material(c, mid, name="路由表.md", *, teacher=101, primary=False, lesson=510, blurb="", path=None):
        c.execute(
            """INSERT INTO course_materials
               (id,teacher_id,root_id,material_path,name,node_type,file_ext,file_hash,preview_type,updated_at)
               VALUES (?,?,?,?,?,'file','.md',?,'markdown','2026-12-19')""",
            (mid, teacher, mid, path or name, name, auth.digest(str(mid))),
        )
        if primary:
            c.execute("UPDATE class_offering_sessions SET learning_material_id=? WHERE id=?", (mid, lesson))
        else:
            c.execute(
                """INSERT INTO class_offering_learning_materials
                   (class_offering_id,session_id,material_id,created_by_teacher_id,ai_blurb_status,ai_blurb)
                   VALUES (410,?,?,?,'ready',?)""", (lesson, mid, teacher, blurb),
            )

    @staticmethod
    def tree(c, ids):
        fingerprint = session_knowledge_tree_service.source_fingerprint(c, ids)
        data = {"nodes": [{"label": "最长前缀", "detail": "NEVER_SEND", "children": [
            {"label": "默认路由"}, {"label": "答案选A"}, {"label": "学号 123456789"},
        ]}]}
        c.execute(
            """INSERT INTO session_knowledge_trees
               (id,session_id,class_offering_id,teacher_id,status,source_fingerprint,tree_json)
               VALUES ('test',510,410,101,'ready',?,?)""",
            (fingerprint, json.dumps(data, ensure_ascii=False)),
        )

    def test_off_by_default_and_strict_contract(self):
        self.assertEqual(self.client.get(BASE + "capabilities").json()["assistant"], 1)
        with patch.dict(os.environ):
            os.environ.pop("CLASSECHO_ASSISTANT")
            self.assertNotIn("assistant", self.client.get(BASE + "capabilities").json())
            self.get(404)
            current = self.client.get(self.url, headers=headers(self.teacher["token"]))
            self.assertEqual(current.status_code, 200)
            self.assertNotIn("assistant_allowed", current.json())
        for query in ("epoch=1", "version=1&epoch=-1", "version=1&epoch=1.0",
                      "epoch=1&version=1&epoch=1", "epoch=1&version=1&lesson=511"):
            self.get(422, query=query)
        with patch.dict(os.environ, CLASSECHO_ENABLED="0"):
            self.get(404)

    def test_live_host_only(self):
        self.get(401, who={"token": "bad"})
        self.get(403, who=self.student)
        joined = self.client.post(self.url + "/join", headers=headers(self.second["token"]),
                                  json=command(epoch=1, version=1))
        self.assertEqual(joined.status_code, 200)
        self.get(403, who=self.second)
        self.get(409, query="epoch=2&version=1")
        self.get(409, query="epoch=1&version=2")
        self.get(403, url=BASE + "runs/" + "0" * 32)
        with patch.dict(os.environ, CLASSECHO_COMPANION_OFFERINGS="411"):
            self.get(403)
        with patch.dict(os.environ, CLASSECHO_COMPANION_ROLES="student"):
            self.get(403)
        with get_db_connection() as c:
            c.execute("UPDATE ce_devices SET revoked=? WHERE device_id=?", (auth.now(), self.teacher["device_id"]))
        self.get(401)

    def test_compact_projection_does_not_cache_eligibility_or_bindings(self):
        self.enterContext(patch.dict(os.environ, CLASSECHO_COMPACT="1"))
        bearer = headers(self.teacher["token"])
        initial = self.client.get(self.url + "?compact=true", headers=bearer).json()
        self.assertTrue(initial["is_host"])
        with get_db_connection() as c:
            self.material(c, 730, primary=True)
        first = self.get().json()
        with get_db_connection() as c:
            self.material(c, 731, primary=True)
        compact = self.client.get(self.url + "?compact=true&projection=" + initial["projection"],
                                  headers=bearer).json()
        self.assertTrue(compact["same"])
        frame = self.get(query=f"epoch={compact['epoch']}&version={compact['version']}").json()
        for key in ("epoch", "version", "run_id", "offering", "lesson"):
            self.assertEqual(frame[key], initial[key])
        self.assertEqual([item["id"] for item in frame["materials"]], [731])
        self.assertNotEqual(first["source_version"], frame["source_version"])
        paused = self.client.post(self.url + "/pause", headers=bearer,
                                  json=command(epoch=1, version=1))
        self.assertEqual(paused.status_code, 200)
        self.get(409)

    def test_transfer_replaces_host_and_invalidates_previous_snapshot(self):
        old = self.get().json()
        for action, caller, epoch, extra in (
            ("join", self.second, 1, {}),
            ("transfer", self.teacher, 1, {"target": self.second["device_id"]}),
            ("resume", self.second, 2, {}),
        ):
            result = self.client.post(self.url + "/" + action, headers=headers(caller["token"]),
                                      json=command(epoch=epoch, version=epoch, **extra))
            self.assertEqual(result.status_code, 200, result.text)
        self.get(409)
        self.get(403, query="epoch=3&version=3")
        new = self.get(who=self.second, query="epoch=3&version=3").json()
        self.assertNotEqual(new["source_version"], old["source_version"])

    def test_legacy_schema_does_not_create_binding_or_search_tables_on_read(self):
        with get_db_connection() as c:
            self.material(c, 703, primary=True)
            c.execute("DROP TABLE class_offering_learning_materials")
            c.execute("DROP TABLE IF EXISTS material_search_documents")
            c.execute("DROP TABLE IF EXISTS material_search_chunks")
        self.assertEqual(self.get().json()["materials"][0]["id"], 703)
        with get_db_connection() as c:
            self.assertEqual(c.execute(
                """SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name IN (
                   'class_offering_learning_materials','material_search_chunks','material_search_documents')"""
            ).fetchone()[0], 0)

    def test_exam_pause_and_schedule_change(self):
        self.enterContext(patch.dict(os.environ, CLASSECHO_COMPACT="1"))
        bearer = headers(self.teacher["token"])
        initial = self.client.get(self.url + "?compact=true", headers=bearer).json()
        self.assertIs(initial["assistant_allowed"], True)
        with get_db_connection() as c:
            c.execute("""INSERT INTO assignments(course_id,class_offering_id,title,status,exam_paper_id,
                         assessment_kind,availability_mode,due_at)
                         VALUES(301,410,'NEVER_SEND','published','exam','final','countdown','2099-12-30')""")
        self.get(403)
        gated = self.client.get(self.url + "?compact=true&projection=" + initial["projection"],
                                headers=bearer).json()
        self.assertFalse(gated["assistant_allowed"])
        self.assertNotEqual(initial["projection"], gated["projection"])
        self.assertNotIn("NEVER_SEND", str(gated))
        with get_db_connection() as c:
            c.execute("UPDATE assignments SET status='closed'")
        self.get()
        self.assertTrue(self.client.get(self.url, headers=bearer).json()["assistant_allowed"])
        with get_db_connection() as c:
            c.execute("UPDATE ce_runs SET status='paused'")
        self.get(409)
        with get_db_connection() as c:
            c.execute("UPDATE ce_runs SET status='live'")
            c.execute("UPDATE class_offering_sessions SET schedule_status='cancelled'")
        self.get(409)
        with get_db_connection() as c:
            c.execute("UPDATE ce_runs SET status='ended'")
        self.get(401)

    def test_public_outline_and_revoked_or_stale_sources(self):
        with get_db_connection() as c:
            self.material(c, 700, primary=True)
            self.material(c, 701, "实验步骤.md", blurb="检查转发表")
            self.material(c, 702, "NEVER_SEND.md", lesson=0)
            self.material(c, 703, "NEVER_SEND.md", lesson=511)
            self.tree(c, [700, 701])
            material_search_schema.ensure_material_search_schema(c)
            c.execute("""INSERT INTO material_search_documents
                         (material_id,teacher_id,file_hash,source_updated_at,extractor_version)
                         VALUES (700,101,?,'2026-12-19',?)""", (auth.digest("700"), EXTRACTOR_VERSION))
            c.execute("""INSERT INTO material_search_chunks(material_id,heading,page_number,locator_kind,text,locator_url)
                         VALUES (700,'路由选择',4,'slide','NEVER_SEND','https://example.invalid/NEVER_SEND')""")
        now = time.time_ns() // 1_000_000
        response = self.get()
        frame = response.json()
        self.assertEqual({k:frame[k] for k in ("run_id", "offering", "lesson", "title", "epoch", "version")},
                         dict(run_id=self.rid, offering=410, lesson=510, title="First lesson", epoch=1, version=1))
        self.assertGreaterEqual(frame["server_time_ms"], now)
        self.assertTrue(0 < frame["expires_at_ms"] - frame["server_time_ms"] <= 60_000)
        self.assertRegex(frame["source_version"], "^[a-f0-9]{32}$")
        self.assertNotIn("NEVER_SEND", response.text)
        self.assertEqual(frame["materials"], [
            dict(id=700, title="路由表.md", page=4, source="heading", summary="路由选择"),
            dict(id=701, title="实验步骤.md", page=0, source="blurb", summary="检查转发表"),
        ])
        self.assertEqual(frame["topics"], ["最长前缀", "默认路由"])
        self.assertEqual(self.get().json()["source_version"], frame["source_version"])
        with get_db_connection() as c:
            c.execute("UPDATE material_search_chunks SET locator_kind='lesson'")
        self.assertEqual(self.get().json()["materials"][0]["page"], 0)
        with get_db_connection() as c:
            c.execute("UPDATE course_materials SET file_hash='changed' WHERE id=700")
        changed = self.get().json()
        self.assertNotEqual(changed["source_version"], frame["source_version"])
        self.assertFalse(changed["topics"])
        self.assertEqual(changed["materials"][0]["summary"], "")
        with get_db_connection() as c:
            c.execute("UPDATE class_offering_sessions SET learning_material_id=NULL WHERE id=510")
        self.assertEqual([m["id"] for m in self.get().json()["materials"]], [701])

    def test_hidden_attachments_and_no_student_or_assessment_data(self):
        with get_db_connection() as c:
            c.execute("INSERT INTO teachers(id,name,email,hashed_password) VALUES(102,'Other','o@example.invalid','x')")
            self.material(c, 710, blurb="标准答案选B")
            self.material(c, 711, "NEVER_SEND.md", teacher=102)
            self.material(c, 712, "NEVER_SEND.md", path=".git/NEVER_SEND.md")
            self.material(c, 713, "NEVER_SEND.md")
            self.material(c, 714, "学生成绩.xlsx")
            c.execute("""INSERT INTO material_ai_import_records
                         (teacher_id,source_material_id,document_group,document_type)
                         VALUES (101,713,'final_material','archive')""")
            self.tree(c, [710, 711, 712, 713, 714])
            c.execute("UPDATE students SET name='NEVER_SEND'")
        result = self.get()
        self.assertEqual(set(result.json()), {"run_id", "offering", "lesson", "title", "epoch", "version",
                                               "source_version", "server_time_ms", "expires_at_ms", "materials", "topics"})
        self.assertNotIn("NEVER_SEND", result.text)
        self.assertFalse(result.json()["topics"])
        self.assertEqual(result.json()["materials"], [
            dict(id=710, title="路由表.md", page=0, source="lesson", summary="")
        ])

    def test_bounded_concurrent_read_only_and_limit(self):
        tables = ("ce_events", "ce_commands", "ce_participants", "login_attendance_access",
                  "ce_lesson_reminders", "class_offering_learning_materials", "session_knowledge_trees")

        def counts():
            with get_db_connection() as c:
                return {name:c.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0] for name in tables}

        with get_db_connection() as c:
            self.material(c, 720, primary=True)
            for mid in range(721, 737):
                self.material(c, mid, "🌷" * 80, blurb="实验" * 150)
        before = counts()
        with patch.object(auth, "now", return_value=auth.now()):
            with ThreadPoolExecutor(max_workers=6) as pool:
                frames = list(pool.map(lambda _: self.get().json(), range(12)))
            self.assertEqual(len({item["source_version"] for item in frames}), 1)
            self.assertEqual(len(frames[0]["materials"]), 12)
            self.assertLessEqual(len(frames[0]["materials"][1]["title"].encode("utf-16-le")), 192)
            for _ in range(12):
                self.get()
            self.assertTrue(1 <= int(self.get(429).headers["Retry-After"]) <= 60)
        self.assertEqual(counts(), before)
