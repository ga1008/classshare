import json
import re
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from classroom_app.db import schema_teacher_evaluations as schema
from classroom_app.dependencies import get_current_user
from classroom_app.routers import teacher_evaluations as api
from classroom_app.routers.ui_parts import common, teacher_evaluation_pages as pages
from classroom_app.services import teacher_evaluation_service as evaluations
from tests.test_agent_platform_writes import PlatformWriteFixture


class TeacherEvaluationLibraryTests(PlatformWriteFixture):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(schema, "_SCHEMA_READY", False))
        schema.ensure_teacher_evaluation_schema(self.conn)
        app = FastAPI()
        app.include_router(api.router)
        app.include_router(pages.router)
        self.app = app
        app.dependency_overrides[get_current_user] = lambda: self.teacher
        for module in (common, api, pages):
            self.enterContext(patch.object(module, "get_db_connection", self.connection))
        self.enterContext(patch("classroom_app.services.user_ui_preferences_service.get_db_connection", self.connection))
        self.enterContext(patch("classroom_app.services.user_ui_preferences_service.get_ui_preferences", return_value={}))
        self.client = self.enterContext(TestClient(app))
        self.base = "/manage/archive/teacher-evaluations"

    def test_listing_omits_bodies_preserves_scores_old_formats_and_scope(self):
        fields = dict(course_name="合成课", class_name="合成班", college="组织", teacher_name="教师", evaluate_date="日期")
        entries = [
            ("mine", 7, "private", "正文不应载入课程列表", '{"source_files":["upload.docx"],"warnings":["核验项目"],"raw_text":"UNLISTED_IMPORT_TEXT"}'),
            ("blank-analysis", 7, "private", "　　\n\t ", "not JSON"),
            ("not-mine", 8, "private", "正文", "{}"),
            ("shared", 8, "school", "正文", "{}"),
        ]
        for key, actor, scope, analysis, preview in entries:
            self.conn.execute("""INSERT INTO teacher_evaluations
                (id,teacher_id,title,fields_json,items_json,scope_level,analysis,import_preview_json,school_code)
                VALUES(?,?,?,?,?,?,?,?, 'gxufl')""",
                (key, actor, key, json.dumps(fields), json.dumps([9] * 10), scope, analysis, preview))
        self.conn.commit()
        response = self.client.get("/api/teacher-evaluations")
        self.assertEqual(200, response.status_code)
        actual = {item["id"]: item for item in response.json()["teacher_evaluations"]}
        self.assertEqual({"mine", "blank-analysis", "shared"}, set(actual))
        self.assertFalse(actual["shared"]["can_manage"])
        self.assertTrue(actual["mine"]["is_complete"])
        self.assertFalse(actual["blank-analysis"]["is_complete"])
        self.assertNotIn("UNLISTED_IMPORT_TEXT", response.text)
        self.assertNotIn("正文", response.text)
        self.assertNotIn("items_json", response.text)
        for key, item in actual.items():
            full = evaluations.get_evaluation(self.conn, key)
            full.update(is_owned=item["is_owned"], can_manage=item["can_manage"], owner_teacher_name=item["owner_teacher_name"])
            self.assertEqual(evaluations.serialize_card(full), item)
        self.assertEqual(403, self.client.get("/teacher-evaluation/shared/edit").status_code)
        editor = self.client.get("/teacher-evaluation/mine/edit")
        self.assertEqual(200, editor.status_code)
        boot = re.search(r'<script id="te-editor-boot" type="application/json">(.*?)</script>', editor.text, re.S)
        persisted = json.loads(boot.group(1))
        self.assertEqual("合成班", persisted["fields"]["class_name"])
        self.assertEqual("正文不应载入课程列表", persisted["analysis"])
        self.assertEqual(10, len(persisted["items"]))
        self.conn.execute("UPDATE teacher_evaluations SET scope_level='private' WHERE id='shared'")
        self.assertNotIn("shared", [x["id"] for x in self.client.get("/api/teacher-evaluations").json()["teacher_evaluations"]])

    def test_landing_has_no_offering_or_document_queries_and_picker_only_returns_own_classes(self):
        self.conn.execute("INSERT INTO classes(id,name,created_by_teacher_id) VALUES (31,'Other Class',8)")
        self.conn.execute("INSERT INTO class_offerings(id,course_id,class_id,teacher_id) VALUES (41,20,31,8)")
        self.conn.commit()
        sql = []
        self.conn.set_trace_callback(sql.append)
        self.addCleanup(self.conn.set_trace_callback, None)
        for page in (self.base, "/manage/teacher-evaluations"):
            response = self.client.get(page)
            self.assertEqual(200, response.status_code)
            self.assertIn("data-te-next", response.text)
        self.assertFalse(any("FROM class_offerings" in query or "FROM teacher_evaluations" in query for query in sql))
        response = self.client.get(self.base + "/offerings")
        self.assertEqual(200, response.status_code)
        self.assertEqual("private, no-store", response.headers["cache-control"])
        self.assertEqual([40], [row["id"] for row in response.json()["offerings"]])
        self.app.dependency_overrides[get_current_user] = lambda: self.student
        for route in (self.base, self.base + "/offerings", "/api/teacher-evaluations"):
            self.assertEqual(403, self.client.get(route).status_code)
