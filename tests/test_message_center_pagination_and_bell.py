from __future__ import annotations

import gc
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from classroom_app.app import app
from classroom_app.database import get_db_connection
from classroom_app.dependencies import get_current_user
from classroom_app.db.schema_blog_closed_loop import ensure_blog_closed_loop_schema
from classroom_app.services import email_notification_service as mail
from classroom_app.services import notification_preferences as preferences
from classroom_app.services.message_bell_policy import message_bell_policy
from classroom_app.services.message_center_service import (
    _build_notification_payload,
    _insert_notification,
    create_private_message,
    get_message_center_summary,
    get_visible_categories,
)
from tests.sqlite_database_fixture import isolated_sqlite_database


def _fake_request(path: str, query: str = ""):
    return SimpleNamespace(
        url=SimpleNamespace(path=path, query=query),
        query_params=dict(pair.split("=", 1) for pair in query.split("&") if "=" in pair),
    )


def _seed_bell_and_messages_fixture():
    questions = {
        "pages": [
            {
                "name": "测验页",
                "questions": [
                    {"id": "q1", "type": "textarea", "text": "简述分页的意义。", "points": 10},
                ],
            }
        ]
    }
    with get_db_connection() as conn:
        conn.execute(
            """INSERT INTO teachers
               (id, name, email, hashed_password, is_active, is_super_admin, school_code, school_name)
               VALUES (1, '张海林', 'teacher@example.test', 'unused-hash', 1, 0, 'demo', '演示学院')"""
        )
        conn.execute("INSERT INTO classes (id, name, created_by_teacher_id) VALUES (1, '计算机2601班', 1)")
        conn.execute("INSERT INTO courses (id, name, created_by_teacher_id) VALUES (1, '工程实践', 1)")
        conn.execute("INSERT INTO class_offerings (id, class_id, course_id, teacher_id) VALUES (1, 1, 1, 1)")
        conn.execute(
            """INSERT INTO class_offering_class_links
               (offering_id, class_id, teacher_id, is_primary, source)
               VALUES (1, 1, 1, 1, 'manual')"""
        )
        conn.execute(
            """INSERT INTO students (id, student_id_number, name, class_id, enrollment_status)
               VALUES (1, '20260001', '陈同学', 1, 'active')"""
        )
        conn.execute(
            """INSERT INTO exam_papers (id, teacher_id, title, questions_json, status, owner_role, scope_level)
               VALUES ('paper-1', 1, '单元测试卷', ?, 'published', 'teacher', 'private')""",
            (json.dumps(questions, ensure_ascii=False),),
        )
        conn.execute(
            """INSERT INTO assignments
               (id, course_id, class_offering_id, title, requirements_md, status, created_at, due_at)
               VALUES (1, 1, 1, '实验作业一', '按要求提交。', 'published', '2026-12-01T10:00:00', '2099-01-01T00:00:00')"""
        )
        conn.execute(
            """INSERT INTO assignments
               (id, course_id, class_offering_id, exam_paper_id, title, status, created_at, due_at)
               VALUES (2, 1, 1, 'paper-1', '期末测验', 'published', '2026-12-02T10:00:00', '2099-01-01T00:00:00')"""
        )
        conn.execute(
            """INSERT INTO submissions
               (id, assignment_id, student_pk_id, student_name, status, answers_json, submitted_at)
               VALUES (1, 1, 1, '陈同学', 'submitted', '{}', '2026-12-03T11:00:00')"""
        )
        conn.commit()


class MessageBellPolicyTests(unittest.TestCase):
    def test_visibility_matrix_hides_student_exam_and_assignment_pages_only(self):
        student = {"id": 1, "role": "student", "name": "陈同学"}
        teacher = {"id": 1, "role": "teacher", "name": "张海林"}

        hidden_for_student = [
            "/assignment/1",
            "/assignment/1/wrong-summary",
            "/assignments/1",
            "/exam/take/2",
            "/exams/2",
            "/exam-papers/paper-1",
            "/submission/1",
            "/submissions/1",
        ]
        visible_for_student = [
            "/dashboard",
            "/classroom/1",
            "/blog",
            "/profile",
            "/profile?section=notifications",
            "/resume",
            "/games",
            "/learning-path",
        ]

        for path in hidden_for_student:
            with self.subTest(role="student", path=path):
                policy = message_bell_policy(student, _fake_request(path))
                self.assertFalse(policy["allowed"])
                self.assertEqual(policy["reason"], "student_assessment_page")

        for path in visible_for_student:
            with self.subTest(role="student", path=path):
                clean_path = path.split("?", 1)[0]
                policy = message_bell_policy(student, _fake_request(clean_path))
                self.assertTrue(policy["allowed"])
                self.assertEqual(policy["notifications_href"], "/profile?section=notifications#profile-message-center")
                self.assertEqual(policy["private_href"], "/profile?section=private&tab=private_message#profile-message-center")

        for path in hidden_for_student + visible_for_student + ["/manage/me/notifications", "/manage/teaching/classes"]:
            with self.subTest(role="teacher", path=path):
                clean_path = path.split("?", 1)[0]
                policy = message_bell_policy(teacher, _fake_request(clean_path))
                self.assertTrue(policy["allowed"])
                self.assertEqual(policy["notifications_href"], "/manage/me/notifications#profile-message-center")
                self.assertEqual(policy["private_href"], "/manage/me/private?tab=private_message#profile-message-center")

        self.assertFalse(message_bell_policy(None, _fake_request("/dashboard"))["allowed"])
        self.assertFalse(message_bell_policy(teacher, _fake_request("/dashboard", "embedded=1"))["allowed"])


class MessageCenterPaginationAndBellApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(isolated_sqlite_database())
        _seed_bell_and_messages_fixture()
        cls.addClassCleanup(gc.collect)

    def setUp(self):
        with get_db_connection() as conn:
            conn.execute("DELETE FROM email_outbox")
            conn.execute("DELETE FROM teacher_email_configs")
            conn.execute("DELETE FROM user_notification_preferences")
            conn.execute("DELETE FROM message_center_notifications")
            conn.execute("DELETE FROM private_messages")
            conn.commit()
        self.teacher = {"id": 1, "role": "teacher", "name": "张海林"}
        self.student = {"id": 1, "role": "student", "name": "陈同学", "student_id_number": "20260001", "class_id": 1}
        self._active_user = self.teacher
        app.dependency_overrides[get_current_user] = lambda: self._active_user
        self.addCleanup(app.dependency_overrides.pop, get_current_user, None)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def preference(self, key, enabled=True, mode="normal"):
        return self.client.put("/api/message-center/preferences",
                               json={"event_key": key, "enabled": enabled, "mode": mode})

    def notice(self, conn, category, ref="", role="teacher", title="消息"):
        return _insert_notification(conn, _build_notification_payload(
            recipient_role=role, recipient_user_pk=1, category=category, title=title,
            ref_type=category, ref_id=f"{ref}:12:created", body_preview="内容不得出现在订阅邮件里",
        ))

    def test_preview_uses_full_history_exact_type_and_role_without_marking_read(self):
        with get_db_connection() as conn:
            for kind in ("login_attendance_appeal", "smart_attendance_appeal", "submission_withdraw",
                         "submission_correction", "grading_appeal", "submissionXcorrection"):
                self.notice(conn, "approval_workflow", kind, title=kind)
            self.notice(conn, "submission", role="student")
            self.notice(conn, "assignment", role="student", title="学生作业")
            self.notice(conn, "grading_result", role="student", title="批改结果")
            for i in range(8):
                self.notice(conn, "submission", title=str(i))
            conn.commit()

        def titles(key):
            return [item["title"] for item in self.client.get("/api/message-center/preview",
                                                             params={"filter": key}).json()["items"]]
        self.assertEqual(titles("return"), ["submission_correction", "submission_withdraw"])
        self.assertEqual(titles("appeal"), ["smart_attendance_appeal", "login_attendance_appeal"])
        self.assertEqual(titles("work"), ["7", "6", "5", "4", "3"])
        self.assertEqual(self.client.get("/api/message-center/preview?filter=invalid").status_code, 400)
        with get_db_connection() as conn:
            summary = get_message_center_summary(conn, self.teacher)
            self.assertEqual(summary["unread_total"], 14)
            self.assertEqual(summary["bell_unread_counts"], {
                "all": 14, "return": 2, "appeal": 2, "work": 8, "grading": 0, "private_message": 0,
            })
            self.assertEqual(get_message_center_summary(conn, self.student)["bell_unread_counts"], {
                "all": 3, "return": 0, "appeal": 0, "work": 1, "grading": 1, "private_message": 0,
            })
            conn.execute("UPDATE message_center_notifications SET read_at='today' WHERE title != '0'")
            conn.commit()
        self.assertEqual(titles("work"), ["0"])
        with get_db_connection() as conn:
            conn.execute("UPDATE message_center_notifications SET read_at='today'")
            conn.commit()
        self.assertEqual(titles("work"), ["7", "6", "5", "4", "3"])
        self._active_user = self.student
        self.assertEqual(titles("work"), ["学生作业"])
        self.assertEqual(titles("grading"), ["批改结果"])
        self.assertEqual(titles("return"), [])

    def test_bell_batch_uses_only_displayed_unread_ids_and_keeps_new_arrivals(self):
        url = "/api/message-center/preview/read"
        with get_db_connection() as conn:
            for i in range(45):
                self.notice(conn, "submission", title=str(i))
            other = self.notice(conn, "assignment", role="student")
            appeal = self.notice(conn, "approval_workflow", "smart_attendance_appeal")
            budget = self.notice(conn, "ai_feedback")
            conn.execute("UPDATE message_center_notifications SET ref_type='ai_budget_overage' WHERE id=?", (budget,))
            conn.commit()

        preview = self.client.get("/api/message-center/preview?filter=work").json()
        self.assertEqual(preview["unread_count"], 45)
        ids = [item["id"] for item in preview["items"]]
        for invalid in ([], ids + [other], [True], ["2"], [-1], [2**64]):
            self.assertIn(self.client.post(url, json={"filter": "work", "notification_ids": invalid}).status_code,
                          (400, 422))
        self.assertEqual(self.client.post(url, json={"filter": "unknown", "notification_ids": ids}).status_code, 400)
        with get_db_connection() as conn:
            counts = get_message_center_summary(conn, self.teacher)["bell_unread_counts"]
            self.assertEqual((counts["work"], counts["grading"], counts["all"]), (45, 0, 47))
            self.notice(conn, "submission", title="刚刚收到")
            conn.commit()
        data = {"filter": "work", "notification_ids": ids}
        first = self.client.post(url, json=data).json()
        self.assertEqual(first["updated_count"], 5)
        self.assertEqual(first["summary"]["bell_unread_counts"]["work"], 41)
        self.assertEqual([item["title"] for item in first["preview"]["items"]], ["刚刚收到", "39", "38", "37", "36"])
        self.assertEqual(self.client.post(url, json=data).json()["updated_count"], 0)
        for kind, wrong in [("all", other), ("return", appeal), ("grading", budget)]:
            result = self.client.post(url, json={"filter": kind, "notification_ids": [wrong]}).json()
            self.assertEqual(result["updated_count"], 0)
        self.assertEqual(result["summary"]["bell_unread_counts"]["appeal"], 1)

    def test_bell_counts_share_existing_summary_queries_on_large_inbox(self):
        with get_db_connection() as conn:
            conn.executemany("""
                INSERT INTO message_center_notifications
                    (recipient_identity, recipient_role, recipient_user_pk, category, title, read_at)
                VALUES ('teacher:1', 'teacher', 1, 'submission', '作业', ?)
            """, [(None if i < 45 else "2026-12-01",) for i in range(5294)])
            statements = []
            conn.set_trace_callback(statements.append)
            try:
                summary = get_message_center_summary(conn, self.teacher)
            finally:
                conn.set_trace_callback(None)
            self.assertEqual(len(statements), 2)
            self.assertEqual(summary["bell_unread_counts"]["work"], 45)
            self.assertEqual(summary["notification_total_count"], 5294)

    def test_bell_batch_syncs_only_matching_private_messages_and_recovers_latest(self):
        with get_db_connection() as conn, patch("classroom_app.services.message_center_service.PRIVATE_MESSAGE_RATE_LIMIT", 6):
            for i in range(6):
                create_private_message(conn, self.student, contact_identity="teacher:1",
                                       content=str(i), class_offering_id=1, system_support=True)
            conn.commit()
        summary = self.client.get("/api/message-center/summary?include_private=false").json()["summary"]
        self.assertEqual(summary["bell_unread_counts"]["private_message"], 6)
        preview = self.client.get("/api/message-center/preview?filter=private_message").json()
        latest = [item["id"] for item in preview["items"]]
        for remaining in [1, 0]:
            result = self.client.post("/api/message-center/preview/read", json={
                "filter": "all", "notification_ids": [item["id"] for item in preview["items"]],
            }).json()
            self.assertEqual(result["summary"]["bell_unread_counts"]["private_message"], remaining)
            self.assertEqual(len(result["recent_unread"]), remaining)
            with get_db_connection() as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM private_messages WHERE read_at IS NULL").fetchone()[0],
                                 remaining)
            preview = result["preview"]
        self.assertFalse(preview["unread"])
        self.assertEqual([item["id"] for item in preview["items"]], latest)
        self.assertTrue(all(not item["is_unread"] for item in preview["items"]))

    def test_every_visible_category_is_configurable_once_per_role(self):
        for user in (self.student, self.teacher):
            self._active_user = user
            response = self.client.get("/api/message-center/preferences")
            self.assertIn("no-store", response.headers["Cache-Control"])
            groups = response.json()["groups"]
            keys = [event["key"] for group in groups for event in group["events"]]
            self.assertEqual(len(keys), len(set(keys)))
            self.assertEqual(len(groups[-1]["events"]), 15)
            for category in get_visible_categories(user["role"]):
                if category != "all" and not category.startswith("blog_"):
                    self.assertIn(category, keys)
            response = self.client.put("/api/message-center/preferences",
                                       json={"event_key": "blog.follow", "enabled": False})
            saved = {item["key"]: item["enabled"] for item in response.json()["events"]}
            self.assertFalse(saved["blog.follow"])

    def test_private_switch_mutes_future_cards_without_losing_conversation(self):
        self.assertEqual(self.preference("private_message", False).status_code, 200)
        with get_db_connection() as conn:
            create_private_message(conn, self.student, contact_identity="teacher:1",
                                   content="保留原始对话", class_offering_id=1, system_support=True)
            conn.commit()
            self.assertEqual(get_message_center_summary(conn, self.teacher)["private_unread_total"], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM private_messages "
                                          "WHERE recipient_identity='teacher:1'").fetchone()[0], 1)
        self.assertEqual(self.preference("private_message", True).status_code, 200)
        self.assertEqual(self.client.get("/api/message-center/preview?filter=private_message").json()["items"], [])

    def test_notification_modes_are_scoped_and_switch_only_edits_keep_the_mode(self):
        for key in ("seen:blog.following", "social-popup:dm", "assignment", "unknown"):
            self.assertEqual(self.preference(key).status_code, 400)
        self.assertEqual(self.preference("return", mode="bad").status_code, 400)
        self.assertEqual(self.preference("return", False, "strong").status_code, 200)
        self.assertEqual(self.preference("appeal", mode="silent").status_code, 200)
        with get_db_connection() as conn:
            self.assertFalse(self.notice(conn, "approval_workflow", "submission_correction"))
            self.assertTrue(self.notice(conn, "approval_workflow", "login_attendance_appeal"))
            self.assertTrue(self.notice(conn, "approval_workflow", "submission_correction", role="student"))
            conn.commit()
        result = self.client.get("/api/message-center/summary").json()
        self.assertEqual(result["summary"]["all_unread_total"], 1)
        self.assertEqual(result["latest_unread"]["metadata"]["delivery_mode"], "silent")
        self.assertEqual(result["latest_unread"]["severity"], "important")
        self.client.put("/api/message-center/preferences", json={"event_key": "return", "enabled": True})
        events = self.client.get("/api/message-center/preferences").json()["groups"][0]["events"]
        self.assertEqual(events[0]["mode"], "strong")
        self._active_user = self.student
        self.assertEqual(self.preference("submission").status_code, 400)
        self.assertEqual(self.preference("assignment", mode="strong").status_code, 200)
        self.assertEqual(self.preference("blog.moderation", False).status_code, 200)

    def test_legacy_preferences_upgrade_twice_preserves_switch_and_batch_lookup(self):
        with get_db_connection() as conn:
            conn.execute("ALTER TABLE user_notification_preferences DROP COLUMN delivery_mode")
            conn.execute("""INSERT INTO user_notification_preferences (identity, event_key, enabled, updated_at)
                            VALUES ('student:1','blog.follow',0,'today')""")
            for _ in range(2):
                ensure_blog_closed_loop_schema(conn, engine="sqlite")
            original = conn.execute("SELECT enabled, delivery_mode FROM user_notification_preferences").fetchone()
            self.assertEqual(tuple(original), (0, "auto"))
            preferences.save_preference(conn, "student:2", "assignment", True, "silent")
            preferences.save_preference(conn, "student:3", "assignment", False, "strong")
            statements = []
            conn.set_trace_callback(statements.append)
            try:
                modes = preferences.modes_for(conn, (f"student:{i}" for i in range(1, 201)), "assignment")
            finally:
                conn.set_trace_callback(None)
            self.assertEqual(modes, {"student:2": "silent", "student:3": "off"})
            self.assertEqual(len(statements), 1)
            conn.commit()

    def test_student_email_requires_platform_sender_and_a_valid_recipient(self):
        self._active_user = self.student
        self.assertEqual(self.preference("assignment", mode="email").status_code, 200)
        def hint():
            return self.client.get("/api/message-center/preferences").json()["email_hint"]
        self.assertIn("收件邮箱", hint())
        with get_db_connection() as conn:
            conn.execute("""INSERT INTO teacher_email_configs (teacher_id,smtp_host,from_email,is_default)
                         VALUES (1,'smtp.invalid','synthetic@example.test',1)""")
            conn.execute("UPDATE students SET email='student@example.test' WHERE id=1")
            conn.commit()
            try:
                with patch.object(mail, "platform_sender_teacher_id", return_value=0):
                    self.assertIn("发信通道", hint())
                    self.assertTrue(self.notice(conn, "assignment", role="student"))
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM email_outbox").fetchone()[0], 0)
                with patch.object(mail, "platform_sender_teacher_id", return_value=1):
                    self.assertIn("站内查看链接", hint())
                    self.notice(conn, "assignment", role="student")
                    conn.commit()
                    job = dict(conn.execute("SELECT * FROM email_outbox").fetchone())
                    self.assertEqual(job["recipient_email"], "student@example.test")
                with patch.object(mail, "platform_sender_teacher_id", return_value=0), \
                        patch.object(mail, "_send_outbox_message") as smtp:
                    self.assertEqual(mail.process_email_job(job), "skipped")
                    smtp.assert_not_called()
            finally:
                conn.rollback()
                conn.execute("UPDATE students SET email=NULL WHERE id=1")
                conn.commit()

    def test_opt_in_uses_deduplicated_outbox_and_rechecks_mode_before_smtp(self):
        self.assertEqual(self.preference("submission", mode="email").status_code, 200)
        with get_db_connection() as conn:
            conn.execute("""INSERT INTO teacher_email_configs (teacher_id,smtp_host,from_email,is_default)
                         VALUES (1,'smtp.invalid','synthetic@example.test',1)""")
            first = self.notice(conn, "submission", title="保密作业名")
            second = self.notice(conn, "submission")
            conn.commit()
            jobs = [dict(row) for row in conn.execute("SELECT * FROM email_outbox ORDER BY id")]
        self.assertEqual([row["notification_id"] for row in jobs], [first, second])
        self.assertNotIn("保密作业名", jobs[0]["subject"])
        self.assertNotIn("内容不得", jobs[0]["body_text"])
        self.assertIn(f"/notifications/{first}/open", jobs[0]["body_text"])
        with patch.object(mail, "_send_outbox_message") as smtp:
            self.assertEqual(mail.process_email_job(jobs[0]), "sent")
            self.assertEqual(self.preference("submission", mode="normal").status_code, 200)
            self.assertEqual(mail.process_email_job(jobs[1]), "skipped")
            smtp.assert_called_once()

    def test_summary_splits_notification_and_private_unread_and_returns_top_5_recent(self):
        with get_db_connection() as conn:
            for idx in range(1, 7):
                _insert_notification(
                    conn,
                    _build_notification_payload(
                        recipient_role="teacher",
                        recipient_user_pk=1,
                        category="submission",
                        severity="important" if idx == 6 else "normal",
                        title=f"作业提交 #{idx}",
                        body_preview=f"第 {idx} 份提交等待批改",
                        actor_role="student",
                        actor_user_pk=1,
                        actor_display_name="陈同学",
                        link_url="/submission/1",
                    ),
                )
            create_private_message(
                conn,
                self.student,
                contact_identity="teacher:1",
                content="老师您好，请教一个问题",
                class_offering_id=1,
                system_support=True,
            )
            create_private_message(
                conn,
                self.student,
                contact_identity="teacher:1",
                content="还有第二条私信",
                class_offering_id=1,
                system_support=True,
            )
            conn.commit()

        resp = self.client.get("/api/message-center/summary?recent_limit=5")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        summary = data["summary"]
        self.assertEqual(summary["notification_unread_total"], 6)
        self.assertEqual(summary["private_unread_total"], 2)
        self.assertEqual(summary["all_unread_total"], 8)
        self.assertEqual(summary["unread_total"], 8)

        recent = data["recent_unread"]
        self.assertEqual(len(recent), 5)
        self.assertEqual(data["latest_unread"]["id"], recent[0]["id"])
        # Newest items appear first.
        ids = [item["id"] for item in recent]
        self.assertEqual(ids, sorted(ids, reverse=True))
        self.assertEqual(recent[0]["category"], "private_message")

        # Notifications-only summary still exposes private_unread_total so the page never hides unread DMs.
        resp_no_priv = self.client.get("/api/message-center/summary?include_private=0")
        self.assertEqual(resp_no_priv.status_code, 200)
        s2 = resp_no_priv.json()["summary"]
        self.assertEqual(s2["unread_total"], 6)
        self.assertEqual(s2["notification_unread_total"], 6)
        self.assertEqual(s2["private_unread_total"], 2)
        self.assertEqual(s2["all_unread_total"], 8)

    def test_items_pagination_default_20_custom_page_size_and_clamping(self):
        with get_db_connection() as conn:
            for idx in range(1, 26):
                _insert_notification(
                    conn,
                    _build_notification_payload(
                        recipient_role="teacher",
                        recipient_user_pk=1,
                        category="assignment" if idx % 2 == 0 else "submission",
                        severity="normal",
                        title=f"分页消息 #{idx:02d}",
                        body_preview=f"正文 {idx}",
                        link_url="/classroom/1",
                    ),
                )
            conn.commit()

        # Default 20 per page -> page 1 has 20, page 2 has 5.
        r1 = self.client.get("/api/message-center/items?tab=all&filter=all&page=1&page_size=20")
        self.assertEqual(r1.status_code, 200)
        d1 = r1.json()
        self.assertEqual(d1["total_count"], 25)
        self.assertEqual(d1["page"], 1)
        self.assertEqual(d1["page_size"], 20)
        self.assertEqual(d1["total_pages"], 2)
        self.assertEqual(len(d1["items"]), 20)
        self.assertEqual(d1["items"][0]["title"], "分页消息 #25")

        r2 = self.client.get("/api/message-center/items?tab=all&filter=all&page=2&page_size=20")
        d2 = r2.json()
        self.assertEqual(d2["page"], 2)
        self.assertEqual(len(d2["items"]), 5)
        self.assertEqual(d2["items"][-1]["title"], "分页消息 #01")

        # Custom page size = 7 -> 4 pages, out-of-range page=99 clamps to 4.
        r3 = self.client.get("/api/message-center/items?tab=all&filter=all&page=99&page_size=7")
        d3 = r3.json()
        self.assertEqual(d3["total_count"], 25)
        self.assertEqual(d3["page_size"], 7)
        self.assertEqual(d3["total_pages"], 4)
        self.assertEqual(d3["page"], 4)
        self.assertEqual(len(d3["items"]), 4)

        # Combined category + filter + pagination.
        r4 = self.client.get("/api/message-center/items?category=assignment&filter=unread&page=1&page_size=5")
        d4 = r4.json()
        self.assertEqual(d4["total_count"], 12)
        self.assertEqual(d4["total_pages"], 3)
        self.assertEqual(len(d4["items"]), 5)

    def test_open_notification_marks_private_message_read_and_redirects_directly(self):
        with get_db_connection() as conn:
            create_private_message(
                conn,
                self.student,
                contact_identity="teacher:1",
                content="老师请看这条私信",
                class_offering_id=1,
                system_support=True,
            )
            notif_row = conn.execute(
                """SELECT id FROM message_center_notifications
                   WHERE recipient_role = 'teacher' AND recipient_user_pk = 1 AND category = 'private_message'
                   ORDER BY id DESC LIMIT 1"""
            ).fetchone()
            conn.commit()
        notif_id = int(notif_row["id"])

        resp = self.client.get(f"/message-center/notifications/{notif_id}/open", follow_redirects=False)
        self.assertEqual(resp.status_code, 303)
        location = resp.headers["location"]
        self.assertTrue(location.startswith("/manage/me/private?"), location)
        self.assertIn("contact=student%3A1", location)

        # Both notification and private_messages rows must now be marked read.
        with get_db_connection() as conn:
            summary = get_message_center_summary(conn, self.teacher)
            self.assertEqual(summary["all_unread_total"], 0)
            self.assertEqual(summary["private_unread_total"], 0)
            unread_pm = conn.execute(
                "SELECT COUNT(*) FROM private_messages WHERE recipient_identity = 'teacher:1' AND read_at IS NULL"
            ).fetchone()[0]
            self.assertEqual(unread_pm, 0)

    def test_ssr_renders_floating_bell_everywhere_except_student_exam_and_assignment_pages(self):
        # Teacher sees floating bell on dashboard, manage notifications, assignment, and submission pages.
        self._active_user = self.teacher
        for url in ("/dashboard", "/manage/me/notifications", "/assignment/1", "/submission/1"):
            with self.subTest(role="teacher", url=url):
                r = self.client.get(url)
                self.assertEqual(r.status_code, 200)
                self.assertIn('id="lq-floating-bell-shell"', r.text)
                self.assertIn("data-lq-floating-bell", r.text)

        # Teacher notifications page (LQ production flags) omits redundant profile hero
        # and renders feed shell + pagination host cleanly.
        with patch.dict(os.environ, {"LANSHARE_LQ_FAMILIES": "profile,manage-shell,navbar-shell"}):
            r_manage = self.client.get("/manage/me/notifications")
            self.assertEqual(r_manage.status_code, 200)
            self.assertIn('id="message-center-feed-shell"', r_manage.text)
            self.assertIn('id="message-center-pagination"', r_manage.text)
            self.assertNotIn("lq-profile-head", r_manage.text)
            self.assertNotIn('class="profile-hero', r_manage.text)
            self.assertIn('id="lq-floating-bell-shell"', r_manage.text)

        # Student sees floating bell on dashboard, profile, and blog; HIDDEN on assignment & exam pages.
        self._active_user = self.student
        for url in ("/dashboard", "/profile?section=notifications", "/blog"):
            with self.subTest(role="student_visible", url=url):
                r = self.client.get(url)
                self.assertEqual(r.status_code, 200)
                self.assertIn('id="lq-floating-bell-shell"', r.text)

        for url in ("/assignment/1", "/exam/take/2"):
            with self.subTest(role="student_hidden", url=url):
                r = self.client.get(url)
                self.assertEqual(r.status_code, 200)
                self.assertNotIn('id="lq-floating-bell-shell"', r.text)
                self.assertNotIn("data-lq-floating-bell", r.text)
