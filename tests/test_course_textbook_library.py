"""Course and textbook library behavior on an isolated teacher account."""
import re
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from classroom_app.dependencies import get_current_user
from classroom_app.routers.manage_parts import base_resource_modes
from classroom_app.routers.ui_parts import manage_pages_library as library
from tests.test_agent_platform_writes import PlatformWriteFixture


class CourseTextbookLibraryTests(PlatformWriteFixture):
    def setUp(self):
        super().setUp()
        self.conn.execute("UPDATE teachers SET school_code='gxufl', department='网络工程系' WHERE id=7")
        self.app = FastAPI()
        self.app.include_router(library.router)
        self.app.include_router(base_resource_modes.router, prefix="/api/manage")
        self.app.dependency_overrides[get_current_user] = lambda: self.teacher
        self.enterContext(patch.object(library, "get_db_connection", self.connection))
        self.enterContext(patch.object(base_resource_modes, "get_db_connection", self.connection))
        self.enterContext(patch("classroom_app.services.user_ui_preferences_service.get_db_connection", self.connection))
        self.enterContext(patch("classroom_app.services.user_ui_preferences_service.get_ui_preferences", return_value={}))
        self.client = self.enterContext(TestClient(self.app))

    def course(self, key, *, teacher=7, scope="private", school="gxufl", term=None):
        self.conn.execute("""INSERT INTO courses
            (id,name,created_by_teacher_id,owner_user_pk,scope_level,school_code,department,total_hours,updated_at)
            VALUES (?,?,?,?,?,?,'网络工程系',2,'2026-01-01')""",
            (key, f"Course {key}", teacher, teacher, scope, school))
        self.conn.execute("""INSERT INTO course_lessons
            (course_id,order_index,title,content,section_count) VALUES (?,1,'Lecture',?,2)""",
            (key, term or f"Detailed content {key}"))

    def book(self, key, *, teacher=7, scope="private", school="gxufl", term=""):
        self.conn.execute("""INSERT INTO textbooks
            (id,teacher_id,owner_user_pk,scope_level,school_code,department,title,authors_json,
             publisher,introduction,catalog_text,attachment_path,attachment_name,updated_at)
            VALUES (?,?,?,?,?,'网络工程系',?,'["Author"]','Publisher','Introduction',?,
                    'INTERNAL_STORAGE_PATH','notes.txt','2026-01-01')""",
            (key, teacher, teacher, scope, school, f"Book {key}", ("Full chapter. " * 30) + term))

    def list_courses(self, **params):
        response = self.client.get("/manage/library/courses/list", params=params)
        self.assertEqual(200, response.status_code)
        self.assertEqual("private, no-store", response.headers["cache-control"])
        return response.json()

    def test_course_paging_membership_full_search_and_permissions(self):
        for key in range(101, 126):
            self.course(key)
        self.course(126, teacher=8, scope="department", school="secondary", term="Hidden lecture keyword")
        self.course(127, teacher=8, term="Hidden lecture keyword")
        self.conn.execute("""INSERT INTO teacher_organization_memberships
            (teacher_id,school_code,school_name,department,is_active)
            VALUES (7,'secondary','校区','网工',1)""")
        self.conn.commit()
        ids = []
        for page_number, expected_size in ((1, 12), (2, 12), (99, 3)):
            result = self.list_courses(page=page_number)
            self.assertEqual((27, 27, 3), (result["total"], result["matched"], result["pages"]))
            page_ids = re.findall(r'aria-label="课程 Course(?: (\d+))?"', result["html"])
            self.assertEqual(expected_size, len(page_ids))
            ids.extend(page_ids)
        self.assertEqual(27, len(set(ids)))
        self.assertEqual(1, self.list_courses(status="active")["matched"])
        classified = self.list_courses(status="complete", group="department")
        self.assertEqual({"department:网络工程系": 26}, classified["groups"])
        shared = self.list_courses(q="HIDDEN lecture KEYWORD")
        self.assertEqual(1, shared["matched"])
        self.assertIn('data-resource-id="126"', shared["html"])
        self.assertIn('href="/manage/teaching/offerings?course_id=126"', shared["html"])
        self.assertNotIn('data-action="edit-course"', shared["html"])
        self.assertNotIn('data-action="delete-course"', shared["html"])
        details = self.client.get("/api/manage/courses/126/content").json()["content"]
        self.assertFalse(details["permissions"]["can_manage"])
        self.assertEqual("Hidden lecture keyword", details["lessons"][0]["content"])
        self.conn.execute("UPDATE teacher_organization_memberships SET is_active=0 WHERE teacher_id=7")
        self.assertEqual(0, self.list_courses(q="Hidden lecture keyword")["matched"])
        self.assertEqual(404, self.client.get("/api/manage/courses/126/content").status_code)
        self.app.dependency_overrides[get_current_user] = lambda: self.student
        self.assertEqual(403, self.client.get("/manage/library/courses/list").status_code)

    def test_first_pages_omit_full_content_and_course_queries_are_batched(self):
        self.course(101, term="OFF_PAGE_LESSON_BODY")
        self.book(101, term="OFF_PAGE_BOOK_BODY")
        queries = []
        self.conn.set_trace_callback(queries.append)
        self.addCleanup(self.conn.set_trace_callback, None)
        initial = self.client.get("/manage/library/courses")
        self.assertEqual(200, initial.status_code)
        single_count = len(queries)
        for key in range(102, 152):
            self.course(key)
            self.book(key)
        self.conn.commit()
        queries.clear()
        response = self.client.get("/manage/library/courses")
        self.assertEqual(200, response.status_code)
        self.assertEqual(12, response.text.count('class="lq-surface academic-resource-card course-card"'))
        self.assertNotIn("OFF_PAGE_LESSON_BODY", response.text)
        self.assertNotIn("OFF_PAGE_BOOK_BODY", response.text)
        self.assertNotIn("INTERNAL_STORAGE_PATH", response.text)
        self.assertEqual(single_count, len(queries))
        self.assertFalse(any("calendar_days" in query for query in queries))
        self.assertTrue(all("tb.catalog_text" not in query for query in queries))
        response = self.client.get("/manage/library/textbooks")
        self.assertEqual(200, response.status_code)
        self.assertNotIn("OFF_PAGE_BOOK_BODY", response.text)
        self.assertNotIn("INTERNAL_STORAGE_PATH", response.text)
        self.assertIn("Book 151", response.text)

    def test_course_keyword_search_checks_shared_materials_once(self):
        for key in range(101, 141):
            self.course(key)
            scope = "school" if key % 2 else "private"
            self.conn.execute("""INSERT INTO course_materials
                (id,teacher_id,name,material_path,node_type,preview_type,scope_level,school_code)
                VALUES (?,8,?,?,'file','markdown',?,'gxufl')""",
                (key, f"Bound reference {key}", f"course-{key}.md", scope))
            self.conn.execute("UPDATE course_lessons SET learning_material_id=? WHERE course_id=?", (key, key))
        self.conn.commit()
        sql = []
        self.conn.set_trace_callback(sql.append)
        self.addCleanup(self.conn.set_trace_callback, None)
        result = self.list_courses(q="bound reference")
        self.assertEqual(20, result["matched"])
        self.assertEqual(1, sum("AS is_super_admin" in query for query in sql))
        self.assertEqual(1, sum("FROM teacher_organization_memberships" in query for query in sql))
        self.assertEqual(0, self.list_courses(q="Bound reference 102")["matched"])

    def test_textbook_search_reads_full_catalog_and_rechecks_visibility(self):
        self.book(101, term="First NeedLE")
        self.book(102, teacher=8, scope="school", term="Second NEEDLE")
        self.book(103, teacher=8, term="Private NEEDLE")
        self.book(104, teacher=8, scope="school", school="other", term="Private NEEDLE")
        self.conn.commit()
        url = "/manage/library/textbooks/search"
        response = self.client.get(url, params={"q": "nEedLe"})
        self.assertEqual("private, no-store", response.headers["cache-control"])
        self.assertEqual([101, 102], sorted(response.json()["ids"]))
        self.assertEqual([101, 102], sorted(self.client.get(url, params={"q":"publisher author introduction"}).json()["ids"]))
        detail = self.client.get("/api/manage/textbooks/102/content").json()["content"]
        self.assertFalse(detail["permissions"]["can_manage"])
        self.assertIn("Second NEEDLE", detail["catalog_text"])
        self.assertEqual("/api/manage/textbooks/102/attachment", detail["attachment"]["download_url"])
        self.conn.execute("UPDATE textbooks SET scope_level='private' WHERE id=102")
        self.assertEqual([101], self.client.get(url, params={"q": "needle"}).json()["ids"])
        self.assertEqual(404, self.client.get("/api/manage/textbooks/102/content").status_code)
        self.app.dependency_overrides[get_current_user] = lambda: self.student
        self.assertEqual(403, self.client.get(url, params={"q": "needle"}).status_code)
