"""Isolated tests for the group-chat redesign: cross-class member cards (QQ/email/cultivation/radar),
chat reply/pagination/sender enrichment, clipboard image upload normalization, and teacher Excel export.
"""

from __future__ import annotations

import io
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from openpyxl import load_workbook

os.environ.setdefault("DB_ENGINE", "sqlite")

from classroom_app.db import schema_study_group_scheme as scheme_schema
from classroom_app.db.schema_classroom_activity import ensure_classroom_activity_schema
from classroom_app.db.schema_offering_class_links import ensure_offering_class_links_schema
from classroom_app.db.schema_retake import ensure_retake_schema
from classroom_app.routers import collaboration as collab_router
from classroom_app.services import collaboration_service as cs
from classroom_app.services.cultivation_display_service import (
    invalidate_emblem_cache,
    set_cultivation_hidden,
)
from classroom_app.services.ability_radar_service import clear_peer_cache


class GroupChatRedesignTests(unittest.TestCase):
    def setUp(self):
        scheme_schema._SCHEMA_READY = False
        invalidate_emblem_cache()
        clear_peer_cache()
        self.tempdir = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="group-chat-redesign-")))
        self.db_path = self.tempdir / "test.db"
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)

        ensure_classroom_activity_schema(self.conn)
        scheme_schema.ensure_study_group_scheme_schema(self.conn)
        ensure_retake_schema(self.conn, engine="sqlite", force=True)

        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS teachers (
                id INTEGER PRIMARY KEY, name TEXT, nickname TEXT DEFAULT '',
                email TEXT DEFAULT '', qq TEXT DEFAULT '',
                college TEXT DEFAULT '', department TEXT DEFAULT '',
                today_mood TEXT DEFAULT '', avatar_file_hash TEXT
            );
            CREATE TABLE IF NOT EXISTS classes (
                id INTEGER PRIMARY KEY, name TEXT
            );
            CREATE TABLE IF NOT EXISTS courses (
                id INTEGER PRIMARY KEY, name TEXT
            );
            CREATE TABLE IF NOT EXISTS class_offerings (
                id INTEGER PRIMARY KEY, class_id INTEGER, teacher_id INTEGER, course_id INTEGER
            );
            CREATE TABLE IF NOT EXISTS students (
                id INTEGER PRIMARY KEY, name TEXT, student_id_number TEXT,
                class_id INTEGER, gender TEXT DEFAULT '',
                qq TEXT DEFAULT '', email TEXT DEFAULT '',
                nickname TEXT DEFAULT '', today_mood TEXT DEFAULT '',
                avatar_file_hash TEXT, enrollment_status TEXT DEFAULT 'active'
            );
            CREATE TABLE IF NOT EXISTS assignments (
                id TEXT PRIMARY KEY, title TEXT, class_offering_id INTEGER
            );
            CREATE TABLE IF NOT EXISTS learning_progress_snapshots (
                class_offering_id INTEGER, student_id INTEGER,
                score REAL, metrics_json TEXT
            );
            CREATE TABLE IF NOT EXISTS learning_certificates (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                class_offering_id INTEGER, student_id INTEGER,
                tier INTEGER, level_key TEXT, level_name TEXT,
                issued_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        ensure_offering_class_links_schema(self.conn, force=True, engine="sqlite")

        # Teacher, Course, Merged Classes (Class 1 & Class 2), and Outside Class 99
        self.conn.execute(
            "INSERT INTO teachers (id, name, email, qq, college, department) VALUES (7, '张老师', 'teacher@school.edu', '10001', '信息学院', '计算机系')"
        )
        self.conn.execute("INSERT INTO courses (id, name) VALUES (1, '软件工程')")
        self.conn.executemany(
            "INSERT INTO classes (id, name) VALUES (?, ?)",
            [(1, "计科1班"), (2, "计科2班"), (99, "外班99")],
        )
        self.conn.execute("INSERT INTO class_offerings (id, class_id, teacher_id, course_id) VALUES (100, 1, 7, 1)")
        self.conn.execute(
            "INSERT INTO class_offering_class_links (offering_id, class_id, teacher_id, is_primary) VALUES (100, 1, 7, 1)"
        )
        self.conn.execute(
            "INSERT INTO class_offering_class_links (offering_id, class_id, teacher_id, is_primary) VALUES (100, 2, 7, 0)"
        )

        # Students from Class 1 and Class 2 (different administrative classes in same merged offering)
        students = [
            (1, "林一", "002024001", 1, "男", "001234567", "linyi@example.com", "阿一", "冲刺项目中", "hash_s1"),
            (2, "=恶意公式", "002024002", 2, "女", "987654321", "chener@example.com", "", "开心", None),
            (3, "王三", "002024003", 1, "男", "", "", "", "", None),
            (4, "赵四", "002024004", 2, "女", "555666777", "zhaosi@example.com", "", "", None),
            (5, "孙五", "002024005", 1, "男", "", "", "", "", None),
            (99, "外班同学", "009999001", 99, "男", "999999", "out@example.com", "", "", None),
        ]
        self.conn.executemany(
            """
            INSERT INTO students (id, name, student_id_number, class_id, gender, qq, email, nickname, today_mood, avatar_file_hash)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            students,
        )

        # Cultivation snapshots & certificates for ability radar
        metrics = json.dumps({
            "material": {"required_count": 4, "ratio": 0.9},
            "assignments": {"assignment_count": 3, "completion_ratio": 1.0, "graded_count": 3, "score_ratio": 0.88},
            "interactions": {"interaction_ratio": 0.75, "consistency_ratio": 0.8},
        })
        for sid, score in ((1, 86.5), (2, 74.0), (3, 68.0), (4, 80.0), (5, 72.0)):
            self.conn.execute(
                "INSERT INTO learning_progress_snapshots (class_offering_id, student_id, score, metrics_json) VALUES (100, ?, ?, ?)",
                (sid, score, metrics),
            )
        self.conn.execute(
            "INSERT INTO learning_certificates (class_offering_id, student_id, tier, level_key, level_name) VALUES (100, 1, 4, 'jindan', '金丹')"
        )
        self.conn.execute(
            "INSERT INTO learning_certificates (class_offering_id, student_id, tier, level_key, level_name) VALUES (100, 2, 3, 'zhuji', '筑基')"
        )

        # Create a random group scheme with 2 groups
        self.conn.execute(
            """
            INSERT INTO group_schemes (id, class_offering_id, name, min_members, max_members, group_count, status, created_by_teacher_id)
            VALUES (500, 100, '期末项目分组', 2, 3, 2, 'active', 7)
            """
        )
        self.conn.execute(
            """
            INSERT INTO study_groups (id, class_offering_id, name, status, join_policy, max_members,
                                      leader_student_id, created_by_role, created_by_user_pk,
                                      scheme_id, group_index, goal_text, progress_percent)
            VALUES (10, 100, '第 1 组', 'active', 'scheme_random', 3, 1, 'teacher', 7, 500, 1, '完成原型设计', 65)
            """
        )
        self.conn.execute(
            """
            INSERT INTO study_groups (id, class_offering_id, name, status, join_policy, max_members,
                                      leader_student_id, created_by_role, created_by_user_pk,
                                      scheme_id, group_index, goal_text, progress_percent)
            VALUES (11, 100, '第 2 组', 'active', 'scheme_random', 3, NULL, 'teacher', 7, 500, 2, '', 0)
            """
        )
        self.conn.executemany(
            "INSERT INTO study_group_members (group_id, student_id, member_role, status, joined_at) VALUES (?, ?, ?, 'active', '2026-11-29T10:00:00')",
            [(10, 1, "leader"), (10, 2, "member"), (11, 3, "member"), (11, 4, "member")],
        )
        self.conn.commit()

        self.teacher = {"role": "teacher", "id": 7, "name": "张老师"}
        self.student1 = {"role": "student", "id": 1, "name": "林一"}
        self.student2 = {"role": "student", "id": 2, "name": "=恶意公式"}
        self.other_teacher = {"role": "teacher", "id": 999, "name": "其他教师"}

    def test_cross_class_member_card_exposes_qq_email_cultivation_and_radar(self):
        with patch.object(cs, "ensure_classroom_access", return_value={"id": 100, "teacher_id": 7}):
            # Student 1 (计科1班) views Student 2 (计科2班) — different administrative class!
            card = cs.load_member_public_card(self.conn, 100, 2, self.student1)
            self.assertEqual(card["student_id"], 2)
            self.assertEqual(card["class_name"], "计科2班")
            self.assertEqual(card["qq"], "987654321")
            self.assertEqual(card["email"], "chener@example.com")
            self.assertEqual(card["cultivation_score"], 74.0)
            self.assertFalse(card["cultivation_hidden"])
            self.assertIsNotNone(card["tier_badge"])
            self.assertEqual(card["tier_badge"]["tier"], 3)
            self.assertIsNotNone(card["radar"])
            self.assertTrue(card["radar"]["available"])
            self.assertEqual(len(card["radar"]["axes"]), 6)

            # Student 2 hides cultivation: QQ & email remain visible, cultivation & radar hidden to classmates
            set_cultivation_hidden(self.conn, 2, True)
            self.conn.commit()
            hidden_card = cs.load_member_public_card(self.conn, 100, 2, self.student1)
            self.assertTrue(hidden_card["cultivation_hidden"])
            self.assertIsNone(hidden_card["cultivation_score"])
            self.assertIsNone(hidden_card["tier_badge"])
            self.assertIsNone(hidden_card["radar"])
            self.assertEqual(hidden_card["qq"], "987654321")
            self.assertEqual(hidden_card["email"], "chener@example.com")

            # Teacher and self still see cultivation & radar
            teacher_view = cs.load_member_public_card(self.conn, 100, 2, self.teacher)
            self.assertFalse(teacher_view["cultivation_hidden"])
            self.assertEqual(teacher_view["cultivation_score"], 74.0)
            self.assertIsNotNone(teacher_view["radar"])

            self_view = cs.load_member_public_card(self.conn, 100, 2, self.student2)
            self.assertFalse(self_view["cultivation_hidden"])
            self.assertEqual(self_view["cultivation_score"], 74.0)

            # Teacher profile card via role="teacher"
            tcard = cs.load_member_public_card(self.conn, 100, 7, self.student1, role="teacher")
            self.assertEqual(tcard["role"], "teacher")
            self.assertEqual(tcard["name"], "张老师")
            self.assertEqual(tcard["qq"], "10001")
            self.assertEqual(tcard["email"], "teacher@school.edu")

            # Outside student (not in offering or any group) is still rejected
            with self.assertRaises(HTTPException) as ctx:
                cs.load_member_public_card(self.conn, 100, 99, self.student1)
            self.assertEqual(ctx.exception.status_code, 400)

    def test_chat_sender_enrichment_reply_and_pagination(self):
        with patch.object(cs, "ensure_classroom_access", return_value={"id": 100, "teacher_id": 7}):
            first = cs.post_group_chat(self.conn, 10, self.student1, "大家好，先定一下分工")
            self.assertEqual(first["sender_user_pk"], 1)
            self.assertTrue(first["sender_is_leader"])
            self.assertTrue(first["sender_has_custom_avatar"])
            self.assertIn("user_id=1", first["sender_avatar_url"])
            self.assertIsNone(first["reply_to"])

            second = cs.post_group_chat(
                self.conn, 10, self.student2, "收到，我来画原型", reply_to_id=first["id"]
            )
            self.assertEqual(second["sender_user_pk"], 2)
            self.assertFalse(second["sender_is_leader"])
            self.assertFalse(second["sender_has_custom_avatar"])
            self.assertIsNotNone(second["reply_to"])
            self.assertEqual(second["reply_to"]["id"], first["id"])
            self.assertIn("定一下分工", second["reply_to"]["preview"])

            # Cross-group reply_to must be rejected
            other_msg = cs.post_group_chat(self.conn, 11, {"role": "student", "id": 3, "name": "王三"}, "二组消息")
            with self.assertRaises(HTTPException) as ctx:
                cs.post_group_chat(self.conn, 10, self.student1, "跨组引用", reply_to_id=other_msg["id"])
            self.assertEqual(ctx.exception.status_code, 400)

            # Pagination: create 85 messages and verify initial fetch returns latest 80 with has_more=True
            for idx in range(85):
                cs.post_group_chat(self.conn, 10, self.student1, f"批量消息 {idx}")
            self.conn.commit()

            latest = cs.list_group_chat(self.conn, 10, self.student1, after_id=0)
            self.assertEqual(len(latest["messages"]), cs.MAX_GROUP_CHAT_FETCH)
            self.assertTrue(latest["has_more"])
            self.assertEqual(latest["messages"][-1]["content"], "批量消息 84")

            oldest_id = latest["messages"][0]["id"]
            earlier = cs.list_group_chat(self.conn, 10, self.student1, before_id=oldest_id)
            self.assertFalse(earlier["has_more"])
            self.assertEqual(earlier["messages"][0]["id"], first["id"])
            self.assertEqual(earlier["messages"][1]["reply_to"]["id"], first["id"])

            # Incremental after_id fetch works cleanly
            after_msg = cs.post_group_chat(self.conn, 10, self.teacher, "老师来查看进度")
            inc = cs.list_group_chat(self.conn, 10, self.student1, after_id=latest["messages"][-1]["id"])
            self.assertEqual([m["id"] for m in inc["messages"]], [after_msg["id"]])
            self.assertEqual(inc["messages"][0]["sender_role"], "teacher")

    def test_teacher_excel_export_content_formatting_and_permissions(self):
        with patch.object(cs, "ensure_classroom_access", return_value={"id": 100, "teacher_id": 7}):
            cs.post_group_chat(self.conn, 10, self.student1, "一条讨论消息")
            self.conn.commit()

            # Student cannot export
            with self.assertRaises(HTTPException) as ctx:
                cs.export_scheme_groups_excel(self.conn, 500, self.student1)
            self.assertEqual(ctx.exception.status_code, 403)

            xlsx_bytes, filename = cs.export_scheme_groups_excel(self.conn, 500, self.teacher)
            self.assertTrue(filename.endswith(".xlsx"))
            self.assertIn("期末项目分组", filename)

            wb = load_workbook(io.BytesIO(xlsx_bytes))
            self.assertEqual(wb.sheetnames, ["分组明细", "小组汇总", "未分组学生"])

            detail = wb["分组明细"]
            rows = list(detail.iter_rows(values_only=True))
            self.assertEqual(rows[0][:6], ("组号", "小组名称", "角色", "姓名", "学号", "行政班级"))
            self.assertEqual(len(rows), 5)  # header + 4 grouped students
            # Leading zeros preserved as string for student_id_number and QQ
            self.assertEqual(rows[1][4], "002024001")
            self.assertEqual(rows[1][7], "001234567")
            self.assertEqual(detail.cell(2, 5).data_type, "s")
            # Formula injection sanitized
            self.assertEqual(rows[2][3], "'=恶意公式")
            self.assertEqual(rows[2][5], "计科2班")
            self.assertEqual(rows[2][8], "chener@example.com")

            summary = wb["小组汇总"]
            srows = list(summary.iter_rows(values_only=True))
            self.assertEqual(len(srows), 3)  # header + 2 groups
            self.assertEqual(srows[1][1], "第 1 组")
            self.assertEqual(srows[1][5], "林一")
            self.assertEqual(srows[1][10], 1)  # 1 chat message

            ungrouped = wb["未分组学生"]
            urows = list(ungrouped.iter_rows(values_only=True))
            self.assertEqual(len(urows), 2)  # header + Student 5
            self.assertEqual(urows[1][0], "孙五")
            self.assertEqual(urows[1][5], "待分配")

    def test_clipboard_image_filename_normalization(self):
        class FakeUpload:
            def __init__(self, filename, content_type):
                self.filename = filename
                self.content_type = content_type

        self.assertEqual(collab_router._normalized_chat_upload_name(FakeUpload("blob", "image/png")), "blob.png")
        self.assertEqual(collab_router._normalized_chat_upload_name(FakeUpload("", "image/webp")), "clipboard-image.webp")
        self.assertEqual(collab_router._normalized_chat_upload_name(FakeUpload("shot.jpg", "image/jpeg")), "shot.jpg")
        # SVG is not in SAFE_INLINE_IMAGE_MIME_TYPES and must not gain an inline image suffix
        self.assertEqual(collab_router._normalized_chat_upload_name(FakeUpload("blob", "image/svg+xml")), "blob")


if __name__ == "__main__":
    unittest.main()
