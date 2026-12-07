from __future__ import annotations

import json
import sqlite3
import unittest
from datetime import datetime, timezone

from classroom_app.db.schema_cultivation_progress import ensure_cultivation_progress_schema
from classroom_app.services import ai_workspace_service, cultivation_alert_service, learning_progress_service as service
from classroom_app.services.cultivation_growth_service import (
    apply_growth_curve,
    build_component_breakdown,
    build_growth_summary,
)
from classroom_app.services.student_public_projection_service import public_student_learning_state


class CultivationImprovements20261207Tests(unittest.TestCase):
    def test_ye_yuning_case_aligns_redistributed_max_points_and_keeps_23_materials_actionable(self) -> None:
        materials = []
        for idx in range(1, 24):
            done = idx <= 18
            materials.append({
                "id": 100 + idx,
                "name": f"第{idx}讲讲义",
                "session_id": idx,
                "unit_ratio": 1.0 if done else 0.0,
                "credit_unit_ratio": 1.0 if done else 0.0,
                "percent": 100 if done else 0,
                "completed": done,
                "mastered": done,
                "needs_mastery_check": False,
            })
        metrics = {
            "score": 91.7,
            "raw_score": 82.0,
            "growth_exponent": 1.45,
            "scoring_policy_version": service.MATERIAL_SCORING_POLICY,
            "material_scope_key": "scope-23",
            "weights": {"material": 45, "task": 35, "interaction": 15, "consistency": 5},
            "components": {"material": 37.0, "task": 32.8, "interaction": 7.7, "consistency": 4.5},
            "material": {
                "required_count": 23,
                "completed_count": 18,
                "mastered_count": 18,
                "ratio": round(18 / 23, 4),
                "reading_ratio": round(18 / 23, 4),
                "mastery_ratio": round(18 / 23, 4),
                "depth_ratio": 0.79,
                "next_unit_credit_ratio": 1 / 23,
                "items": materials,
            },
            "assignments": {
                "assignment_count": 5,
                "submitted_count": 5,
                "graded_count": 5,
                "completion_ratio": 1.0,
                "score_ratio": 0.92,
                "punctuality_ratio": 1.0,
                "quality_credit_ratio": 0.92,
                "punctuality_credit_ratio": 1.0,
                "breadth_ratio": 0.78,
                "task_ratio": 0.937,
                "items": [],
            },
            "interactions": {
                "ai_question_count": 0,
                "chat_message_count": 18,
                "assistant_mention_count": 5,
                "private_teacher_count": 3,
                "peer_help_count": 0,
                "peer_help_units": 0,
                "live_participation_count": 0,
                "live_available": False,
                "active_days": 5,
                "streak_days": 4,
                "focus_seconds": 5400,
                "online_seconds": 5000,
                "activity_count": 80,
                "base_interaction_ratio": round(0.42 / 0.82, 4),
                "interaction_ratio": round(0.42 / 0.82, 4),
                "consistency_ratio": 0.9,
            },
        }
        breakdown = build_component_breakdown(metrics)
        interaction_row = next(row for row in breakdown if row["key"] == "interaction")
        by_key = {sig["key"]: sig for sig in interaction_row["signals"]}

        for sig in interaction_row["signals"]:
            self.assertLessEqual(sig["points"], sig["max_points"], msg=sig["key"])
        self.assertEqual((3.3, 3.3, True), (by_key["discussion"]["points"], by_key["discussion"]["max_points"], by_key["discussion"]["available"]))
        self.assertEqual((2.2, 2.2, True), (by_key["mentions"]["points"], by_key["mentions"]["max_points"], by_key["mentions"]["available"]))
        self.assertEqual((2.2, 2.2, True), (by_key["private"]["points"], by_key["private"]["max_points"], by_key["private"]["available"]))
        self.assertEqual((0.0, 4.8, True), (by_key["ai_questions"]["points"], by_key["ai_questions"]["max_points"], by_key["ai_questions"]["available"]))
        self.assertEqual((0.0, 2.6, True), (by_key["peer_help"]["points"], by_key["peer_help"]["max_points"], by_key["peer_help"]["available"]))
        self.assertEqual((0.0, 0.0, False, "暂未开展"), (by_key["live"]["points"], by_key["live"]["max_points"], by_key["live"]["available"], by_key["live"]["value_label"]))

        next_stage = {"key": "autonomous", "name": "自主精进", "short_name": "精进", "unlock_score": 95, "status": "available"}
        opportunities = service.build_score_opportunities(metrics, next_stage, class_offering_id=13, limit=6)
        material_opps = [item for item in opportunities if item["type"] == "material"]
        interaction_opps = [item for item in opportunities if item["type"] == "interaction"]

        self.assertGreaterEqual(len(material_opps), 1)
        self.assertIn("/materials/view/119?class_offering_id=13&session_id=19", [item["action_url"] for item in material_opps])
        expected_curved = round(apply_growth_curve(82.0 + 45 / 23, exponent=1.45) - apply_growth_curve(82.0, exponent=1.45), 1)
        self.assertEqual(expected_curved, material_opps[0]["estimated_delta"])

        self.assertTrue(any("AI 助教提问" in item["title"] and "open_ai=course_question" in item["action_url"] for item in interaction_opps))
        self.assertFalse(any("研讨室交流发言" in item["title"] for item in interaction_opps))
        self.assertFalse(any("课堂互动活动" in item["title"] for item in interaction_opps))

        projected = public_student_learning_state({"breakdown": breakdown, "score_opportunities": opportunities})
        proj_live = next(s for s in projected["breakdown"][2]["signals"] if s["key"] == "live")
        self.assertFalse(proj_live["available"])

    def test_task_ratio_is_monotonic_supports_group_bindings_minute_due_and_exam_deep_links(self) -> None:
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        self.addCleanup(conn.close)
        conn.executescript(
            """
            CREATE TABLE assignments (
                id INTEGER PRIMARY KEY,
                title TEXT,
                class_offering_id INTEGER,
                exam_paper_id TEXT,
                status TEXT,
                due_at TEXT,
                created_at TEXT
            );
            CREATE TABLE submissions (
                id INTEGER PRIMARY KEY,
                assignment_id INTEGER,
                student_pk_id INTEGER,
                status TEXT,
                score REAL,
                submitted_at TEXT,
                is_absence_score INTEGER DEFAULT 0
            );
            CREATE TABLE learning_stage_exam_attempts (
                id INTEGER PRIMARY KEY,
                assignment_id INTEGER
            );
            CREATE TABLE assignment_group_bindings (
                id INTEGER PRIMARY KEY,
                assignment_id INTEGER,
                scheme_id INTEGER,
                status TEXT DEFAULT 'active'
            );
            INSERT INTO assignments VALUES
                (1, '平时作业一', 9, NULL, 'published', '2026-10-01T23:59', '2026-09-25T08:00:00'),
                (2, '小组实验二', 9, NULL, 'published', '2026-10-05T23:59', '2026-09-26T08:00:00'),
                (3, '期中测验', 9, 'paper-1', 'published', '2026-10-10T23:59', '2026-09-27T08:00:00'),
                (4, '个人试炼卷', 9, 'stage-p', 'published', NULL, '2026-09-28T08:00:00');
            INSERT INTO learning_stage_exam_attempts VALUES (1, 4);
            INSERT INTO assignment_group_bindings VALUES (1, 2, 100, 'active');
            """
        )
        # Submit #1 at 23:59:42 on a 23:59 minute-precision deadline -> must count on-time!
        conn.execute("INSERT INTO submissions VALUES (10, 1, 7, 'graded', 100.0, '2026-10-01T23:59:42', 0)")
        m1 = service._load_assignment_metrics(conn, 9, 7)
        self.assertEqual(3, m1["assignment_count"])
        self.assertEqual(1, m1["group_count"])
        self.assertEqual(1, m1["on_time_count"])

        # Submit #2 late and with a lower score (55.0) -> task_ratio MUST strictly increase!
        conn.execute("INSERT INTO submissions VALUES (11, 2, 7, 'graded', 55.0, '2026-10-06T09:00:00', 0)")
        m2 = service._load_assignment_metrics(conn, 9, 7)
        self.assertGreater(m2["task_ratio"], m1["task_ratio"])

        # Remaining unsubmitted item is #3 (exam) -> opportunity links directly to /exam/take/3!
        opps = service.build_score_opportunities(
            {"score": 40, "raw_score": 30, "growth_exponent": 1.45, "assignments": m2},
            {"key": "core", "unlock_score": 70, "status": "available"},
            class_offering_id=9,
        )
        exam_opp = next(item for item in opps if item["type"] == "assignment")
        self.assertEqual("/exam/take/3", exam_opp["action_url"])
        self.assertEqual("去作答", exam_opp["action_label"])

    def test_multi_source_interactions_collect_workspace_ai_social_dm_qna_and_ignore_drafts_recalled(self) -> None:
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        self.addCleanup(conn.close)
        conn.executescript(
            """
            CREATE TABLE class_offerings (id INTEGER PRIMARY KEY, teacher_id INTEGER);
            INSERT INTO class_offerings VALUES (13, 88);
            CREATE TABLE chat_logs (
                id INTEGER PRIMARY KEY, class_offering_id INTEGER, user_role TEXT,
                user_id TEXT, message TEXT, message_type TEXT, created_at TEXT
            );
            INSERT INTO chat_logs VALUES
                (1, 13, 'student', '7', '有效讨论发言', 'text', '2026-11-01T09:00:00'),
                (2, 13, 'student', '7', '@AI 请解释滑动窗口', 'text', '2026-11-01T09:05:00'),
                (3, 13, 'student', '7', '@AI 已撤回消息', 'recalled', '2026-11-01T09:06:00'),
                (4, 13, 'student', '7', '[sticker]', 'sticker', '2026-11-01T09:07:00');
            CREATE TABLE classroom_behavior_events (
                id INTEGER PRIMARY KEY, class_offering_id INTEGER, user_pk INTEGER,
                user_role TEXT, action_type TEXT, created_at TEXT
            );
            CREATE TABLE classroom_behavior_states (
                class_offering_id INTEGER, user_pk INTEGER, user_role TEXT,
                total_activity_count INTEGER DEFAULT 0, online_accumulated_seconds INTEGER DEFAULT 0,
                focus_total_seconds INTEGER DEFAULT 0, learning_online_seconds INTEGER,
                learning_focus_seconds INTEGER, visible_total_seconds INTEGER DEFAULT 0,
                discussion_lurk_total_seconds INTEGER DEFAULT 0, ai_panel_open_total_seconds INTEGER DEFAULT 0
            );
            CREATE TABLE private_messages (
                id INTEGER PRIMARY KEY, class_offering_id INTEGER, sender_identity TEXT, recipient_role TEXT
            );
            CREATE TABLE learning_certificates (
                id INTEGER PRIMARY KEY, class_offering_id INTEGER, student_id INTEGER, tier INTEGER
            );
            CREATE TABLE ai_workspace_sessions (
                id INTEGER PRIMARY KEY, session_uuid TEXT, user_pk INTEGER, user_role TEXT
            );
            CREATE TABLE ai_workspace_messages (
                id INTEGER PRIMARY KEY, session_id INTEGER, request_id TEXT, role TEXT, message TEXT, created_at TEXT
            );
            CREATE TABLE ai_workspace_course_questions (
                message_id INTEGER PRIMARY KEY, class_offering_id INTEGER, student_id INTEGER
            );
            INSERT INTO ai_workspace_sessions VALUES (1, 'u-1', 7, 'student');
            INSERT INTO ai_workspace_messages VALUES
                (10, 1, 'req-1', 'user', '为什么三次握手不能简化为两次？', '2026-11-02T10:00:00'),
                (11, 1, 'req-2', 'user', '拥塞避免阶段窗口怎样增长？', '2026-11-03T10:00:00'),
                (12, 1, 'legacy:old', 'user', '旧迁移消息不重复计', '2026-11-03T11:00:00'),
                (13, 1, 'req-img', 'user', '请结合我上传的图片内容帮我分析或回答。', '2026-11-03T12:00:00');
            INSERT INTO ai_workspace_course_questions VALUES (10, 13, 7), (11, 13, 7), (12, 13, 7), (13, 13, 7);

            CREATE TABLE social_messages (
                id INTEGER PRIMARY KEY, conversation_type TEXT, conversation_key TEXT,
                sender_identity TEXT, body TEXT, message_type TEXT, recalled_at TEXT
            );
            INSERT INTO social_messages VALUES
                (1, 'dm', 'dm:student:7|teacher:88', 'student:7', '老师好，实验拓扑连不通', 'text', NULL),
                (2, 'dm', 'dm:student:7|teacher:88', 'student:7', '已撤回私信', 'text', '2026-11-03T12:00:00'),
                (3, 'dm', 'dm:student:7|teacher:88', 'teacher:88', '检查一下默认网关', 'text', NULL);

            CREATE TABLE polls (id INTEGER PRIMARY KEY, status TEXT);
            CREATE TABLE poll_assignments (id INTEGER PRIMARY KEY, poll_id INTEGER, class_offering_id INTEGER);
            INSERT INTO polls VALUES (1, 'draft');
            INSERT INTO poll_assignments VALUES (1, 1, 13);

            CREATE TABLE classroom_live_activities (id INTEGER PRIMARY KEY, class_offering_id INTEGER, status TEXT);
            CREATE TABLE classroom_live_questions (
                id INTEGER PRIMARY KEY, activity_id INTEGER, class_offering_id INTEGER, student_id INTEGER, status TEXT
            );
            INSERT INTO classroom_live_activities VALUES (1, 13, 'draft');
            """
        )
        draft_only = service._load_interaction_metrics(conn, 13, 7)
        self.assertFalse(draft_only["live_available"])
        self.assertEqual(2, draft_only["chat_message_count"])
        self.assertEqual(1, draft_only["assistant_mention_count"])
        self.assertEqual(2, draft_only["ai_question_count"])
        self.assertEqual(1, draft_only["private_teacher_count"])
        self.assertEqual(2, draft_only["active_days"])

        # Publishing QnA activity + student asking on QnA wall turns live_available True and counts live_questions
        conn.execute("UPDATE classroom_live_activities SET status = 'active' WHERE id = 1")
        conn.execute("INSERT INTO classroom_live_questions VALUES (1, 1, 13, 7, 'open')")
        with_qna = service._load_interaction_metrics(conn, 13, 7)
        self.assertTrue(with_qna["live_available"])
        self.assertEqual(1, with_qna["live_question_count"])
        self.assertEqual(1, with_qna["live_participation_count"])

    def test_dirty_hooks_assignment_scope_event_titles_alerts_and_minigame_deficit(self) -> None:
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        self.addCleanup(conn.close)
        ensure_cultivation_progress_schema(conn, engine="sqlite")
        conn.executescript(
            """
            CREATE TABLE teachers (id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE classes (id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE courses (id INTEGER PRIMARY KEY, name TEXT, sect_name TEXT, description TEXT, credits REAL);
            CREATE TABLE class_offerings (
                id INTEGER PRIMARY KEY, class_id INTEGER, course_id INTEGER, teacher_id INTEGER,
                home_learning_material_id INTEGER,
                cultivation_weights_json TEXT DEFAULT '', cultivation_weights_version TEXT DEFAULT 'default-v1',
                cultivation_weights_revision INTEGER DEFAULT 0
            );
            CREATE TABLE class_offering_class_links (offering_id INTEGER, class_id INTEGER, teacher_id INTEGER);
            CREATE TABLE students (
                id INTEGER PRIMARY KEY, class_id INTEGER, name TEXT,
                student_id_number TEXT, enrollment_status TEXT DEFAULT 'active'
            );
            CREATE TABLE course_materials (
                id INTEGER PRIMARY KEY, name TEXT, teacher_id INTEGER, root_id INTEGER,
                material_path TEXT, node_type TEXT, preview_type TEXT,
                check_questions_json TEXT, check_questions_status TEXT
            );
            CREATE TABLE class_offering_sessions (id INTEGER PRIMARY KEY, class_offering_id INTEGER, order_index INTEGER, learning_material_id INTEGER);
            CREATE TABLE course_material_assignments (class_offering_id INTEGER, material_id INTEGER, assigned_by_teacher_id INTEGER, created_at TEXT);
            CREATE TABLE assignments (id INTEGER PRIMARY KEY, title TEXT, class_offering_id INTEGER, exam_paper_id TEXT, status TEXT, due_at TEXT);
            CREATE TABLE submissions (id INTEGER PRIMARY KEY, assignment_id INTEGER, student_pk_id INTEGER, score REAL, status TEXT);
            CREATE TABLE learning_stage_exam_attempts (id INTEGER PRIMARY KEY, assignment_id INTEGER, class_offering_id INTEGER, student_id INTEGER);
            CREATE TABLE ai_workspace_sessions (id INTEGER PRIMARY KEY, user_pk INTEGER, user_role TEXT);
            CREATE TABLE ai_workspace_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT, session_id INTEGER, request_id TEXT,
                role TEXT, message TEXT, attachments_json TEXT, created_at TEXT, status TEXT, request_fingerprint TEXT,
                UNIQUE(session_id, request_id, role)
            );
            CREATE TABLE ai_workspace_course_questions (message_id INTEGER PRIMARY KEY, class_offering_id INTEGER, student_id INTEGER);
            INSERT INTO teachers VALUES (30, '王老师');
            INSERT INTO classes VALUES (10, '计网1班');
            INSERT INTO courses VALUES (20, '计算机网络原理', '天络宗', '', 3.0);
            INSERT INTO class_offerings (id, class_id, course_id, teacher_id) VALUES (13, 10, 20, 30);
            INSERT INTO students VALUES (7, 10, '叶毓宁', '2026007', 'active');
            INSERT INTO ai_workspace_sessions VALUES (1, 7, 'student');
            INSERT INTO course_materials VALUES (50, '运输层协议精讲', 30, 50, 'tcp.md', 'file', 'markdown', '{}', 'idle');
            """
        )
        # 1) AI workspace course question marks student snapshot dirty
        ai_workspace_service._save_user_message(
            conn, 1, "req-xyz", "TCP 慢启动阈值怎样更新？", [], "2026-12-07T08:00:00", "fp-1", 7, 13,
        )
        snap = conn.execute(
            "SELECT dirty, metadata_json FROM learning_progress_snapshots WHERE class_offering_id = 13 AND student_id = 7"
        ).fetchone()
        self.assertIsNotNone(snap)
        self.assertEqual(1, int(snap["dirty"]))
        self.assertIn("ai_workspace:13", snap["metadata_json"])

        # 2) Publishing a non-stage assignment changes _offering_rank_scope, while stage exams do not
        now_utc = datetime.now(timezone.utc)
        basis_empty, _ = service._offering_rank_scope(conn, 13, now_utc)
        conn.execute("INSERT INTO assignments VALUES (99, '个人破境试炼', 13, 'stage-1', 'published', '2026-12-08T10:00:00')")
        conn.execute("INSERT INTO learning_stage_exam_attempts VALUES (1, 99, 13, 7)")
        basis_with_stage, _ = service._offering_rank_scope(conn, 13, now_utc)
        self.assertEqual(basis_empty, basis_with_stage)

        conn.execute("INSERT INTO assignments VALUES (100, '第三次课后作业', 13, NULL, 'published', '2026-12-09T23:59')")
        basis_with_homework, _ = service._offering_rank_scope(conn, 13, now_utc)
        self.assertNotEqual(basis_empty, basis_with_homework)

        # 3) Alert assignment signals exclude stage exam #99 and only count real homework #100
        signals = cultivation_alert_service._load_assignment_signal_by_student(conn, 13, datetime(2026, 12, 8, 12, 0))
        self.assertEqual(1, signals[7]["assignment_count"])
        self.assertEqual(1, signals[7]["pending_count"])

        # 4) Score events resolve human-readable titles through public projection
        now_str = datetime.now().isoformat(timespec="seconds")
        conn.execute(
            """
            INSERT INTO cultivation_score_events (class_offering_id, student_id, event_type, delta, component, source_ref, created_at, metadata_json)
            VALUES (13, 7, 'material_progress', 2.0, 'material', 'material:50:read-v2', ?, '{}')
            """,
            (now_str,),
        )
        events = service.list_cultivation_score_events(conn, 13, 7, limit=5)
        self.assertEqual("《运输层协议精讲》", events[0]["title"])

        # 5) Negative minigame points blocking Tier 10 at raw=100 report minigame_deficit instead of misleading 0
        growth = build_growth_summary(
            100.0, 97.0, next_stage={"key": "grandmaster", "unlock_score": 100}, exponent=1.45, adjustment=-3,
        )
        self.assertEqual(0.0, growth["next_stage"]["raw_gap"])
        self.assertEqual(3.0, growth["next_stage"]["score_gap"])
        self.assertEqual(3.0, growth["next_stage"]["minigame_deficit"])


if __name__ == "__main__":
    unittest.main()
