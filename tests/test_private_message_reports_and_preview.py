"""Unit tests for private-message reporting (deduplicated superadmin + teacher delivery)
and shared safe attachment preview (text/markdown/pdf/media/zip/html-svg safety).

Run through tools/test_backend.py so isolated SQLite & temp global files are enforced.
"""
from __future__ import annotations

import asyncio
import io
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile

from fastapi import HTTPException
from starlette.datastructures import Headers, UploadFile

from classroom_app.db.schema_feedback_conversations import ensure_feedback_conversation_schema
from classroom_app.services import attachment_preview_service as preview_svc
from classroom_app.services import feedback_conversation_service as fb_svc
from classroom_app.services import message_center_service as mc_svc
from classroom_app.services import private_message_report_service as report_svc


class AttachmentPreviewServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory(prefix="lanshare-att-preview-")))

    def test_html_and_svg_are_never_served_inline_and_preview_as_safe_text(self):
        html_path = self.tmp / "poc.html"
        html_path.write_text("<script>alert(1)</script>", encoding="utf-8")
        svg_path = self.tmp / "icon.svg"
        svg_path.write_text("<svg onload='alert(1)'></svg>", encoding="utf-8")

        self.assertFalse(preview_svc.is_safe_inline_media("text/html", "poc.html"))
        self.assertFalse(preview_svc.is_safe_inline_media("image/svg+xml", "icon.svg"))
        self.assertTrue(preview_svc.is_safe_inline_media("application/pdf", "notes.pdf"))
        self.assertTrue(preview_svc.is_safe_inline_media("image/png", "snap.png"))
        self.assertTrue(preview_svc.is_safe_inline_media("video/mp4", "clip.mp4"))
        self.assertTrue(preview_svc.is_safe_inline_media("audio/mpeg", "voice.mp3"))

        html_payload = preview_svc.build_attachment_preview_payload(
            html_path, filename="poc.html", mime_type="text/html", file_size=html_path.stat().st_size,
            inline_url="/inline", download_url="/dl",
        )
        self.assertEqual("text", html_payload["kind"])
        self.assertIn("<script>alert(1)</script>", html_payload["text_content"])

        svg_payload = preview_svc.build_attachment_preview_payload(
            svg_path, filename="icon.svg", mime_type="image/svg+xml", file_size=svg_path.stat().st_size,
            inline_url="/inline", download_url="/dl",
        )
        self.assertEqual("text", svg_payload["kind"])

    def test_zip_archive_lists_entries_without_extracting_and_handles_corrupt_zip(self):
        zip_path = self.tmp / "evidence.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("logs/chat.txt", "hello world")
            zf.writestr("proof.png", b"\x89PNG\r\n\x1a\n")

        payload = preview_svc.build_attachment_preview_payload(
            zip_path, filename="evidence.zip", mime_type="application/zip", file_size=zip_path.stat().st_size,
            inline_url="/inline", download_url="/dl",
        )
        self.assertEqual("archive", payload["kind"])
        self.assertTrue(payload["previewable"])
        self.assertEqual(2, payload["archive_total_entries"])
        self.assertEqual(["logs/chat.txt", "proof.png"], [item["name"] for item in payload["archive_entries"]])

        bad_zip = self.tmp / "broken.zip"
        bad_zip.write_bytes(b"not a real zip")
        bad_payload = preview_svc.build_attachment_preview_payload(
            bad_zip, filename="broken.zip", mime_type="application/zip", file_size=14,
            inline_url="/inline", download_url="/dl",
        )
        self.assertEqual("archive", bad_payload["kind"])
        self.assertFalse(bad_payload["previewable"])

    def test_markdown_and_large_text_truncation(self):
        md_path = self.tmp / "readme.md"
        md_path.write_text("# 标题\n正文内容", encoding="utf-8")
        md_payload = preview_svc.build_attachment_preview_payload(
            md_path, filename="readme.md", mime_type="text/markdown", file_size=md_path.stat().st_size,
            inline_url="/inline", download_url="/dl",
        )
        self.assertEqual("markdown", md_payload["kind"])
        self.assertFalse(md_payload["truncated"])

        big_path = self.tmp / "big.log"
        big_path.write_bytes(b"A" * (preview_svc.MAX_TEXT_PREVIEW_BYTES + 200))
        big_payload = preview_svc.build_attachment_preview_payload(
            big_path, filename="big.log", mime_type="text/plain", file_size=big_path.stat().st_size,
            inline_url="/inline", download_url="/dl",
        )
        self.assertEqual("text", big_payload["kind"])
        self.assertTrue(big_payload["truncated"])


class PrivateMessageReportFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory(prefix="lanshare-pm-report-")))
        self.db_path = self.tmp / "test.db"
        self.global_dir = self.tmp / "global_files"
        self.global_dir.mkdir(parents=True, exist_ok=True)

        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.executescript("""
            CREATE TABLE teachers(id INTEGER PRIMARY KEY, name TEXT, email TEXT, is_active INTEGER DEFAULT 1, is_super_admin INTEGER DEFAULT 0);
            CREATE TABLE classes(id INTEGER PRIMARY KEY, name TEXT, created_by_teacher_id INTEGER);
            CREATE TABLE courses(id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE class_offerings(id INTEGER PRIMARY KEY, class_id INTEGER, course_id INTEGER, teacher_id INTEGER);
            CREATE TABLE class_offering_class_links(offering_id INTEGER, class_id INTEGER);
            CREATE TABLE students(id INTEGER PRIMARY KEY, name TEXT, student_id_number TEXT, class_id INTEGER, enrollment_status TEXT DEFAULT 'active');

            CREATE TABLE private_messages(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_key TEXT,
                class_offering_id INTEGER,
                sender_identity TEXT,
                sender_role TEXT,
                sender_user_pk INTEGER,
                sender_display_name TEXT,
                recipient_identity TEXT,
                recipient_role TEXT,
                recipient_user_pk INTEGER,
                recipient_display_name TEXT,
                content TEXT,
                read_at TEXT,
                created_at TEXT
            );
            CREATE TABLE private_message_attachments(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id INTEGER,
                file_hash TEXT,
                original_filename TEXT,
                file_size INTEGER,
                mime_type TEXT,
                attachment_kind TEXT DEFAULT 'file',
                thumbnail_hash TEXT,
                thumbnail_mime_type TEXT,
                thumbnail_file_size INTEGER,
                thumbnail_width INTEGER,
                thumbnail_height INTEGER,
                preview_hash TEXT,
                preview_mime_type TEXT,
                preview_file_size INTEGER,
                preview_width INTEGER,
                preview_height INTEGER,
                width INTEGER,
                height INTEGER,
                created_at TEXT
            );
            CREATE TABLE private_message_blocks(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_identity TEXT,
                owner_role TEXT,
                owner_user_pk INTEGER,
                blocked_identity TEXT,
                blocked_role TEXT,
                blocked_user_pk INTEGER,
                blocked_display_name TEXT,
                created_at TEXT,
                UNIQUE(owner_identity, blocked_identity)
            );
            CREATE TABLE message_center_notifications(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                recipient_identity TEXT,
                recipient_role TEXT,
                recipient_user_pk INTEGER,
                category TEXT,
                severity TEXT DEFAULT 'normal',
                title TEXT,
                body_preview TEXT,
                actor_identity TEXT,
                actor_role TEXT,
                actor_user_pk INTEGER,
                actor_display_name TEXT,
                link_url TEXT,
                class_offering_id INTEGER,
                ref_type TEXT,
                ref_id TEXT,
                metadata_json TEXT,
                read_at TEXT,
                created_at TEXT
            );
            CREATE TABLE app_feedback(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT,
                user_role TEXT,
                user_name TEXT,
                feedback_type TEXT,
                section TEXT,
                title TEXT,
                description TEXT,
                page_url TEXT,
                status TEXT DEFAULT 'pending',
                created_at TEXT,
                updated_at TEXT
            );
            CREATE TABLE app_feedback_attachments(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                feedback_id INTEGER REFERENCES app_feedback(id) ON DELETE CASCADE,
                file_hash TEXT,
                original_filename TEXT,
                file_size INTEGER,
                mime_type TEXT,
                created_at TEXT
            );
            CREATE TABLE global_files(
                file_hash TEXT PRIMARY KEY,
                ref_count INTEGER DEFAULT 1
            );

            INSERT INTO teachers VALUES
                (10, '王超管', 'admin@test', 1, 1),
                (20, '李任课', 'teacher@test', 1, 0),
                (30, '赵无关', 'other@test', 1, 0);
            INSERT INTO classes VALUES
                (1, '计科1班', 10),
                (2, '软工2班', 20);
            INSERT INTO courses VALUES (100, '计算机网络');
            -- Offering 1: superadmin IS the class teacher (same person!)
            -- Offering 2: ordinary teacher (20) is the class teacher (distinct from superadmin 10)
            INSERT INTO class_offerings VALUES
                (1, 1, 100, 10),
                (2, 2, 100, 20);
            INSERT INTO students VALUES
                (101, '张举报', '202601', 1, 'active'),
                (102, '刘被举', '202602', 1, 'active'),
                (201, '陈同学', '202603', 2, 'active'),
                (202, '周同学', '202604', 2, 'active');
        """)
        ensure_feedback_conversation_schema(conn, engine="sqlite")
        conn.commit()
        conn.close()

        from contextlib import contextmanager

        @contextmanager
        def fake_db():
            c = sqlite3.connect(self.db_path)
            c.row_factory = sqlite3.Row
            try:
                yield c
            finally:
                c.close()

        self.fake_db = fake_db
        self.enterContext(patch.object(report_svc, "get_db_connection", fake_db))
        self.enterContext(patch.object(report_svc, "bind_global_file_references", lambda conn, hashes: tuple(hashes)))
        self.enterContext(patch("classroom_app.services.file_service.GLOBAL_FILES_DIR", self.global_dir))
        self.enterContext(patch("classroom_app.db.connection.get_configured_db_engine", return_value="sqlite"))
        self.enterContext(patch.object(mc_svc, "ensure_private_message_attachment_schema", lambda conn: None))
        self.enterContext(patch.object(report_svc, "ensure_private_message_attachment_schema", lambda conn: None))

    def _seed_message(self, *, scope: int, sender_pk: int, sender_name: str, recipient_pk: int, recipient_name: str, content: str, attachment: tuple[str, str, int, str] | None = None) -> tuple[int, int | None]:
        s_id = f"student:{sender_pk}"
        r_id = f"student:{recipient_pk}"
        conv_key = mc_svc.build_conversation_key(s_id, r_id, scope)
        with self.fake_db() as conn:
            cur = conn.execute(
                """
                INSERT INTO private_messages (
                    conversation_key, class_offering_id, sender_identity, sender_role, sender_user_pk,
                    sender_display_name, recipient_identity, recipient_role, recipient_user_pk,
                    recipient_display_name, content, created_at
                ) VALUES (?, ?, ?, 'student', ?, ?, ?, 'student', ?, ?, ?, '2026-12-16T10:00:00')
                """,
                (conv_key, scope, s_id, sender_pk, sender_name, r_id, recipient_pk, recipient_name, content),
            )
            msg_id = int(cur.lastrowid)
            att_id = None
            if attachment:
                fhash, fname, fsize, mime = attachment
                cur2 = conn.execute(
                    """
                    INSERT INTO private_message_attachments (message_id, file_hash, original_filename, file_size, mime_type, attachment_kind, created_at)
                    VALUES (?, ?, ?, ?, ?, 'file', '2026-12-16T10:00:00')
                    """,
                    (msg_id, fhash, fname, fsize, mime),
                )
                att_id = int(cur2.lastrowid)
            conn.commit()
            return msg_id, att_id

    def test_superadmin_who_is_also_teacher_receives_only_one_report_notification(self):
        reporter = {"id": 101, "role": "student", "name": "张举报"}
        msg_id, _ = self._seed_message(
            scope=1, sender_pk=102, sender_name="刘被举", recipient_pk=101, recipient_name="张举报",
            content="违规私信内容",
        )
        with self.fake_db() as conn:
            ctx = report_svc.get_private_message_report_context(conn, reporter, contact_identity="student:102", class_offering_id=1)
        self.assertEqual(1, len(ctx["recipients"]))
        self.assertEqual(10, ctx["recipients"][0]["id"])
        self.assertEqual("超管 / 任课教师", ctx["recipients"][0]["role_label"])

        result = asyncio.run(report_svc.submit_private_message_report(
            reporter,
            contact_identity="student:102",
            class_offering_id=1,
            reason_category="harassment",
            description="反复骚扰",
            selected_message_ids=[msg_id],
        ))
        self.assertEqual(1, result["recipient_count"])
        with self.fake_db() as conn:
            notifs = conn.execute(
                "SELECT recipient_user_pk, link_url FROM message_center_notifications WHERE ref_type='app_feedback' AND ref_id=?",
                (str(result["feedback_id"]),),
            ).fetchall()
        self.assertEqual(1, len(notifs))
        self.assertEqual(10, notifs[0]["recipient_user_pk"])
        self.assertEqual(f"/manage/system/feedback?feedback_id={result['feedback_id']}", notifs[0]["link_url"])

    def test_distinct_superadmin_and_teacher_both_receive_once_and_assigned_teacher_gets_closed_loop_access(self):
        reporter = {"id": 201, "role": "student", "name": "陈同学"}
        msg_id, att_id = self._seed_message(
            scope=2, sender_pk=202, sender_name="周同学", recipient_pk=201, recipient_name="陈同学",
            content="附带违规文件",
            attachment=("a" * 64, "chat_proof.pdf", 2048, "application/pdf"),
        )
        # Seed an unrelated conversation message to verify cross-conversation isolation
        foreign_msg_id, foreign_att_id = self._seed_message(
            scope=1, sender_pk=102, sender_name="刘被举", recipient_pk=101, recipient_name="张举报",
            content="绝不能泄露的他人消息",
            attachment=("b" * 64, "secret.txt", 128, "text/plain"),
        )

        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, "w") as zf:
            zf.writestr("extra.txt", "extra evidence")
        zip_buf.seek(0)
        extra_upload = UploadFile(
            file=zip_buf,
            filename="extra_bundle.zip",
            headers=Headers({"content-type": "application/zip"}),
        )

        result = asyncio.run(report_svc.submit_private_message_report(
            reporter,
            contact_identity="student:202",
            class_offering_id=2,
            reason_category="inappropriate",
            description="附带聊天记录和压缩包材料",
            selected_message_ids=[msg_id, foreign_msg_id],
            selected_attachment_ids=[att_id, foreign_att_id],
            extra_files=[extra_upload],
        ))
        self.assertEqual(2, result["recipient_count"])
        self.assertEqual(1, result["selected_message_count"])
        self.assertEqual(2, result["attachment_count"])

        fid = result["feedback_id"]
        superadmin_user = {"id": 10, "role": "teacher", "name": "王超管"}
        assigned_teacher = {"id": 20, "role": "teacher", "name": "李任课"}
        unassigned_teacher = {"id": 30, "role": "teacher", "name": "赵无关"}

        with self.fake_db() as conn:
            notifs = conn.execute(
                "SELECT recipient_user_pk, link_url FROM message_center_notifications WHERE ref_type='app_feedback' AND ref_id=? ORDER BY recipient_user_pk",
                (str(fid),),
            ).fetchall()
            self.assertEqual(
                [(10, f"/manage/system/feedback?feedback_id={fid}"), (20, f"/dashboard?feedback_id={fid}")],
                [(row["recipient_user_pk"], row["link_url"]) for row in notifs],
            )

            # Assigned teacher can list, inspect detail, see both attachments (never the foreign one!), and reply.
            teacher_list = fb_svc.list_feedback(conn, assigned_teacher)
            self.assertEqual([fid], [item["id"] for item in teacher_list["items"]])

            detail = fb_svc.get_feedback_detail(conn, fid, assigned_teacher)
            self.assertNotIn("绝不能泄露的他人消息", detail["feedback"]["description"])
            self.assertIn("附带违规文件", detail["feedback"]["description"])
            self.assertEqual(["chat_proof.pdf", "extra_bundle.zip"], [a["original_filename"] for a in detail["attachments"]])

            reply_res = fb_svc.reply_to_feedback(
                conn, fid, assigned_teacher,
                {"content": "已收到，正在核实处理。", "client_message_id": "teacher_reply_001"},
            )
            conn.commit()
            self.assertFalse(reply_res["deduplicated"])

            # Reply notification reaches reporter (student:201) and superadmin (teacher:10), NOT sender (teacher:20)
            reply_notifs = conn.execute(
                "SELECT recipient_role, recipient_user_pk FROM message_center_notifications WHERE ref_type='app_feedback_message' AND ref_id=?",
                (str(reply_res["message"]["id"]),),
            ).fetchall()
            self.assertEqual(
                {("student", 201), ("teacher", 10)},
                {(row["recipient_role"], row["recipient_user_pk"]) for row in reply_notifs},
            )

            # Unassigned teacher is strictly denied (403) and cannot withdraw or list.
            with self.assertRaises(HTTPException) as ctx:
                fb_svc.get_feedback_detail(conn, fid, unassigned_teacher)
            self.assertEqual(403, ctx.exception.status_code)
            self.assertEqual([], fb_svc.list_feedback(conn, unassigned_teacher)["items"])

            # Superadmin can still view and manage.
            admin_detail = fb_svc.get_feedback_detail(conn, fid, superadmin_user)
            self.assertTrue(admin_detail["can_manage"])

    def test_reporting_teacher_excludes_reported_teacher_and_rejects_assistant_or_self(self):
        student = {"id": 201, "role": "student", "name": "陈同学"}
        with self.fake_db() as conn:
            ctx = report_svc.get_private_message_report_context(conn, student, contact_identity="teacher:20", class_offering_id=2)
            # Reported teacher (20) must be excluded; superadmin (10) receives the report.
            self.assertEqual([10], [r["id"] for r in ctx["recipients"]])

            with self.assertRaises(ValueError):
                report_svc.get_private_message_report_context(conn, student, contact_identity="assistant:2", class_offering_id=2)
            with self.assertRaises(ValueError):
                report_svc.get_private_message_report_context(conn, student, contact_identity="student:201", class_offering_id=2)


if __name__ == "__main__":
    unittest.main()
