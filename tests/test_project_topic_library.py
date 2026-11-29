import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import quote

import fitz
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from classroom_app.database import get_db_connection
from classroom_app.dependencies import get_current_user
from classroom_app.routers import project_topics
from classroom_app.services import file_service
from classroom_app.services import project_topic_library_service as library
from tests.sqlite_database_fixture import isolated_sqlite_database


class ProjectTopicLibraryTests(unittest.TestCase):
    base = "/api/classrooms/741/project-topics"

    def setUp(self):
        self.enterContext(isolated_sqlite_database())
        folder = Path(self.enterContext(TemporaryDirectory(prefix="library-topics-")))
        self.enterContext(patch.object(file_service, "GLOBAL_FILES_DIR", folder))
        self.enterContext(patch.object(file_service, "GLOBAL_FILES_LEGACY_DIRS", ()))
        self.user = {"id": 741, "role": "teacher"}
        app = FastAPI()
        app.include_router(project_topics.router)
        app.dependency_overrides[get_current_user] = lambda: self.user
        self.client = self.enterContext(TestClient(app))
        with fitz.open() as document:
            document.new_page().insert_text((72, 72), "Second group requirements")
            self.pdf = document.tobytes()
        with get_db_connection() as conn:
            conn.execute("INSERT INTO teachers(id,email,name,hashed_password,is_active) VALUES(741,'qa@invalid.test','QA','x',1)")
            conn.execute("INSERT INTO courses(id,name,created_by_teacher_id) VALUES(741,'QA',741)")
            conn.execute("INSERT INTO classes(id,name,created_by_teacher_id) VALUES(741,'QA',741)")
            conn.execute("INSERT INTO class_offerings(id,course_id,class_id,teacher_id) VALUES(741,741,741,741)")
            conn.executemany("INSERT INTO students(id,name,student_id_number,class_id) VALUES(?,?,?,741)",
                             [(i, f"Student {i}", str(i)) for i in range(741, 747)])
            conn.execute("""INSERT INTO course_materials(id,teacher_id,root_id,material_path,name,node_type)
                            VALUES(801,741,801,'Final_100%','Final_100%','folder')""")
            self.seed(conn, 802, "main.html", b'<h1>Home</h1><script src="menu.js"></script><a href="group1.md">Group 1</a>')
            self.seed(conn, 803, "group1.md", b"# First group\n![diagram](chart.png)")
            self.seed(conn, 804, "group2.pdf", self.pdf)
            self.seed(conn, 805, "chart.png", b"synthetic-image")
            self.seed(conn, 806, "teacher-only.md", b"protected postclass document")
            self.seed(conn, 807, "menu.js", b"document.title='Course';")
            conn.execute("""INSERT INTO material_ai_import_records(teacher_id,source_material_id,document_group,document_type)
                            VALUES(741,806,'final_material','exam')""")

    def seed(self, conn, mid, name, data):
        meta = file_service.store_file_object_globally(io.BytesIO(data))
        conn.execute("""INSERT INTO course_materials(id,teacher_id,root_id,parent_id,material_path,name,node_type,file_hash,file_size)
                        VALUES(?,741,801,801,?,?,'file',?,?)""",
                     (mid, "Final_100%/" + name, name, meta["hash"], meta["size"]))

    def post(self, suffix, payload, status=200):
        response = self.client.post(self.base + suffix, json=payload)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def test_learning_home_selection_ai_confirm_publish_excess_shortage_and_scoped_readers(self):
        async def recognize(prompt, message, **kwargs):
            docs = {c["path"]: c for c in json.loads(message)}
            self.assertEqual(set(docs), {"main.html", "group1.md", "group2.pdf"})
            self.assertIn("Second group requirements", docs["group2.pdf"]["excerpt"])
            return {"home": docs["main.html"]["id"], "topics": [
                {"entry": docs["group1.md"]["id"], "title": "Markdown 任务", "group_index": 1},
                {"entry": docs["group2.pdf"]["id"], "title": "PDF 任务", "group_index": 2}]}

        with patch.object(project_topics, "_call_ai_chat", side_effect=recognize) as model:
            result = self.post("/packages/from-library", {"material_id": 802})
            cached = self.post("/packages/from-library", {"material_id": 801})
            self.assertEqual(model.await_count, 1)
        self.assertEqual((result["recognition"]["method"], cached["recognition"]["method"]), ("ai", "cached"))
        package = result["package"]
        self.assertEqual((package["manifest"]["home"], package["common_issues"]), ("main.html", []))
        self.assertEqual({t["entry"]: t["group_index"] for t in package["topics"]}, {"group1.md": 1, "group2.pdf": 2})
        confirmed = self.post(f"/packages/{package['id']}/map", {"manifest": package["manifest"]})["package"]
        keys = {t["group_index"]: t["key"] for t in confirmed["topics"]}
        config = {"title": "课堂项目", "package_version_id": confirmed["id"],
                  "new_scheme": {"name": "任务组", "group_count": 2, "min_members": 1, "max_members": 6},
                  "mode": "manual", "bindings": [{"group_index": n, "topic_key": k} for n, k in keys.items()]}
        shortage = self.post("/preview", {**config, "new_scheme": {**config["new_scheme"], "group_count": 3}})["preview"]
        self.assertFalse(shortage["ready"])
        self.assertIn("还差 1 题", str(shortage["issues"]))
        excess = self.post("/preview", {**config, "new_scheme": {**config["new_scheme"], "group_count": 1},
                                        "bindings": config["bindings"][:1]})["preview"]
        self.assertTrue(excess["ready"], excess)
        preview = self.post("/preview", config)["preview"]
        activity = self.post("/activities", {**config, "request_id": "publish", "preview_token": preview["preview_token"]})["activity"]
        url = f"{self.base}/activities/{activity['id']}"
        with get_db_connection() as conn:
            roster = list(conn.execute("""SELECT m.student_id,b.topic_key FROM project_topic_bindings b
                  JOIN study_group_members m ON m.group_id=b.group_id WHERE b.dispatch_id=?""", (activity["id"],)))
        for n, key in keys.items():
            self.user.update(role="student", id=next(r["student_id"] for r in roster if r["topic_key"] == key))
            view = self.client.get(url).json()["activity"]
            self.assertEqual(view["home"], "main.html")
            reader = url + f"/topics/{quote(key)}/files/"
            self.assertIn("<h1>Home</h1>", self.client.get(reader + view["home"]).text)
            self.assertEqual(self.client.get(reader + "menu.js").status_code, 200)
            self.assertEqual(self.client.get(reader + "teacher-only.md").status_code, 404)
            self.assertEqual(self.client.get(reader + ("group2.pdf" if n == 1 else "group1.md")).status_code, 404)
            resource = self.client.get(reader + view["my_topic"]["entry"])
            if n == 1:
                self.assertIn("text/html", resource.headers["content-type"])
                self.assertIn("MarkdownRuntime", resource.text)
                self.assertIn("First group", resource.text)
                self.assertEqual(self.client.get(reader + "chart.png").status_code, 200)
            else:
                self.assertEqual(resource.content, self.pdf)
                self.assertIn("application/pdf", resource.headers["content-type"])
                self.assertEqual(self.client.get(reader + "chart.png").status_code, 404)

    def test_ai_fallback_stale_sources_and_library_scope(self):
        self.post("/packages/from-library", {"material_id": 806}, status=403)
        async def change_source(*args, **kwargs):
            with get_db_connection() as conn:
                self.seed(conn, 808, "追加任务.md", b"another task")
            return {}
        with patch.object(project_topics, "_call_ai_chat", side_effect=change_source):
            self.post("/packages/from-library", {"material_id": 801}, status=409)
        with patch.object(project_topics, "_call_ai_chat", side_effect=HTTPException(503, "offline")):
            result = self.post("/packages/from-library", {"material_id": 801})
        self.assertEqual(result["recognition"]["method"], "rules")
        self.assertFalse(result["package"]["mapping_confirmed"])
        self.assertEqual({t["entry"]: t.get("group_index") for t in result["package"]["topics"]},
                         {"group1.md": 1, "group2.pdf": 2, "追加任务.md": None})
        titles = {t["entry"]: t["title"] for t in result["package"]["topics"]}
        self.assertEqual((titles["group1.md"], titles["group2.pdf"]), ("First group", "Second group requirements"))
        with patch.object(project_topics, "_call_ai_chat", side_effect=HTTPException(503, "offline")):
            single = self.post("/packages/from-library", {"material_id": 803})["package"]
        self.assertEqual(([t["entry"] for t in single["topics"]], single["manifest"]["home"]), (["group1.md"], "main.html"))
        self.assertIn("chart.png", [f["path"] for f in single["files"]])

    def test_retry_ai_proposes_new_draft_without_replacing_teacher_mapping(self):
        endpoint = "/packages/from-library"
        selection = {"material_id": 801}
        with patch.object(project_topics, "_call_ai_chat", side_effect=HTTPException(503, "offline")):
            initial = self.post(endpoint, selection)["package"]
        manifest = initial["manifest"]
        manifest["topics"][0]["title"] = "教师已校订"
        confirmed = self.post(f"/packages/{initial['id']}/map", {"manifest": manifest})["package"]
        with patch.object(project_topics, "_call_ai_chat", side_effect=HTTPException(504, "timeout")):
            cached = self.post(endpoint, {**selection, "retry_ai": True})
        self.assertEqual((cached["package"]["id"], cached["recognition"]["method"]), (confirmed["id"], "cached"))
        async def recognize(prompt, message, **kwargs):
            docs = {c["path"]: c["id"] for c in json.loads(message)}
            return {"home": docs["main.html"], "topics": [{"entry": docs["group1.md"], "title": "AI 新建议"}]}
        with patch.object(project_topics, "_call_ai_chat", side_effect=recognize):
            newer = self.post(endpoint, {**selection, "retry_ai": True})["package"]
        self.assertFalse(newer["mapping_confirmed"])
        self.assertNotEqual(newer["id"], confirmed["id"])
        self.assertEqual(newer["topics"][0]["title"], "AI 新建议")
        self.assertEqual(self.post(endpoint, selection)["package"], confirmed)

    def test_ambiguous_groups_and_malformed_suggestions_remain_editable(self):
        docs = [{"id": i, "path": p} for i,p in enumerate(["main.pdf", "第十二组.md", "group12.html"], 1)]
        source = {"key": "learning-material-1", "version": "test", "title": "课程"}
        manifest, recognition = library.recognition_manifest(source, docs, {"home": 1, "topics": [{"entry": 404}]})
        self.assertEqual(recognition["method"], "rules")
        self.assertEqual(manifest["home"], "main.pdf")
        self.assertEqual(len(manifest["topics"]), 2)
        self.assertTrue(all(t.get("group_index") is None for t in manifest["topics"]))
