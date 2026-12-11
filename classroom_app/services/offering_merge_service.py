"""历史双开课堂「合并向导」引擎（P4.0，方案见 docs/combined-class-offering-plan §9）。

把同教师、同课程、同学期、班级互斥的多个课堂合并为一个合班课堂：
目录驱动（``MERGE_RULES`` 登记全部挂 offering 的表）+ 未登记表守卫 +
dry-run 预检 + 单事务执行 + JSON 快照兜底 + 审计日志。

P4.0 采用**作业并存模式**：被并课堂的作业整体迁入主课堂并加
「（原XX班）」标题后缀，提交与成绩随作业原样保留，零数据风险。
"""

from __future__ import annotations

import json
import hashlib
import sqlite3
import time
import uuid
from dataclasses import dataclass
from typing import Any

from ..db.connection import begin_immediate_transaction, execute_insert_returning_id, get_configured_db_engine
from .academic_service import china_now
from .offering_membership_service import (
    offering_class_ids,
    replace_offering_class_links,
)

# ---------------------------------------------------------------------------
# 策略目录
# ---------------------------------------------------------------------------

STRATEGY_REPOINT = "repoint"
STRATEGY_REPOINT_GUARDED = "repoint_guarded"  # UNIQUE(offering, <conflict_key>)：预检探撞
STRATEGY_DEDUP_SKIP = "dedup_skip"            # 与 target 撞唯一键的 source 行归档后删除
STRATEGY_KEEP_TARGET = "keep_target"          # offering 级单例：保留 target，source 归档删除
STRATEGY_REBUILD_EXPRESSION = "rebuild_interaction_expression"
STRATEGY_REBUILD_RANK = "rebuild_cultivation_rank"
STRATEGY_SESSION_STRUCTURE = "session_structure"  # 课次结构：映射引用后删 source 行
STRATEGY_ASSIGNMENT_COEXIST = "assignment_coexist"
STRATEGY_GRADE_PUBLICATIONS = "grade_publications"  # 保留快照，迁入目标版本序列
STRATEGY_KEEP_BILLING_SCOPE = "keep_billing_scope"  # 账单范围不随课堂归并变化
STRATEGY_BEHAVIOR_RECEIPTS = "immutable_behavior_receipts"
STRATEGY_IMMUTABLE_RECEIPTS = "immutable_request_receipts"
STRATEGY_COLLECTION_OBSERVATIONS = "immutable_collection_observations"
STRATEGY_SCOPE_REVIEW = "scope_review"  # 读者/参与者范围尚无安全迁移规则，预检阻断
STRATEGY_SCHEDULE_REVIEW = "schedule_review"  # 教务课次身份不可按本地序号猜测重绑
STRATEGY_LINKS = "links"                      # 收尾统一处理
STRATEGY_ATTENDANCE_HISTORY = "attendance_history"
MAX_SNAPSHOT_ROWS = 100000
MAX_SNAPSHOT_BYTES = 32 * 1024 * 1024


@dataclass(frozen=True)
class MergeRule:
    strategy: str
    offering_column: str = "class_offering_id"
    conflict_key: tuple[str, ...] = ()
    session_ref_column: str = ""  # 非空 ⇒ 该列引用 class_offering_sessions.id，需按课次映射改写


def _rules() -> dict[str, MergeRule]:
    repoint_tables = [
        "ai_chat_sessions", "ai_workspace_course_questions", "ai_psychology_profiles", "ai_usage_log", "assessment_plans",
        "assignment_group_bindings", "assignment_classification_revisions", "chat_logs", "chunked_uploads", "classroom_behavior_events",
        "classroom_behavior_profiles", "classroom_live_activities", "classroom_live_help_signals",
        "classroom_live_questions", "classroom_todos", "course_files", "cultivation_alerts",
        "cultivation_score_events", "discussion_attachments", "group_assignment_member_results",
        "group_invitations", "group_schemes", "learning_stage_exam_attempts", "lesson_plans",
        "message_center_notifications", "peer_reviews", "private_message_ai_jobs",
        "private_message_attachments", "private_message_audit_logs", "private_messages",
        "smart_classroom_checkin_sessions", "smart_classroom_checkin_students",
        "smart_classroom_schedule_items", "student_growth_events",
        "student_learning_path_item_states", "student_portfolio_items", "study_groups",
        "teacher_academic_course_exam_items", "teacher_academic_exam_roster_items",
        "teacher_academic_exam_roster_students", "teacher_evaluations",
    ]
    guarded = {
        "learning_progress_snapshots": ("student_id",),
        "learning_stage_status": ("student_id", "stage_key"),
        "learning_certificates": ("student_id", "stage_key"),
        "learning_material_progress": ("student_id", "material_id"),
        "cultivation_weekly_snapshots": ("student_id", "week_start"),
        "cultivation_score_event_archives": ("student_id", "archive_month", "event_type", "component"),
        "classroom_retake_students": ("student_id",),
        # 智慧课堂考勤来源 ↔ 课堂链接：同一考勤来源同时挂在两个课堂上要人工收口，
        # 否则 UNIQUE(binding_id, class_offering_id) 会在改指时撞键。
        "smart_attendance_source_offerings": ("binding_id",),
    }
    # 聚合缓存/统计类：教师行两边必然重复（如行为状态、表情统计），
    # 保留主课堂侧、source 冲突行随快照归档后去重，不阻断合并。
    dedup = {
        "classroom_behavior_states": ("user_role", "user_pk"),
        "smart_attendance_student_advice": ("student_id", "fingerprint"),
        "emoji_usage_stats": ("user_id", "user_role", "emoji_type", "emoji_key"),
        "custom_emojis": ("owner_user_id", "owner_user_role", "file_hash"),
        "course_material_assignments": ("material_id",),
        "smart_attendance_daily_tasks": ("teacher_id", "task_type", "task_date"),
    }
    keep_target = [
        "ai_class_configs", "discussion_mood_snapshots", "chat_log_migrations",
        "academic_final_material_batches",
    ]

    rules: dict[str, MergeRule] = {}
    for table in repoint_tables:
        rules[table] = MergeRule(STRATEGY_REPOINT)
    for table, key in guarded.items():
        rules[table] = MergeRule(STRATEGY_REPOINT_GUARDED, conflict_key=key)
    for table, key in dedup.items():
        rules[table] = MergeRule(STRATEGY_DEDUP_SKIP, conflict_key=key)
    for table in keep_target:
        rules[table] = MergeRule(STRATEGY_KEEP_TARGET)
    for table in ("interaction_expression_snapshots", "interaction_expression_refresh_state"):
        rules[table] = MergeRule(STRATEGY_REBUILD_EXPRESSION)
    rules["assignments"] = MergeRule(STRATEGY_ASSIGNMENT_COEXIST)
    rules["grade_publications"] = MergeRule(STRATEGY_GRADE_PUBLICATIONS)
    rules["ai_review_reservations"] = MergeRule(STRATEGY_KEEP_BILLING_SCOPE)
    rules["behavior_write_inbox"] = MergeRule(STRATEGY_BEHAVIOR_RECEIPTS)
    rules["behavior_collection_observations"] = MergeRule(STRATEGY_COLLECTION_OBSERVATIONS)
    rules["login_attendance_rounds"] = MergeRule(STRATEGY_ATTENDANCE_HISTORY)
    rules["smart_attendance_write_bindings"] = MergeRule(STRATEGY_ATTENDANCE_HISTORY)
    rules["smart_attendance_auto_sync"] = MergeRule(STRATEGY_ATTENDANCE_HISTORY)
    rules["login_attendance_policies"] = MergeRule(STRATEGY_KEEP_TARGET)
    # Lesson mappings are cached assertions of the original classroom scope.
    # Preserve them in the merge snapshot, never remap by local lesson order.
    rules["smart_attendance_session_links"] = MergeRule(STRATEGY_KEEP_TARGET)
    rules["smart_attendance_course_links"] = MergeRule(STRATEGY_KEEP_TARGET)
    rules["smart_attendance_alignment_requests"] = MergeRule(STRATEGY_IMMUTABLE_RECEIPTS)
    rules["smart_attendance_calendar_receipts"] = MergeRule(STRATEGY_IMMUTABLE_RECEIPTS)
    # A single-student correction authorizes its original school round only.
    # The nullable live references may be cleared; origin_scope_json must not move.
    rules["smart_attendance_student_corrections"] = MergeRule(STRATEGY_IMMUTABLE_RECEIPTS)
    rules["approval_requests"] = MergeRule(STRATEGY_REPOINT)
    rules["class_offering_sessions"] = MergeRule(STRATEGY_SESSION_STRUCTURE)
    rules["class_offering_class_links"] = MergeRule(STRATEGY_LINKS, offering_column="offering_id")
    # 课次引用列（这三张的 offering 列策略见各自条目）
    rules["class_offering_learning_materials"] = MergeRule(
        STRATEGY_DEDUP_SKIP, conflict_key=("session_id", "material_id"), session_ref_column="session_id"
    )
    rules["class_offering_git_learning_bindings"] = MergeRule(
        STRATEGY_DEDUP_SKIP, conflict_key=("repository_id", "lesson_order"), session_ref_column="session_id"
    )
    rules["learning_material_progress"] = MergeRule(
        STRATEGY_REPOINT_GUARDED, conflict_key=("student_id", "material_id"), session_ref_column="session_id"
    )
    rules["session_material_generation_tasks"] = MergeRule(
        STRATEGY_REPOINT, session_ref_column="session_id"
    )
    for table in ("smart_classroom_checkin_sessions", "smart_classroom_checkin_students"):
        rules[table] = MergeRule(STRATEGY_REPOINT, session_ref_column="session_id")
    # These are operational scope columns, not merely historical labels. Moving
    # them to the combined classroom could silently broaden the audience.
    rules["blog_posts"] = MergeRule(STRATEGY_SCOPE_REVIEW, offering_column="visible_class_offering_id")
    rules["polls"] = MergeRule(STRATEGY_SCOPE_REVIEW, offering_column="origin_class_offering_id")
    rules["poll_assignments"] = MergeRule(STRATEGY_SCOPE_REVIEW)
    # These scopes have no reviewed remapping rule yet. Empty tables permit a
    # normal merge, populated source scopes keep the existing fail-closed rule.
    rules["cultivation_rank_scopes"] = MergeRule(STRATEGY_REBUILD_RANK)
    rules["mg_classroom_access"] = MergeRule(STRATEGY_SCOPE_REVIEW, offering_column="offering_id")
    for table in ("session_knowledge_trees", "wanderer_action_log", "wanderer_social_inbox",
                  "project_topic_dispatch_drafts", "project_topic_dispatches"):
        rules[table] = MergeRule(STRATEGY_SCOPE_REVIEW)
    # These identities drive future approved schedule writes. Unlike attendance
    # history, mapping by order_index (or nearest session) can change the wrong
    # lesson, and multiple source bindings may collide on teacher/semester/session.
    # Empty tables are safe; source-side identities require an explicit migration
    # design before they can be moved, deduplicated or deleted.
    for table in ("academic_schedule_session_bindings", "academic_schedule_change_session_links"):
        rules[table] = MergeRule(STRATEGY_SCHEDULE_REVIEW)
    return rules


MERGE_RULES: dict[str, MergeRule] = _rules()

MERGE_TABLE_LABELS = {
    "cultivation_rank_scopes": "课堂修炼排名缓存", "mg_classroom_access": "小游戏课堂访问设置",
    "project_topic_dispatch_drafts": "项目选题分配草稿", "project_topic_dispatches": "项目选题分配记录",
    "ai_chat_sessions": "AI课堂对话", "ai_psychology_profiles": "AI学习分析", "ai_usage_log": "AI用量历史",
    "behavior_write_inbox": "行为写入回执",
    "behavior_collection_observations": "计时采集证据",
    "session_knowledge_trees": "课堂知识树",
    "wanderer_action_log": "散修课堂行为历史",
    "wanderer_social_inbox": "散修课堂消息任务",
    "assessment_plans": "考核计划", "assignment_group_bindings": "作业分组", "assignment_classification_revisions": "作业分类历史",
    "chat_logs": "课堂讨论", "chunked_uploads": "分块上传", "classroom_behavior_events": "课堂行为记录",
    "classroom_behavior_profiles": "课堂学习画像", "classroom_live_activities": "现场互动", "classroom_live_help_signals": "课堂求助",
    "classroom_live_questions": "课堂提问", "classroom_todos": "课堂待办", "course_files": "课程文件",
    "cultivation_alerts": "学习提醒", "cultivation_score_events": "成长积分", "discussion_attachments": "讨论附件",
    "group_assignment_member_results": "小组作业成员成绩", "group_invitations": "小组邀请", "group_schemes": "分组方案",
    "learning_stage_exam_attempts": "学习阶段考试", "lesson_plans": "教案", "message_center_notifications": "消息通知",
    "peer_reviews": "同伴评价", "private_message_ai_jobs": "私信AI回复任务", "private_message_attachments": "私信附件",
    "private_message_audit_logs": "私信处理记录", "private_messages": "私信", "smart_classroom_checkin_sessions": "课堂考勤场次",
    "smart_classroom_checkin_students": "学生考勤记录", "smart_classroom_schedule_items": "智慧课堂课表",
    "student_growth_events": "学生成长记录", "student_learning_path_item_states": "学生学习路径",
    "student_portfolio_items": "学生作品档案", "study_groups": "学习小组", "teacher_academic_course_exam_items": "教务考试安排",
    "teacher_academic_exam_roster_items": "教务考试名册", "teacher_academic_exam_roster_students": "教务考试考生",
    "teacher_evaluations": "教师评学文档", "learning_progress_snapshots": "学习进度", "learning_stage_status": "学习阶段状态",
    "learning_certificates": "学习证书", "learning_material_progress": "材料学习记录", "cultivation_weekly_snapshots": "每周成长统计",
    "cultivation_score_event_archives": "成长积分历史", "classroom_retake_students": "重修名单", "classroom_behavior_states": "课堂行为状态",
    "smart_attendance_student_advice": "考勤建议", "emoji_usage_stats": "课堂表情统计", "custom_emojis": "课堂自定义表情",
    "poll_assignments": "课堂投票分配", "course_material_assignments": "课堂材料分配", "smart_attendance_daily_tasks": "每日考勤任务",
    "ai_class_configs": "课堂AI配置", "discussion_mood_snapshots": "讨论状态分析", "chat_log_migrations": "讨论迁移记录",
    "academic_final_material_batches": "期末材料批次", "assignments": "作业（保留各份作业及其提交）",
    "grade_publications": "成绩公布历史", "ai_review_reservations": "AI复核计费预约", "class_offering_sessions": "课堂课次",
    "ai_workspace_course_questions": "AI 工作台提问的课堂归属",
    "interaction_expression_snapshots": "互动表达记录（合班后重算）",
    "interaction_expression_refresh_state": "互动表达刷新记录（合班后重算）",
    "class_offering_class_links": "合班名单", "class_offering_learning_materials": "课次材料绑定",
    "session_material_generation_tasks": "课时文档生成任务", "blog_posts": "课堂定向博客", "polls": "课堂发起投票",
    "smart_attendance_source_offerings": "智慧课堂考勤来源",
    "academic_schedule_session_bindings": "教务课次同步身份",
    "academic_schedule_change_session_links": "教务调停课关联",
    "class_offering_git_learning_bindings": "Git课次教材同步规则",
}

# 自身/合并机制表——不参与迁移
IGNORED_OFFERING_TABLES = {
    "class_offerings",
    "offering_merge_archives",
    "offering_merge_logs",
}


class OfferingMergeError(ValueError):
    """合并前置条件或执行校验失败。"""


def _now_iso() -> str:
    return china_now().replace(tzinfo=None).isoformat(timespec="seconds")


def _offering_column_tables(conn: Any) -> dict[str, str]:
    """实际库中所有含 offering 引用列的表 → 列名（engine-aware）。"""
    engine = get_configured_db_engine()
    found: dict[str, str] = {}
    if engine == "postgres":
        rows = conn.execute(
            """
            SELECT table_name, column_name FROM information_schema.columns
            WHERE table_schema = 'public'
              AND column_name IN ('class_offering_id', 'offering_id', 'visible_class_offering_id', 'origin_class_offering_id')
            """
        ).fetchall()
        for row in rows:
            found[str(row["table_name"])] = str(row["column_name"])
    else:
        tables = [
            str(row["name"])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        ]
        for table in tables:
            for col in conn.execute(f"PRAGMA table_info({table})").fetchall():
                if str(col["name"]) in ("class_offering_id", "offering_id", "visible_class_offering_id", "origin_class_offering_id"):
                    found[table] = str(col["name"])
    return found


def _active_grade_source_conflicts(conn: Any, target_id: int, source_ids: list[int]) -> int:
    """每个课堂只能有一个生效的成绩考勤来源（部分唯一索引）；两边都有则算冲突。"""
    if not source_ids:
        return 0
    placeholders = ",".join("?" for _ in source_ids)
    target_active = conn.execute(
        "SELECT COUNT(*) AS n FROM smart_attendance_source_offerings "
        "WHERE class_offering_id = ? AND link_state = 'active' AND is_grade_source = 1",
        (int(target_id),),
    ).fetchone()
    if not target_active or not int(target_active["n"] or 0):
        return 0
    source_active = conn.execute(
        f"SELECT COUNT(*) AS n FROM smart_attendance_source_offerings "
        f"WHERE class_offering_id IN ({placeholders}) AND link_state = 'active' AND is_grade_source = 1",
        tuple(int(value) for value in source_ids),
    ).fetchone()
    return int(source_active["n"] or 0) if source_active else 0


def find_unregistered_offering_tables(conn: Any) -> list[str]:
    """守卫：实际存在但未登记进 MERGE_RULES 的挂表（应为空）。"""
    actual = _offering_column_tables(conn)
    return sorted(set(actual) - set(MERGE_RULES) - IGNORED_OFFERING_TABLES)


# ---------------------------------------------------------------------------
# 候选检测
# ---------------------------------------------------------------------------

def find_merge_candidates(conn: Any, teacher_id: int) -> list[dict[str, Any]]:
    """同教师+课程+学期存在多个课堂且班级互斥 → 合并候选组。"""
    rows = conn.execute(
        """
        SELECT o.id, o.course_id, o.semester_id, COALESCE(o.semester, '') AS semester,
               c.name AS course_name, cl.name AS class_name,
               COALESCE(c.academic_metadata_json, '') AS course_metadata
        FROM class_offerings o
        JOIN courses c ON c.id = o.course_id
        JOIN classes cl ON cl.id = o.class_id
        WHERE o.teacher_id = ?
        ORDER BY o.course_id, o.id
        """,
        (int(teacher_id),),
    ).fetchall()

    groups: dict[tuple, list[dict[str, Any]]] = {}
    for row in rows:
        item = dict(row)
        key = (int(item["course_id"]), str(item["semester_id"] or item["semester"]))
        groups.setdefault(key, []).append(item)

    candidates: list[dict[str, Any]] = []
    for (course_id, _semester_key), items in groups.items():
        if len(items) < 2:
            continue
        class_sets = {
            int(item["id"]): set(offering_class_ids(conn, int(item["id"])))
            for item in items
        }
        seen: set[int] = set()
        disjoint = True
        for ids in class_sets.values():
            if ids & seen:
                disjoint = False
                break
            seen |= ids
        if not disjoint:
            continue
        academic_confirmed = False
        try:
            metadata = json.loads(items[0].get("course_metadata") or "{}")
            academic_confirmed = len(metadata.get("combined_admin_classes") or []) > 1
        except (TypeError, ValueError):
            pass
        offerings = []
        for item in items:
            offering_id = int(item["id"])
            stats_row = conn.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM assignments a WHERE a.class_offering_id = ?) AS assignment_count,
                    (SELECT COUNT(*) FROM class_offering_sessions s WHERE s.class_offering_id = ?) AS session_count
                """,
                (offering_id, offering_id),
            ).fetchone()
            student_count = 0
            class_ids = sorted(class_sets[offering_id])
            if class_ids:
                placeholders = ",".join("?" for _ in class_ids)
                student_count = int(
                    conn.execute(
                        f"""
                        SELECT COUNT(*) AS n FROM students
                        WHERE class_id IN ({placeholders})
                          AND COALESCE(enrollment_status, 'active') = 'active'
                        """,
                        tuple(class_ids),
                    ).fetchone()["n"]
                )
            offerings.append(
                {
                    "offering_id": offering_id,
                    "class_name": item["class_name"],
                    "class_ids": class_ids,
                    "student_count": student_count,
                    "assignment_count": int(stats_row["assignment_count"]),
                    "session_count": int(stats_row["session_count"]),
                }
            )
        recommended = max(
            offerings,
            key=lambda o: (o["session_count"], o["assignment_count"], -o["offering_id"]),
        )
        candidates.append(
            {
                "course_id": course_id,
                "course_name": items[0]["course_name"],
                "semester": items[0]["semester"],
                "academic_confirmed_combined": academic_confirmed,
                "offerings": offerings,
                "recommended_target_id": recommended["offering_id"],
            }
        )
    return candidates


# ---------------------------------------------------------------------------
# 预检 / dry-run
# ---------------------------------------------------------------------------

def _load_merge_offerings(
    conn: Any, *, teacher_id: int, target_offering_id: int, source_offering_ids: list[int]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    source_ids = sorted({int(v) for v in source_offering_ids if int(v) > 0})
    if not source_ids:
        raise OfferingMergeError("请至少选择一个被合并课堂")
    if int(target_offering_id) in source_ids:
        raise OfferingMergeError("主课堂不能同时作为被合并课堂")
    all_ids = [int(target_offering_id), *source_ids]
    placeholders = ",".join("?" for _ in all_ids)
    rows = conn.execute(
        f"""
        SELECT o.*, c.name AS course_name, cl.name AS class_name
        FROM class_offerings o
        JOIN courses c ON c.id = o.course_id
        JOIN classes cl ON cl.id = o.class_id
        WHERE o.id IN ({placeholders})
        """,
        tuple(all_ids),
    ).fetchall()
    by_id = {int(row["id"]): dict(row) for row in rows}
    missing = [oid for oid in all_ids if oid not in by_id]
    if missing:
        raise OfferingMergeError(f"课堂不存在：#{'、#'.join(str(m) for m in missing)}")
    for offering in by_id.values():
        if int(offering["teacher_id"]) != int(teacher_id):
            raise OfferingMergeError("只能合并您本人的课堂")
    target = by_id[int(target_offering_id)]
    sources = [by_id[oid] for oid in source_ids]
    semester_key = str(target.get("semester_id") or target.get("semester") or "")
    for source in sources:
        if int(source["course_id"]) != int(target["course_id"]):
            raise OfferingMergeError("只能合并同一门课程的课堂")
        if str(source.get("semester_id") or source.get("semester") or "") != semester_key:
            raise OfferingMergeError("只能合并同一学期的课堂")
    class_seen: set[int] = set()
    for offering in [target, *sources]:
        ids = set(_read_offering_class_ids(conn, offering))
        if ids & class_seen:
            raise OfferingMergeError("课堂之间存在重叠班级，不能视为双开合并")
        class_seen |= ids
    return target, sources


def _read_offering_class_ids(conn: Any, offering: dict) -> list[int]:
    """Preview cannot run the membership module's legacy lazy migration."""
    rows = conn.execute(
        "SELECT class_id FROM class_offering_class_links WHERE offering_id = ? ORDER BY is_primary DESC, id",
        (int(offering["id"]),),
    ).fetchall() if _table_exists(conn, "class_offering_class_links") else []
    return [int(row["class_id"]) for row in rows] or [int(offering["class_id"])]


def _table_exists(conn: Any, table: str) -> bool:
    if get_configured_db_engine() == "postgres":
        row = conn.execute(
            "SELECT 1 FROM information_schema.tables WHERE table_schema='public' AND table_name = ?",
            (table,),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
            (table,),
        ).fetchone()
    return bool(row)


def _count_rows(conn: Any, table: str, column: str, offering_ids: list[int]) -> int:
    placeholders = ",".join("?" for _ in offering_ids)
    row = conn.execute(
        f"SELECT COUNT(*) AS n FROM {table} WHERE {column} IN ({placeholders})",
        tuple(offering_ids),
    ).fetchone()
    return int(row["n"])


def _conflict_count(
    conn: Any, table: str, column: str, conflict_key: tuple[str, ...],
    target_id: int, source_ids: list[int],
) -> int:
    join_clause = " AND ".join(f"a.{col} = b.{col}" for col in conflict_key)
    placeholders = ",".join("?" for _ in source_ids)
    row = conn.execute(
        f"""
        SELECT COUNT(*) AS n
        FROM {table} a
        JOIN {table} b ON {join_clause}
        WHERE a.{column} IN ({placeholders})
          AND b.{column} = ?
        """,
        (*source_ids, target_id),
    ).fetchone()
    return int(row["n"])


def build_merge_preview(
    conn: Any, *, teacher_id: int, target_offering_id: int, source_offering_ids: list[int]
) -> dict[str, Any]:
    """只读 dry-run：每表迁移行数、去重丢弃数、冲突阻断、课次对齐。"""
    unregistered = find_unregistered_offering_tables(conn)
    if unregistered:
        raise OfferingMergeError(
            f"有 {len(unregistered)} 类课堂业务尚未登记合班处理规则，为防数据丢失已拒绝合并，请联系管理员核对。"
        )
    target, sources = _load_merge_offerings(
        conn,
        teacher_id=teacher_id,
        target_offering_id=target_offering_id,
        source_offering_ids=source_offering_ids,
    )
    source_ids = [int(s["id"]) for s in sources]
    before_hash = _snapshot_hash(_snapshot_offerings(conn, [int(target["id"]), *source_ids]))

    tables: list[dict[str, Any]] = []
    blockers: list[str] = []
    warnings: list[str] = []
    from .login_attendance_lifecycle_service import blockers as attendance_blockers
    blockers.extend(attendance_blockers(conn,[int(target["id"]),*source_ids],merging=True))
    for table, rule in sorted(MERGE_RULES.items()):
        if rule.strategy == STRATEGY_LINKS or not _table_exists(conn, table):
            continue
        source_rows = _count_rows(conn, table, rule.offering_column, source_ids)
        label = MERGE_TABLE_LABELS.get(table, "课堂关联记录")
        entry: dict[str, Any] = {
            "table": table,
            "label": label,
            "strategy": rule.strategy,
            "source_rows": source_rows,
        }
        if source_rows and rule.strategy == STRATEGY_ATTENDANCE_HISTORY:
            warnings.append(f"{label}：{source_rows} 条历史保留稳定记录编号与原课次时间，迁入主课堂历史点名；不会按课次序号改绑远端课程。")
        if source_rows and rule.strategy == STRATEGY_SCOPE_REVIEW:
            blockers.append(
                f"{label}：{source_rows} 条记录仍使用原课堂作为读者或参与者范围。"
                "请先在对应业务核对并调整范围；合班不能替作者扩大可见范围。"
            )
        if rule.strategy == STRATEGY_BEHAVIOR_RECEIPTS:
            participant_ids = [int(target["id"]), *source_ids]
            placeholders = ",".join("?" for _ in participant_ids)
            pending = int(conn.execute(
                f"SELECT COUNT(*) AS n FROM behavior_write_inbox WHERE class_offering_id IN ({placeholders}) AND state IN ('pending','quarantined')",
                tuple(participant_ids),
            ).fetchone()["n"])
            if pending:
                blockers.append(f"行为记录还有 {pending} 批等待落库或已隔离待修复，请等待后台完成或由管理员处理隔离批次后重新预览合班。")
            if source_rows:
                warnings.append(f"行为写入回执：{source_rows} 批保留原课堂编号和去重标识；已落库的行为记录随课堂迁移。")
        if source_rows and rule.strategy == STRATEGY_SCHEDULE_REVIEW:
            blockers.append(
                f"{label}：被并课堂有 {source_rows} 条教务课次关联，暂不支持自动迁移。"
                "按本地课次序号合并可能使后续调停课改错课次；请先核对教务课次身份并完成关联迁移，"
                "本次不会改绑或删除这些记录。"
            )
        if source_rows and rule.strategy == STRATEGY_COLLECTION_OBSERVATIONS:
            warnings.append(
                f"{label}：{source_rows} 条证据保留原课堂编号、账号和批次标识，并纳入合班快照。"
                "不会改写为主课堂的新观测或重新累计学时；历史证据须结合合班来源核对。"
            )
        if source_rows and rule.strategy == STRATEGY_REPOINT_GUARDED:
            conflicts = _conflict_count(
                conn, table, rule.offering_column, rule.conflict_key,
                int(target["id"]), source_ids,
            )
            if table == "smart_attendance_source_offerings":
                conflicts += _active_grade_source_conflicts(conn, int(target["id"]), source_ids)
            entry["conflicts"] = conflicts
            if conflicts:
                blockers.append(
                    f"{label}：{conflicts} 条同一学生或业务条目的记录在主课堂与被并课堂重复，"
                    "可能是转班学生的历史数据，请先人工处理"
                )
        if source_rows and rule.strategy == STRATEGY_DEDUP_SKIP:
            duplicates = _conflict_count(
                conn, table, rule.offering_column, rule.conflict_key,
                int(target["id"]), source_ids,
            )
            entry["dedup_dropped"] = duplicates
            if duplicates:
                warnings.append(f"{label}：{duplicates} 条与主课堂重复的下发/关联将去重（快照保留）")
        if source_rows and rule.strategy == STRATEGY_KEEP_TARGET:
            warnings.append(f"{label}：保留主课堂配置，被并课堂的 {source_rows} 条归档后删除")
        if table == "interaction_expression_snapshots":
            warnings.append("互动表达将按合班后的活动与名单重新整理。")
        if source_rows and rule.strategy == STRATEGY_KEEP_BILLING_SCOPE:
            warnings.append(
                f"{label}：{source_rows} 条历史 AI 复核预约保留原计费课堂和每日额度，"
                "仍可按预约编号完成或释放；合并后的新调用使用主课堂额度。"
            )
        if source_rows and rule.strategy == STRATEGY_GRADE_PUBLICATIONS:
            offering_ids = [int(target["id"]), *source_ids]
            placeholders = ",".join("?" for _ in offering_ids)
            active_count = int(conn.execute(
                f"SELECT COUNT(*) AS n FROM grade_publications "
                f"WHERE class_offering_id IN ({placeholders}) AND status = 'active'",
                tuple(offering_ids),
            ).fetchone()["n"])
            if active_count > 1:
                blockers.append(
                    "成绩公布：参与合并的课堂有多份当前公布成绩。"
                    "请在各课堂的成绩公布页核对并撤回不再保留的公布，剩余最多一份后重试；"
                    "合并不会替您撤回或重新公布成绩。"
                )
            warnings.append(
                f"成绩公布：{source_rows} 份公布历史将保留原记录、学生分数、来源和状态，"
                "版本号按原顺序续接主课堂；原课堂和版本号保存在合并快照。"
            )
        tables.append(entry)

    target_orders = {
        int(row["order_index"])
        for row in conn.execute(
            "SELECT order_index FROM class_offering_sessions WHERE class_offering_id = ?",
            (int(target["id"]),),
        ).fetchall()
    }
    unmatched_sessions = 0
    for source_id in source_ids:
        for row in conn.execute(
            "SELECT order_index FROM class_offering_sessions WHERE class_offering_id = ?",
            (source_id,),
        ).fetchall():
            if int(row["order_index"]) not in target_orders:
                unmatched_sessions += 1
    if unmatched_sessions:
        warnings.append(
            f"被并课堂有 {unmatched_sessions} 个课次在主课堂无同序号课次，其材料/记录将挂到主课堂最近课次"
        )
    if not target_orders:
        for table, rule in MERGE_RULES.items():
            if not rule.session_ref_column or not _table_exists(conn, table):
                continue
            placeholders = ",".join("?" for _ in source_ids)
            row = conn.execute(
                f"SELECT COUNT(*) AS n FROM {table} WHERE {rule.offering_column} IN ({placeholders}) "
                f"AND {rule.session_ref_column} IS NOT NULL AND {rule.session_ref_column} > 0",
                tuple(source_ids),
            ).fetchone()
            if int(row["n"]):
                blockers.append(f"{MERGE_TABLE_LABELS.get(table, '课堂记录')}：主课堂没有课次，无法保留源课堂的 {int(row['n'])} 条课次关联。请先安排主课堂课次。")
    if _table_exists(conn, "session_material_generation_tasks"):
        participant_ids = [int(target["id"]), *source_ids]
        placeholders = ",".join("?" for _ in participant_ids)
        running = conn.execute(
            f"SELECT COUNT(*) AS n FROM session_material_generation_tasks WHERE class_offering_id IN ({placeholders}) AND status = 'running'",
            tuple(participant_ids),
        ).fetchone()
        if int(running["n"]):
            blockers.append("参与合班的课堂仍有正在生成的课时文档，请等待生成完成后重新预览；本操作不会取消生成任务。")

    after_hash = _snapshot_hash(_snapshot_offerings(conn, [int(target["id"]), *source_ids]))
    if before_hash != after_hash:
        raise OfferingMergeError("预检期间课堂数据已变化，请重新预览后确认")

    return {
        "target": {
            "offering_id": int(target["id"]),
            "course_name": target["course_name"],
            "class_name": target["class_name"],
        },
        "sources": [
            {"offering_id": int(s["id"]), "class_name": s["class_name"]} for s in sources
        ],
        "tables": [t for t in tables if t["source_rows"]],
        "total_source_rows": sum(t["source_rows"] for t in tables),
        "blockers": blockers,
        "warnings": warnings,
        "can_execute": not blockers,
        "review_hash": after_hash,
    }


# ---------------------------------------------------------------------------
# 执行
# ---------------------------------------------------------------------------

def _snapshot_offerings(conn: Any, offering_ids: list[int]) -> dict[str, Any]:
    payload: dict[str, Any] = {"offerings": [], "tables": {}, "contexts": {}}
    placeholders = ",".join("?" for _ in offering_ids)
    total_rows = 0
    total_bytes = 0

    def rows(sql, params=()):
        nonlocal total_rows, total_bytes
        result = []
        cursor = conn.execute(sql, params)
        while True:
            batch = cursor.fetchmany(200)
            if not batch:
                break
            for item in batch:
                value = dict(item)
                total_rows += 1
                total_bytes += len(json.dumps(value, ensure_ascii=False, default=str).encode("utf-8"))
                if total_rows > MAX_SNAPSHOT_ROWS or total_bytes > MAX_SNAPSHOT_BYTES:
                    raise OfferingMergeError("课堂关联数据超过单次合班快照上限，请分组整理后重试；本次未执行迁移。")
                result.append(value)
        return result

    payload["offerings"] = rows(f"SELECT * FROM class_offerings WHERE id IN ({placeholders})", tuple(offering_ids))
    for table, rule in MERGE_RULES.items():
        # These rows consist entirely of rebuildable audience projections and
        # short-lived worker leases. Neither is a source fact reviewed for merge.
        if rule.strategy in (STRATEGY_REBUILD_EXPRESSION, STRATEGY_REBUILD_RANK):
            continue
        if not _table_exists(conn, table):
            continue
        items = rows(f"SELECT * FROM {table} WHERE {rule.offering_column} IN ({placeholders})", tuple(offering_ids))
        if items:
            payload["tables"][table] = items
    if payload["tables"].get("grade_publications") and _table_exists(conn, "grade_publication_students"):
        publication_ids = [int(row["id"]) for row in payload["tables"]["grade_publications"]]
        params = ",".join("?" for _ in publication_ids)
        payload["tables"]["grade_publication_students"] = rows(
            f"SELECT * FROM grade_publication_students WHERE publication_id IN ({params})",
            tuple(publication_ids),
        )
    if _table_exists(conn, "ai_review_daily_counters"):
        payload["tables"]["ai_review_daily_counters"] = rows(
            f"SELECT * FROM ai_review_daily_counters WHERE scope_type = 'offering' AND scope_id IN ({placeholders})",
            tuple(str(offering_id) for offering_id in offering_ids),
        )
    course_ids = sorted({int(item["course_id"]) for item in payload["offerings"]})
    class_ids = sorted({class_id for item in payload["offerings"] for class_id in _read_offering_class_ids(conn, item)})
    for name, ids in (("courses", course_ids), ("classes", class_ids)):
        if ids:
            params = ",".join("?" for _ in ids)
            payload["contexts"][name] = rows(f"SELECT * FROM {name} WHERE id IN ({params})", tuple(ids))
    if class_ids and _table_exists(conn, "students"):
        params = ",".join("?" for _ in class_ids)
        payload["contexts"]["student_memberships"] = rows(
            f"SELECT id,class_id FROM students WHERE class_id IN ({params})", tuple(class_ids))
    return payload


def _snapshot_hash(snapshot: dict[str, Any]) -> str:
    """Bind values and row identities, never just the displayed table counts."""
    canonical = {}
    for name, rows in {"class_offerings": snapshot["offerings"], **snapshot["tables"], **snapshot.get("contexts", {})}.items():
        canonical[name] = sorted(json.dumps(row, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":")) for row in rows)
    policy = {name: vars(rule) for name, rule in sorted(MERGE_RULES.items())}
    return hashlib.sha256(json.dumps({"rows": canonical, "policy": policy}, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def _session_id_map(conn: Any, target_id: int, source_ids: list[int]) -> dict[int, int]:
    """source 课次 id → target 课次 id（按 order_index；无同序号则挂最近课次）。"""
    target_rows = conn.execute(
        "SELECT id, order_index FROM class_offering_sessions WHERE class_offering_id = ? ORDER BY order_index",
        (target_id,),
    ).fetchall()
    by_order = {int(r["order_index"]): int(r["id"]) for r in target_rows}
    ordered = sorted(by_order)
    mapping: dict[int, int] = {}
    for source_id in source_ids:
        for row in conn.execute(
            "SELECT id, order_index FROM class_offering_sessions WHERE class_offering_id = ?",
            (source_id,),
        ).fetchall():
            order = int(row["order_index"])
            if order in by_order:
                mapping[int(row["id"])] = by_order[order]
            elif ordered:
                fallback = max((o for o in ordered if o <= order), default=ordered[0])
                mapping[int(row["id"])] = by_order[fallback]
    return mapping


def _merge_duplicate_material_publications(conn: Any, source_id: int, target_id: int) -> None:
    rows = conn.execute(
        """
        SELECT target.id, target.publication_mode AS target_mode, source.publication_mode AS source_mode,
               target.assigned_by_teacher_id AS target_actor, source.assigned_by_teacher_id AS source_actor,
               m.teacher_id AS material_owner
        FROM course_material_assignments target
        JOIN course_material_assignments source ON source.material_id = target.material_id
        JOIN course_materials m ON m.id = target.material_id
        WHERE source.class_offering_id = ? AND target.class_offering_id = ?
        """,
        (source_id, target_id),
    ).fetchall()
    explicit_modes = {"explicit", "explicit_archive"}
    archive_modes = {"archive", "explicit_archive"}
    for row in rows:
        source_mode, target_mode = row["source_mode"], row["target_mode"]
        modes = {source_mode, target_mode}
        if modes & explicit_modes:
            merged_mode = "explicit_archive" if modes & archive_modes else "explicit"
            actor = row["target_actor"] if target_mode in explicit_modes else row["source_actor"]
        elif modes & archive_modes:
            merged_mode = "archive"
            actor = row["target_actor"] if target_mode in archive_modes else row["source_actor"]
        elif source_mode is None and target_mode == "binding" and row["source_actor"] == row["material_owner"]:
            # Carry the existing legacy share forward without inferring how it was created.
            merged_mode, actor = None, row["source_actor"]
        else:
            continue
        if (merged_mode, actor) != (target_mode, row["target_actor"]):
            conn.execute(
                "UPDATE course_material_assignments SET publication_mode = ?, assigned_by_teacher_id = ? WHERE id = ?",
                (merged_mode, actor, row["id"]),
            )


def execute_offering_merge(
    conn: Any,
    *,
    teacher_id: int,
    target_offering_id: int,
    source_offering_ids: list[int],
    confirm_class_name: str = "",
    expected_review_hash: str = "",
) -> dict[str, Any]:
    """单事务执行合并；任何失败整体回滚（调用方负责 rollback/commit）。"""
    started = time.monotonic()
    preview = build_merge_preview(
        conn,
        teacher_id=teacher_id,
        target_offering_id=target_offering_id,
        source_offering_ids=source_offering_ids,
    )
    if not preview["can_execute"]:
        raise OfferingMergeError("预检存在阻断项，无法执行：" + "；".join(preview["blockers"]))
    target, sources = _load_merge_offerings(
        conn,
        teacher_id=teacher_id,
        target_offering_id=target_offering_id,
        source_offering_ids=source_offering_ids,
    )
    expected_confirm = str(target.get("class_name") or "").strip()
    if str(confirm_class_name or "").strip() != expected_confirm:
        raise OfferingMergeError(f"确认文本不匹配：请输入主课堂班级名「{expected_confirm}」")

    source_ids = [int(s["id"]) for s in sources]
    merge_token = f"merge-{int(target['id'])}-{uuid.uuid4().hex}"
    if not isinstance(conn, sqlite3.Connection) or not conn.in_transaction:
        begin_immediate_transaction(conn)
    # Publication writers lock this same offering row before assigning versions.
    # Acquire every participant in stable order, then re-check the live preview.
    if get_configured_db_engine() == "postgres":
        conn.execute("SELECT id FROM courses WHERE id = ? FOR UPDATE", (int(target["course_id"]),)).fetchone()
        for offering_id in sorted([int(target["id"]), *source_ids]):
            conn.execute("SELECT id FROM class_offerings WHERE id = ? FOR UPDATE", (offering_id,)).fetchone()
        participant_ids = [int(target["id"]), *source_ids]
        params = ",".join("?" for _ in participant_ids)
        conn.execute(
            f"SELECT id FROM assignments WHERE class_offering_id IN ({params}) ORDER BY id FOR UPDATE",
            tuple(participant_ids),
        ).fetchall()
        # A running publisher holds a job before its session; creators hold a
        # session before inserting a job. Never wait in the reverse order.
        try:
            class_ids = sorted({class_id for item in [target, *sources] for class_id in _read_offering_class_ids(conn, item)})
            for class_id in class_ids:
                conn.execute("SELECT id FROM classes WHERE id = ? FOR UPDATE NOWAIT", (class_id,)).fetchone()
            if _table_exists(conn, "session_material_generation_tasks"):
                conn.execute(f"SELECT id FROM session_material_generation_tasks WHERE class_offering_id IN ({params}) ORDER BY id FOR UPDATE NOWAIT", tuple(participant_ids)).fetchall()
            conn.execute(f"SELECT id FROM class_offering_sessions WHERE class_offering_id IN ({params}) ORDER BY id FOR UPDATE NOWAIT", tuple(participant_ids)).fetchall()
        except Exception as exc:
            if str(getattr(exc, "sqlstate", "")) == "55P03":
                raise OfferingMergeError("课次或生成任务正在更新，请稍后重新预览合班") from exc
            raise
    preview = build_merge_preview(
        conn, teacher_id=teacher_id, target_offering_id=target_offering_id,
        source_offering_ids=source_ids,
    )
    if not preview["can_execute"]:
        raise OfferingMergeError("课堂数据已变化，预检存在阻断项：" + "；".join(preview["blockers"]))
    if expected_review_hash and expected_review_hash != preview["review_hash"]:
        raise OfferingMergeError("课堂数据已变化，本次确认已失效，请重新预览合班")
    target, sources = _load_merge_offerings(
        conn, teacher_id=teacher_id, target_offering_id=target_offering_id,
        source_offering_ids=source_ids,
    )
    if str(confirm_class_name or "").strip() != str(target.get("class_name") or "").strip():
        raise OfferingMergeError("主课堂信息已变化，请重新预览并确认班级名")

    # 1. 快照（同事务：与迁移前状态强一致）
    snapshot = _snapshot_offerings(conn, [int(target["id"]), *source_ids])
    archive_id = execute_insert_returning_id(
        conn,
        """
        INSERT INTO offering_merge_archives (
            merge_token, teacher_id, target_offering_id, source_offering_ids_json, payload_json
        ) VALUES (?, ?, ?, ?, ?)
        """,
        (
            merge_token,
            int(teacher_id),
            int(target["id"]),
            json.dumps(source_ids),
            json.dumps(snapshot, ensure_ascii=False, default=str),
        ),
    )

    summary: dict[str, Any] = {}
    src_placeholders = ",".join("?" for _ in source_ids)

    from .login_attendance_lifecycle_service import archive_for_merge
    summary["login_attendance_rounds.archived"] = archive_for_merge(conn,int(target["id"]),source_ids,int(teacher_id))

    # 2. 课次映射（在任何 repoint 前算好并改写引用）
    session_map = _session_id_map(conn, int(target["id"]), source_ids)
    for table, rule in MERGE_RULES.items():
        if not rule.session_ref_column or not _table_exists(conn, table):
            continue
        updated = 0
        for old_id, new_id in session_map.items():
            cursor = conn.execute(
                f"UPDATE {table} SET {rule.session_ref_column} = ? "
                f"WHERE {rule.session_ref_column} = ? AND {rule.offering_column} IN ({src_placeholders})",
                (new_id, old_id, *source_ids),
            )
            updated += int(cursor.rowcount or 0)
        if updated:
            summary[f"{table}.session_remapped"] = updated

    # 3. 按目录迁移
    for table, rule in sorted(MERGE_RULES.items(), key=lambda item: (item[0] != "assignments", item[0])):
        if rule.strategy in (STRATEGY_LINKS, STRATEGY_SESSION_STRUCTURE, STRATEGY_ATTENDANCE_HISTORY):
            continue
        if not _table_exists(conn, table):
            continue
        column = rule.offering_column
        if rule.strategy in (STRATEGY_BEHAVIOR_RECEIPTS, STRATEGY_IMMUTABLE_RECEIPTS):
            # Preserve original scope in receipt columns/origin_scope_json.
            # Nullable live pointers may clear on deletion, but never repoint
            # an immutable school authorization into the merged classroom.
            summary[f"{table}.receipt_scope_preserved"] = _count_rows(conn, table, column, source_ids)
            continue
        if rule.strategy == STRATEGY_COLLECTION_OBSERVATIONS:
            # Like receipt tombstones, these immutable facts have no offering FK.
            # Repointing can collide on (actor, offering, batch), while re-keying
            # would invent a second fact for an already received/applied batch.
            # Keep the original scope and full snapshot for lineage-based review.
            summary[f"{table}.observation_scope_preserved"] = _count_rows(conn, table, column, source_ids)
            continue
        if rule.strategy == STRATEGY_KEEP_BILLING_SCOPE:
            count = _count_rows(conn, table, column, source_ids)
            if count:
                summary[f"{table}.billing_scope_preserved"] = count
            continue
        if rule.strategy == STRATEGY_GRADE_PUBLICATIONS:
            next_version = int(conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS version FROM grade_publications WHERE class_offering_id = ?",
                (int(target["id"]),),
            ).fetchone()["version"])
            publications = conn.execute(
                f"SELECT id, class_offering_id, version FROM grade_publications "
                f"WHERE class_offering_id IN ({src_placeholders}) ORDER BY class_offering_id, version, id",
                tuple(source_ids),
            ).fetchall()
            version_map = []
            for publication in publications:
                next_version += 1
                conn.execute(
                    "UPDATE grade_publications SET class_offering_id = ?, version = ? WHERE id = ?",
                    (int(target["id"]), next_version, int(publication["id"])),
                )
                version_map.append({"publication_id": int(publication["id"]),
                                    "source_offering_id": int(publication["class_offering_id"]),
                                    "source_version": int(publication["version"]), "version": next_version})
            if publications:
                summary["grade_publications.repointed"] = len(publications)
                summary["grade_publications.version_map"] = version_map
            continue
        if rule.strategy in (STRATEGY_REBUILD_EXPRESSION, STRATEGY_REBUILD_RANK):
            # Derived rankings and expression projections use the post-merge roster.
            cursor = conn.execute(f"DELETE FROM {table} WHERE {column} IN (?,{src_placeholders})",
                                  (int(target["id"]), *source_ids))
            if cursor.rowcount:
                summary[f"{table}.invalidated"] = int(cursor.rowcount)
            continue
        if rule.strategy == STRATEGY_KEEP_TARGET:
            cursor = conn.execute(
                f"DELETE FROM {table} WHERE {column} IN ({src_placeholders})",
                tuple(source_ids),
            )
            if cursor.rowcount:
                summary[f"{table}.dropped_keep_target"] = int(cursor.rowcount)
            continue
        if rule.strategy == STRATEGY_ASSIGNMENT_COEXIST:
            moved = 0
            for source in sources:
                suffix = f"（原{source['class_name']}）"
                cursor = conn.execute(
                    f"UPDATE {table} SET {column} = ?, title = title || ? WHERE {column} = ?",
                    (int(target["id"]), suffix, int(source["id"])),
                )
                moved += int(cursor.rowcount or 0)
            if moved:
                summary[f"{table}.repointed_with_suffix"] = moved
            continue
        dropped = 0
        moved = 0
        for source_id in source_ids:
            if rule.strategy == STRATEGY_DEDUP_SKIP and rule.conflict_key:
                if table == "course_material_assignments":
                    _merge_duplicate_material_publications(conn, source_id, int(target["id"]))
                join_clause = " AND ".join(
                    f"a.{col} = b.{col}" for col in rule.conflict_key
                )
                if get_configured_db_engine() == "postgres":
                    delete_sql = (
                        f"DELETE FROM {table} a USING {table} b "
                        f"WHERE {join_clause} AND a.{column} = ? AND b.{column} = ?"
                    )
                else:
                    key_cols = ", ".join(rule.conflict_key)
                    delete_sql = (
                        f"DELETE FROM {table} WHERE {column} = ? AND ({key_cols}) IN "
                        f"(SELECT {key_cols} FROM {table} b WHERE b.{column} = ?)"
                    )
                cursor = conn.execute(delete_sql, (source_id, int(target["id"])))
                dropped += int(cursor.rowcount or 0)
            cursor = conn.execute(
                f"UPDATE {table} SET {column} = ? WHERE {column} = ?",
                (int(target["id"]), source_id),
            )
            moved += int(cursor.rowcount or 0)
        if dropped:
            summary[f"{table}.dedup_dropped"] = dropped
        if moved:
            summary[f"{table}.repointed"] = moved

    # 4. 课次结构与 links 收尾
    cursor = conn.execute(
        f"DELETE FROM class_offering_sessions WHERE class_offering_id IN ({src_placeholders})",
        tuple(source_ids),
    )
    summary["class_offering_sessions.dropped_after_remap"] = int(cursor.rowcount or 0)

    merged_class_ids: list[int] = list(offering_class_ids(conn, int(target["id"])))
    source_class_names: dict[int, str] = {}
    for source in sources:
        for class_id in offering_class_ids(conn, int(source["id"])):
            if class_id not in merged_class_ids:
                merged_class_ids.append(class_id)
                source_class_names[class_id] = str(source["class_name"] or "")
    conn.execute(
        f"DELETE FROM class_offering_class_links WHERE offering_id IN ({src_placeholders})",
        tuple(source_ids),
    )
    conn.execute(
        f"DELETE FROM class_offerings WHERE id IN ({src_placeholders}) AND teacher_id = ?",
        (*source_ids, int(teacher_id)),
    )
    link_result = replace_offering_class_links(
        conn,
        offering_id=int(target["id"]),
        teacher_id=int(teacher_id),
        class_ids=merged_class_ids,
        primary_class_id=int(target["class_id"]),
        source="merge",
        academic_class_names=source_class_names,
    )

    duration_ms = int((time.monotonic() - started) * 1000)
    execute_insert_returning_id(
        conn,
        """
        INSERT INTO offering_merge_logs (
            merge_token, teacher_id, target_offering_id, source_offering_ids_json,
            summary_json, archive_id, duration_ms
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            merge_token,
            int(teacher_id),
            int(target["id"]),
            json.dumps(source_ids),
            json.dumps(summary, ensure_ascii=False),
            int(archive_id),
            duration_ms,
        ),
    )

    return {
        "status": "success",
        "merge_token": merge_token,
        "archive_id": int(archive_id),
        "target_offering_id": int(target["id"]),
        "source_offering_ids": source_ids,
        "combined_class_names": link_result.get("combined_class_names"),
        "summary": summary,
        "duration_ms": duration_ms,
        "message": (
            f"已将 {len(source_ids)} 个课堂并入「{target['course_name']} / "
            f"{link_result.get('combined_class_names') or target['class_name']}」；"
            f"数据快照 #{archive_id} 已留存。"
        ),
    }
