import json
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from classroom_app.db.postgres_indexes import collect_postgres_index_statements
from classroom_app.dependencies import get_current_user
from classroom_app.routers import ai
from classroom_app.routers.ui_parts import exam_pages
from classroom_app.services.exam_generation_recovery_service import repair_completed_exam_generation_tasks
from classroom_app.services.exam_paper_library_service import attach_exam_library_usages, load_exam_library
from tests.test_agent_platform_writes import PlatformWriteFixture


class ExamPaperLibraryTests(PlatformWriteFixture):
    def test_generation_poll_only_returns_own_status_fields(self):
        chosen = "00000000-0000-4000-8000-000000000001"
        self.paper(chosen)
        self.paper("other", owner=8)
        self.conn.execute("UPDATE exam_papers SET ai_gen_status='pending', status='generating'")
        app = FastAPI()
        app.include_router(ai.router)
        app.dependency_overrides[get_current_user] = lambda: self.teacher
        with patch.object(ai, "get_db_connection", self.connection), TestClient(app) as client:
            listing = client.get("/api/ai/exam/papers/generating")
            self.assertEqual(200, listing.status_code)
            papers = listing.json()["papers"]
            self.assertEqual([chosen], [paper["id"] for paper in papers])
            self.assertEqual({"id", "title", "ai_gen_status", "ai_gen_error", "created_at", "updated_at"}, set(papers[0]))
            detail = client.get(f"/api/ai/exam/paper/{chosen}/status")
            self.assertEqual(200, detail.status_code)
            self.assertEqual("pending", detail.json()["paper"]["ai_gen_status"])
            self.assertNotIn("questions_json", detail.json()["paper"])

    def test_fragment_returns_only_requested_authorized_cards_and_checks_batch_limit(self):
        self.paper("first", questions='{"pages":[],"answer":"SYNTHETIC_PRIVATE_ANSWER"}')
        self.paper("second")
        self.paper("other-private", owner=8)
        app = FastAPI()
        app.include_router(exam_pages.router)
        app.dependency_overrides[get_current_user] = lambda: self.teacher
        url = "/manage/library/exams/cards"
        with patch.object(exam_pages, "get_db_connection", self.connection), TestClient(app) as client:
            response = client.get(url, params={"id": ["second", "other-private", "first", "second"]})
            self.assertEqual(200, response.status_code)
            self.assertEqual("private, no-store", response.headers["cache-control"])
            self.assertEqual(2, response.text.count("data-paper-id="))
            self.assertLess(response.text.index('data-paper-id="second"'), response.text.index('data-paper-id="first"'))
            self.assertNotIn("other-private", response.text)
            self.assertNotIn("SYNTHETIC_PRIVATE_ANSWER", response.text)
            self.assertEqual(422, client.get(url).status_code)
            too_many = ["first"] * (exam_pages.EXAM_LIBRARY_PAGE_SIZE + 1)
            self.assertEqual(422, client.get(url, params={"id": too_many}).status_code)
            app.dependency_overrides[get_current_user] = lambda: self.student
            self.assertEqual(403, client.get(url, params={"id": "first"}).status_code)

    def paper(self, key, *, owner=7, scope="private", school="gxufl", department="", questions="{}"):
        self.conn.execute("""
            INSERT INTO exam_papers
                (id, title, teacher_id, owner_role, owner_user_pk, scope_level, school_code,
                 department, questions_json, exam_config_json, updated_at)
            VALUES (?, ?, ?, 'teacher', ?, ?, ?, ?, ?, 'private configuration', '2026-01-01')
        """, (key, key, owner, owner, scope, school, department, questions))

    def test_catalog_authority_is_loaded_once_and_hidden_content_is_not_read(self):
        self.conn.execute("UPDATE teachers SET school_code='gxufl', department='网络工程系' WHERE id=7")
        for index in range(78):
            self.paper(f"public-{index:02d}", owner=8, scope="department", department="网工")
        self.paper("other-school", owner=8, scope="school", school="another")
        self.paper("other-department", owner=8, scope="department", department="软件工程")
        self.paper("other-private", owner=8)
        self.paper("personal", owner=7)
        self.conn.execute("""INSERT INTO learning_stage_exam_attempts
            (class_offering_id, student_id, stage_key, exam_paper_id) VALUES (40,7,'s','personal')""")
        self.conn.commit()
        queries = []
        self.conn.set_trace_callback(queries.append)
        self.addCleanup(self.conn.set_trace_callback, None)
        papers, admin = load_exam_library(self.conn, 7)
        self.assertFalse(admin)
        self.assertEqual([f"public-{i:02d}" for i in range(78)], [p["id"] for p in papers])
        self.assertTrue(all(not p["can_manage"] for p in papers))
        self.assertEqual(1, sum("AS is_super_admin" in sql for sql in queries))
        self.assertEqual(1, sum("FROM teacher_organization_memberships" in sql for sql in queries))
        contents = [sql for sql in queries if "ep.questions_json" in sql]
        self.assertEqual(3, len(contents))
        self.assertTrue(all("other-" not in sql and "'personal'" not in sql for sql in contents))
        self.assertFalse(any("UPDATE" in sql.upper().split() for sql in queries))
        self.assertTrue(all("questions_json" not in p and "exam_config_json" not in p for p in papers))
        self.assertFalse(any("ordinary_grade_usages" in p for p in papers))
        self.conn.execute("UPDATE teachers SET is_super_admin=1 WHERE id=7")
        for active in (1, 0):
            self.conn.execute("UPDATE teachers SET is_active=? WHERE id=7", (active,))
            subset, admin = load_exam_library(self.conn, 7, paper_ids=["personal", "other-private", "public-01"])
            self.assertEqual(bool(active), admin)
            self.assertEqual((["other-private"] if active else []) + ["public-01"], [p["id"] for p in subset])

    def test_membership_revocation_between_card_requests_is_effective(self):
        self.conn.execute("""
            INSERT INTO teacher_organization_memberships
                (teacher_id, school_code, school_name, department, is_active)
            VALUES (7, 'other', '校区', '网工', 1)
        """)
        self.paper("shared", owner=8, scope="department", school="other", department="网络工程系")
        self.assertEqual(["shared"], [p["id"] for p in load_exam_library(self.conn, 7)[0]])
        self.conn.execute("UPDATE teacher_organization_memberships SET is_active=0 WHERE teacher_id=7")
        self.assertEqual([], load_exam_library(self.conn, 7, paper_ids=["shared"])[0])

    def test_stage_paper_exclusion_is_indexed_in_both_schema_paths(self):
        plans = self.conn.execute("""EXPLAIN QUERY PLAN SELECT id FROM exam_papers ep
            WHERE NOT EXISTS (SELECT 1 FROM learning_stage_exam_attempts s WHERE s.exam_paper_id=ep.id)""")
        self.assertTrue(any("idx_learning_stage_attempt_paper" in row["detail"] for row in plans))
        self.assertIn("CREATE INDEX IF NOT EXISTS idx_learning_stage_attempt_paper ON learning_stage_exam_attempts (exam_paper_id)",
                      collect_postgres_index_statements())

    def test_legacy_metrics_and_ready_recovery(self):
        questions = {"pages": [{"questions": [
            {"type": "radio", "score": "1.5"}, {"type": "radio", "points": 2},
            {"type": "analysis", "grading": {"points": 3}}, {"type": "text", "max_score": 4},
        ]}]}
        self.paper("legacy", questions=json.dumps(questions))
        self.paper("draft", questions="{broken")
        self.conn.execute("UPDATE exam_papers SET status='generating', ai_gen_status='completed' WHERE id='legacy'")
        self.conn.execute("UPDATE exam_papers SET tags_json='{}' WHERE id='legacy'")
        papers, _ = load_exam_library(self.conn, "7", paper_ids=["legacy", "draft"])
        paper, draft = papers
        self.assertEqual(("ready", "ai", True), (paper["status"], paper["source_type"], paper["can_manage"]))
        self.assertTrue(paper["is_owned"])
        self.assertEqual((1, 4, 10.5, "mixed"), (paper["page_count"], paper["question_count"], paper["total_points"], paper["question_profile"]))
        self.assertEqual({"radio": 2, "analysis": 1, "text": 1}, paper["question_type_counts"])
        self.assertEqual([], paper["tags_json"])
        self.assertEqual(("draft", "empty", 0), (draft["status"], draft["question_profile"], draft["total_points"]))
        self.assertEqual("generating", self.conn.execute("SELECT status FROM exam_papers WHERE id='legacy'").fetchone()[0])
        self.assertEqual(1, repair_completed_exam_generation_tasks(self.conn))
        self.assertEqual(0, repair_completed_exam_generation_tasks(self.conn))
        self.assertEqual("ready", self.conn.execute("SELECT status FROM exam_papers WHERE id='legacy'").fetchone()[0])

    def test_card_tasks_remain_teacher_scoped_and_counts_omit_personal_attempts(self):
        self.paper("selected")
        self.paper("off-page")
        self.conn.execute("INSERT INTO classes(id,name,created_by_teacher_id) VALUES (31,'Other',8)")
        self.conn.execute("INSERT INTO class_offerings(id,course_id,class_id,teacher_id) VALUES (41,20,31,8)")
        self.conn.executemany("""INSERT INTO assignments
            (id,title,course_id,class_offering_id,exam_paper_id,assessment_kind,assessment_kind_version)
            VALUES (?, 'Test', 20, ?, ?, 'midterm', 3)""",
            [(1, 40, "selected"), (2, 41, "selected"), (3, 40, "selected"), (4, 40, "off-page")])
        self.conn.execute("""INSERT INTO learning_stage_exam_attempts
            (class_offering_id, student_id, stage_key, assignment_id) VALUES (40,7,'s',3)""")
        papers, _ = load_exam_library(self.conn, 7, paper_ids=["selected"])
        attach_exam_library_usages(self.conn, 7, papers)
        self.assertEqual(2, papers[0]["assigned_count"])
        usages = papers[0]["ordinary_grade_usages"]
        self.assertEqual([(1, "midterm", 3)], [(u["assignment_id"], u["assessment_kind"], u["assessment_kind_version"]) for u in usages])
