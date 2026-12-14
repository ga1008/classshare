import sqlite3
import sys
from contextlib import closing

from .. import config
from .connection import get_db_connection
from .postgres_indexes import ensure_postgres_performance_indexes
from .postgres_schema import (
    ensure_postgres_runtime_columns,
    ensure_postgres_runtime_constraints,
    ensure_postgres_runtime_tables,
    validate_postgres_schema,
)
from .schema_agent_ext import ensure_agent_task_extension_schema
from .schema_ai_jobs import ensure_ai_job_schema
from .schema_academic_schedule_predictions import ensure_academic_schedule_prediction_schema
from .schema_academic_teacher_timetables import ensure_academic_teacher_timetable_schema
from .schema_grade_publications import ensure_grade_publication_schema
from .schema_attendance_reports import ensure_attendance_report_schema
from .schema_login_attendance import ensure_login_attendance_schema
from .schema_smart_classroom_write import ensure_smart_classroom_write_schema
from .schema_smart_classroom_sessions import ensure_smart_classroom_sessions_schema
from .schema_smart_classroom_auto_sync import ensure_smart_classroom_auto_sync_schema
from ..services.approval_workflow_schema import ensure_approval_workflow_schema
from .schema_feedback_conversations import ensure_feedback_conversation_schema
from .schema_ai_workspace import ensure_ai_workspace_schema
from .schema_interaction_expression import ensure_interaction_expression_schema
from .schema_ai_search import ensure_ai_search_schema
from .schema_behavior_inbox import ensure_behavior_inbox_schema
from .schema_behavior_collection_health import ensure_behavior_collection_health_schema
from .schema_retake import ensure_retake_schema
from .schema_assignments import ensure_assignment_schema
from .schema_classroom_activity import ensure_classroom_activity_schema
from .schema_cultivation_progress import ensure_cultivation_progress_schema
from .schema_foundation import ensure_foundation_schema
from .schema_learning_blog import ensure_learning_blog_signature_schema
from .schema_signature_workflow import ensure_signature_workflow_schema
from .schema_lesson_plans import ensure_lesson_plan_schema
from .schema_assessment_plans import ensure_assessment_plan_schema
from .schema_teacher_evaluations import ensure_teacher_evaluation_schema
from .schema_session_knowledge_trees import ensure_session_knowledge_tree_schema
from .schema_prompt_pool import ensure_prompt_pool_schema
from .schema_user_ui_preferences import ensure_user_ui_preferences_schema
from .schema_materials_integrations import ensure_materials_integrations_schema
from .schema_teacher_identity import ensure_teacher_identity_schema
from .schema_git_learning_bindings import ensure_git_learning_bindings_schema
from .schema_academic_final_materials import ensure_academic_final_material_schema
from .schema_academic_evaluations import ensure_academic_evaluation_schema
from .schema_offering_class_links import ensure_offering_class_links_schema
from .schema_offering_merge import ensure_offering_merge_schema
from .schema_polls import ensure_poll_schema
from .schema_classecho import ensure_classecho_schema
from .schema_software_tools import ensure_software_tools_schema
from .schema_wanderers import ensure_wanderer_schema
from .schema_wanderer_world import ensure_wanderer_world_schema
from .schema_wanderer_runtime import ensure_wanderer_runtime_schema
from .schema_wanderer_reflection import ensure_wanderer_reflection_schema
from .schema_wanderer_delivery import ensure_wanderer_delivery_schema
from .schema_wanderer_social import ensure_wanderer_social_schema, migrate_relationship_affinities
from .schema_social import ensure_social_schema
from .schema_blog_closed_loop import backfill_blog_closed_loop_data, ensure_blog_closed_loop_schema
from .schema_material_whiteboards import ensure_material_whiteboard_schema
from .schema_course_doc_packs import ensure_course_doc_pack_schema
from .schema_lessondoc_editor import ensure_lessondoc_editor_schema, mark_schema_ready_after_commit
from .schema_resume import ensure_resume_schema
from .schema_career_path import ensure_career_path_schema
from .schema_scheduler import ensure_scheduler_schema
from .schema_gongwen import ensure_gongwen_schema
from .schema_study_group_scheme import ensure_study_group_scheme_schema
from .schema_project_topic_packages import ensure_project_topic_packages_schema
from .schema_project_topic_dispatch import ensure_project_topic_dispatch_schema
from .seeds import init_default_exam_paper
from .startup_lock import postgres_schema_startup_guard


def _ensure_blog_closed_loop(*, label: str) -> None:
    """Ensure the blog closed-loop tables and backfill derived columns.

    Isolated connection and transaction: a failure is logged and retried on
    the next startup, never blocking the application from booting.
    """
    from datetime import datetime

    try:
        blog_conn = get_db_connection()
        try:
            ensure_blog_closed_loop_schema(blog_conn)
            report = backfill_blog_closed_loop_data(blog_conn, apply=True, now=datetime.now().isoformat())
            blog_conn.commit()
        except Exception:
            blog_conn.rollback()
            raise
        finally:
            blog_conn.close()
        changed = {key: value for key, value in report.items() if value}
        print(f"[DB] {label} blog closed-loop schema ensured; backfill {changed or 'up to date'}")
    except Exception as exc:
        print(f"[DB] {label} blog closed-loop step skipped: {exc}")


def init_database():
    """One owner across all PostgreSQL startup phases, with the original public API."""
    with postgres_schema_startup_guard():
        return _init_database_unlocked()


def _init_database_unlocked():
    """
    Initialize the LanShare database schema without changing the public startup entrypoint.
    """
    if getattr(config, "DB_ENGINE", "sqlite") == "postgres":
        print("[DB] Verifying PostgreSQL schema...")
        conn = get_db_connection()
        try:
            ensure_cultivation_progress_schema(conn, engine="postgres")
            runtime_table_report = ensure_postgres_runtime_tables(conn)
            ensure_behavior_inbox_schema(conn, engine="postgres")
            ensure_behavior_collection_health_schema(conn, engine="postgres")
            ensure_retake_schema(conn, engine="postgres", force=True)
            from ..services.cultivation_display_service import ensure_cultivation_display_schema
            ensure_cultivation_display_schema(conn)
            ensure_academic_schedule_prediction_schema(conn, engine="postgres")
            ensure_academic_teacher_timetable_schema(conn, engine="postgres")
            ensure_grade_publication_schema(conn, engine="postgres")
            ensure_attendance_report_schema(conn, engine="postgres")
            ensure_approval_workflow_schema(conn, engine="postgres", force=True)
            ensure_login_attendance_schema(conn, engine="postgres")
            ensure_smart_classroom_write_schema(conn, engine="postgres")
            ensure_smart_classroom_sessions_schema(conn, engine="postgres")
            ensure_smart_classroom_auto_sync_schema(conn, engine="postgres")
            ensure_feedback_conversation_schema(conn, engine="postgres")
            ensure_ai_workspace_schema(conn, engine="postgres")
            ensure_ai_search_schema(conn, engine="postgres")
            runtime_column_report = ensure_postgres_runtime_columns(conn)
            runtime_constraint_report = ensure_postgres_runtime_constraints(conn)
            ensure_teacher_identity_schema(conn, engine="postgres")
            ensure_signature_workflow_schema(conn)
            ensure_user_ui_preferences_schema(conn)
            ensure_git_learning_bindings_schema(conn)
            if "publication_mode" in runtime_column_report["added_columns"].get("course_material_assignments", ()):
                from ..services.material_publication_service import mark_legacy_binding_publications

                mark_legacy_binding_publications(conn)
            conn.commit()
            report = validate_postgres_schema(conn)
            report["runtime_tables"] = runtime_table_report
            report["runtime_columns"] = runtime_column_report
            report["runtime_constraints"] = runtime_constraint_report
            report["schema_writes_executed"] = bool(
                runtime_table_report["schema_writes_executed"]
                or runtime_column_report["schema_writes_executed"]
                or runtime_constraint_report["schema_writes_executed"]
            )
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        # Blog closed-loop tables + idempotent backfill of the new blog columns
        # (added above by ensure_postgres_runtime_columns). Must precede the
        # index harvest below, which also ports these tables' indexes.
        _ensure_blog_closed_loop(label="PostgreSQL")
        # Port the SQLite performance indexes onto PostgreSQL. This is isolated
        # in its own connection/transaction and tolerant of individual failures
        # so a missing column or lock never blocks startup.
        try:
            index_conn = get_db_connection()
            try:
                index_report = ensure_postgres_performance_indexes(index_conn)
                index_conn.commit()
            finally:
                index_conn.close()
            report["performance_indexes"] = index_report
            print(
                "[DB] PostgreSQL performance indexes: "
                f"{index_report.get('created', 0)} created, "
                f"{index_report.get('failed', 0)} skipped of {index_report.get('total', 0)}"
            )
        except Exception as exc:
            print(f"[DB] PostgreSQL performance index step skipped: {exc}")
        # The unified scheduler tables are managed at runtime (engine-aware,
        # idempotent). Isolated in their own connection and tolerant of the rare
        # concurrent CREATE race between worker containers — the loser simply
        # finds the tables already present, and the scheduler service also
        # ensures the schema lazily on first use.
        try:
            scheduler_conn = get_db_connection()
            try:
                ensure_scheduler_schema(scheduler_conn)
                scheduler_conn.commit()
            finally:
                scheduler_conn.close()
            print("[DB] PostgreSQL scheduler tables ensured")
        except Exception as exc:
            print(f"[DB] PostgreSQL scheduler schema step skipped: {exc}")
        # The 公文 integration tables follow the same runtime-managed pattern.
        try:
            gongwen_conn = get_db_connection()
            try:
                ensure_gongwen_schema(gongwen_conn)
                gongwen_conn.commit()
            finally:
                gongwen_conn.close()
            print("[DB] PostgreSQL gongwen tables ensured")
        except Exception as exc:
            print(f"[DB] PostgreSQL gongwen schema step skipped: {exc}")
        # The random study-group scheme tables/columns follow the same
        # runtime-managed, engine-aware pattern.
        try:
            scheme_conn = get_db_connection()
            try:
                ensure_study_group_scheme_schema(scheme_conn, at_startup=True)
                scheme_conn.commit()
            finally:
                scheme_conn.close()
            print("[DB] PostgreSQL study-group scheme tables ensured")
        except Exception as exc:
            print(f"[DB] PostgreSQL study-group scheme schema step skipped: {exc}")
        with closing(get_db_connection()) as topic_conn:
            ensure_project_topic_packages_schema(topic_conn)
            ensure_project_topic_dispatch_schema(topic_conn)
            ensure_classecho_schema(topic_conn)
            ensure_software_tools_schema(topic_conn)
            topic_conn.commit()
        # The poll / vote tables follow the same runtime-managed, engine-aware
        # pattern (shared cross-class vote data lives here).
        try:
            poll_conn = get_db_connection()
            try:
                ensure_poll_schema(poll_conn)
                poll_conn.commit()
            finally:
                poll_conn.close()
            print("[DB] PostgreSQL poll tables ensured")
        except Exception as exc:
            print(f"[DB] PostgreSQL poll schema step skipped: {exc}")
        # The 散修 (AI free-agent) tables follow the same runtime-managed,
        # engine-aware pattern (docs/wanderer-ai-free-agents-2026-10-25.md §3).
        try:
            wanderer_conn = get_db_connection()
            try:
                ensure_wanderer_schema(wanderer_conn, allow_schema_changes=True)
                ensure_wanderer_world_schema(wanderer_conn, allow_schema_changes=True)
                ensure_wanderer_runtime_schema(wanderer_conn, allow_schema_changes=True)
                ensure_wanderer_reflection_schema(wanderer_conn, allow_schema_changes=True)
                ensure_wanderer_delivery_schema(wanderer_conn, allow_schema_changes=True)
                ensure_wanderer_social_schema(wanderer_conn, allow_schema_changes=True)
                migrate_relationship_affinities(wanderer_conn)
                from ..services.wanderer_resource_service import migrate_capacity
                migrate_capacity(wanderer_conn)
                wanderer_conn.commit()
            finally:
                wanderer_conn.close()
            print("[DB] PostgreSQL wanderer tables ensured")
        except Exception as exc:
            raise RuntimeError('PostgreSQL wanderer runtime migration failed; no partially migrated autonomous accounts may start') from exc
        # 好友/群组/统一在线 tables follow the same runtime-managed, engine-aware
        # pattern (docs/social-friends-groups-2026-10-27.md §1).
        try:
            social_conn = get_db_connection()
            try:
                ensure_social_schema(social_conn)
                from ..services.wanderer_resource_service import migrate_social_capacity
                migrate_social_capacity(social_conn)
                social_conn.commit()
            finally:
                social_conn.close()
            print("[DB] PostgreSQL social tables ensured")
        except Exception as exc:
            print(f"[DB] PostgreSQL social schema step skipped: {exc}")
        # Per-student late-submission windows are read on every student
        # assignment page and submit; create them at startup, committed, so a
        # read-only request never owns (and rolls back) the lazy DDL.
        try:
            from ..services.assignment_student_window_service import ensure_student_window_schema

            window_conn = get_db_connection()
            try:
                ensure_student_window_schema(window_conn)
                window_conn.commit()
            finally:
                window_conn.close()
            print("[DB] PostgreSQL student window tables ensured")
        except Exception as exc:
            print(f"[DB] PostgreSQL student window schema step skipped: {exc}")
        # Material whiteboards (材料白板) follow the same runtime-managed,
        # engine-aware pattern.
        try:
            whiteboard_conn = get_db_connection()
            try:
                ensure_material_whiteboard_schema(whiteboard_conn)
                whiteboard_conn.commit()
            finally:
                whiteboard_conn.close()
            print("[DB] PostgreSQL material whiteboard table ensured")
        except Exception as exc:
            print(f"[DB] PostgreSQL material whiteboard schema step skipped: {exc}")
        # The LessonDoc course doc pack tables (课程学习文档包) follow the
        # same runtime-managed, engine-aware pattern.
        try:
            doc_pack_conn = get_db_connection()
            try:
                ensure_course_doc_pack_schema(doc_pack_conn)
                ensure_lessondoc_editor_schema(doc_pack_conn)
                doc_pack_conn.commit()
                mark_schema_ready_after_commit()
            finally:
                doc_pack_conn.close()
            print("[DB] PostgreSQL course doc pack tables ensured")
        except Exception as exc:
            print(f"[DB] PostgreSQL course doc pack schema step skipped: {exc}")
        # The offering↔class link table (合班课堂) follows the same
        # runtime-managed, engine-aware pattern; ensure also backfills a
        # primary link per existing offering (idempotent).
        try:
            offering_link_conn = get_db_connection()
            try:
                ensure_offering_class_links_schema(offering_link_conn)
                offering_link_conn.commit()
            finally:
                offering_link_conn.close()
            print("[DB] PostgreSQL offering class-link table ensured")
        except Exception as exc:
            print(f"[DB] PostgreSQL offering class-link schema step skipped: {exc}")
        try:
            offering_merge_conn = get_db_connection()
            try:
                ensure_offering_merge_schema(offering_merge_conn)
                offering_merge_conn.commit()
            finally:
                offering_merge_conn.close()
            print("[DB] PostgreSQL offering merge tables ensured")
        except Exception as exc:
            print(f"[DB] PostgreSQL offering merge schema step skipped: {exc}")
        # Agent task extension columns follow the same runtime-managed pattern.
        try:
            agent_ext_conn = get_db_connection()
            try:
                ensure_agent_task_extension_schema(agent_ext_conn)
                from .schema_agent_authority import ensure_agent_authority_schema
                from .schema_agent_model import ensure_agent_model_schema
                from .schema_agent_request_budget import ensure_agent_request_budget_schema
                from .schema_agent_interactions import ensure_agent_interactions_schema
                from .schema_agent_children import ensure_agent_children_schema
                from .schema_agent_platform_requests import ensure_agent_platform_requests_schema

                ensure_agent_authority_schema(agent_ext_conn)
                ensure_agent_model_schema(agent_ext_conn)
                ensure_agent_request_budget_schema(agent_ext_conn)
                ensure_agent_interactions_schema(agent_ext_conn)
                ensure_agent_children_schema(agent_ext_conn)
                ensure_agent_platform_requests_schema(agent_ext_conn)
                from .schema_account_control import ensure_account_control_schema
                ensure_account_control_schema(agent_ext_conn)
                agent_ext_conn.commit()
            finally:
                agent_ext_conn.close()
            print("[DB] PostgreSQL agent task extension columns ensured")
        except Exception as exc:
            raise RuntimeError("PostgreSQL Agent identity schema migration failed") from exc
        # The lesson-plan (教案) table follows the same runtime-managed,
        # engine-aware pattern (isolated connection so the validate path above
        # stays DDL-free) — owned content asset with org-scoped sharing.
        try:
            lesson_plan_conn = get_db_connection()
            try:
                ensure_lesson_plan_schema(lesson_plan_conn)
                lesson_plan_conn.commit()
            finally:
                lesson_plan_conn.close()
            print("[DB] PostgreSQL lesson-plan table ensured")
        except Exception as exc:
            print(f"[DB] PostgreSQL lesson-plan schema step skipped: {exc}")
        # The assessment-plan (考核计划表 / 过程材料) table uses the same
        # runtime-managed, engine-aware pattern (isolated connection so the
        # validate path above stays DDL-free).
        try:
            assessment_plan_conn = get_db_connection()
            try:
                ensure_assessment_plan_schema(assessment_plan_conn)
                assessment_plan_conn.commit()
            finally:
                assessment_plan_conn.close()
            print("[DB] PostgreSQL assessment-plan table ensured")
        except Exception as exc:
            print(f"[DB] PostgreSQL assessment-plan schema step skipped: {exc}")
        # The teacher-evaluation (教师评学表 / 过程材料) table uses the same
        # runtime-managed, engine-aware pattern (isolated connection so the
        # validate path above stays DDL-free).
        try:
            teacher_evaluation_conn = get_db_connection()
            try:
                ensure_teacher_evaluation_schema(teacher_evaluation_conn)
                teacher_evaluation_conn.commit()
            finally:
                teacher_evaluation_conn.close()
            print("[DB] PostgreSQL teacher-evaluation table ensured")
        except Exception as exc:
            print(f"[DB] PostgreSQL teacher-evaluation schema step skipped: {exc}")
        # Per-session knowledge trees (课次知识树) follow the same isolated,
        # engine-aware runtime pattern.
        try:
            knowledge_tree_conn = get_db_connection()
            try:
                ensure_session_knowledge_tree_schema(knowledge_tree_conn)
                knowledge_tree_conn.commit()
            finally:
                knowledge_tree_conn.close()
            print("[DB] PostgreSQL session-knowledge-tree table ensured")
        except Exception as exc:
            print(f"[DB] PostgreSQL session-knowledge-tree schema step skipped: {exc}")
        # The resume console (简历管理与优化) tables follow the same
        # runtime-managed, engine-aware pattern (isolated connection so the
        # validate path above stays DDL-free) — student-owned résumé workbench.
        try:
            resume_conn = get_db_connection()
            try:
                # Shared application containers can start concurrently. Keep
                # career/resume migration out of GET paths and serialize DDL.
                # Fail the new startup rather than indefinitely block existing
                # teaching writers behind an additive migration.
                resume_conn.execute("SET LOCAL lock_timeout = '5s'")
                resume_conn.execute("SET LOCAL statement_timeout = '60s'")
                resume_conn.execute("SELECT pg_advisory_xact_lock(?)", (742819036118,))
                ensure_ai_job_schema(resume_conn, engine="postgres")
                ensure_career_path_schema(resume_conn)
                ensure_resume_schema(resume_conn)
                resume_conn.commit()
            finally:
                resume_conn.close()
            print("[DB] PostgreSQL resume console tables ensured")
        except Exception as exc:
            print(f"[DB] PostgreSQL career/resume schema failed: {exc}")
            raise
        try:
            prompt_pool_conn = get_db_connection()
            try:
                ensure_prompt_pool_schema(prompt_pool_conn)
                prompt_pool_conn.commit()
            finally:
                prompt_pool_conn.close()
            print("[DB] PostgreSQL prompt-pool table ensured")
        except Exception as exc:
            print(f"[DB] PostgreSQL prompt-pool schema step skipped: {exc}")
        try:
            final_material_conn = get_db_connection()
            try:
                ensure_academic_final_material_schema(final_material_conn)
                final_material_conn.commit()
            finally:
                final_material_conn.close()
            print("[DB] PostgreSQL academic final-material table ensured")
        except Exception as exc:
            print(f"[DB] PostgreSQL academic final-material schema step skipped: {exc}")
        try:
            academic_evaluation_conn = get_db_connection()
            try:
                ensure_academic_evaluation_schema(academic_evaluation_conn)
                academic_evaluation_conn.commit()
            finally:
                academic_evaluation_conn.close()
            print("[DB] PostgreSQL academic evaluation tables ensured")
        except Exception as exc:
            print(f"[DB] PostgreSQL academic evaluation schema step skipped: {exc}")
        print(
            "[DB] PostgreSQL schema verified: "
            f"{report['present_required_table_count']}/{report['required_table_count']} required tables"
        )
        return report

    print("[DB] Initializing V4.0 database schema...")
    try:
        conn = get_db_connection()
        try:
            from .schema_agent_ext import prepare_sqlite_agent_actor_schema

            prepare_sqlite_agent_actor_schema(conn)
            ensure_foundation_schema(conn)
            ensure_academic_schedule_prediction_schema(conn, engine="sqlite")
            ensure_academic_teacher_timetable_schema(conn, engine="sqlite")
            ensure_assignment_schema(conn)
            ensure_ai_job_schema(conn, engine="sqlite")
            ensure_grade_publication_schema(conn, engine="sqlite")
            ensure_classroom_activity_schema(conn)
            ensure_study_group_scheme_schema(conn, at_startup=True)
            ensure_project_topic_packages_schema(conn)
            ensure_project_topic_dispatch_schema(conn)
            ensure_poll_schema(conn)
            ensure_classecho_schema(conn)
            ensure_software_tools_schema(conn)
            ensure_wanderer_schema(conn, allow_schema_changes=True)
            ensure_wanderer_world_schema(conn, allow_schema_changes=True)
            ensure_wanderer_runtime_schema(conn, allow_schema_changes=True)
            ensure_wanderer_reflection_schema(conn, allow_schema_changes=True)
            ensure_wanderer_delivery_schema(conn, allow_schema_changes=True)
            ensure_wanderer_social_schema(conn, allow_schema_changes=True)
            migrate_relationship_affinities(conn)
            from ..services.wanderer_resource_service import migrate_capacity
            migrate_capacity(conn)
            ensure_social_schema(conn)
            from ..services.wanderer_resource_service import migrate_social_capacity
            migrate_social_capacity(conn)
            from ..services.assignment_student_window_service import ensure_student_window_schema

            ensure_student_window_schema(conn)
            ensure_material_whiteboard_schema(conn)
            ensure_course_doc_pack_schema(conn)
            ensure_lessondoc_editor_schema(conn)
            ensure_offering_class_links_schema(conn)
            ensure_offering_merge_schema(conn)
            ensure_materials_integrations_schema(conn)
            ensure_teacher_identity_schema(conn, engine="sqlite")
            ensure_git_learning_bindings_schema(conn)
            ensure_attendance_report_schema(conn, engine="sqlite")
            ensure_approval_workflow_schema(conn, engine="sqlite", force=True)
            ensure_login_attendance_schema(conn, engine="sqlite")
            ensure_smart_classroom_write_schema(conn, engine="sqlite")
            ensure_smart_classroom_sessions_schema(conn, engine="sqlite")
            ensure_smart_classroom_auto_sync_schema(conn, engine="sqlite")
            ensure_learning_blog_signature_schema(conn)
            ensure_behavior_inbox_schema(conn, engine="sqlite")
            ensure_behavior_collection_health_schema(conn, engine="sqlite")
            ensure_retake_schema(conn, engine="sqlite", force=True)
            from ..services.cultivation_display_service import ensure_cultivation_display_schema
            ensure_cultivation_display_schema(conn)
            ensure_feedback_conversation_schema(conn, engine="sqlite")
            ensure_ai_workspace_schema(conn, engine="sqlite")
            ensure_interaction_expression_schema(conn)
            ensure_ai_search_schema(conn, engine="sqlite")
            ensure_signature_workflow_schema(conn)
            ensure_scheduler_schema(conn)
            ensure_gongwen_schema(conn)
            ensure_agent_task_extension_schema(conn)
            from .schema_agent_authority import ensure_agent_authority_schema
            from .schema_agent_model import ensure_agent_model_schema
            from .schema_agent_request_budget import ensure_agent_request_budget_schema
            from .schema_agent_interactions import ensure_agent_interactions_schema
            from .schema_agent_children import ensure_agent_children_schema
            from .schema_agent_platform_requests import ensure_agent_platform_requests_schema

            ensure_agent_authority_schema(conn)
            ensure_agent_model_schema(conn)
            ensure_agent_request_budget_schema(conn)
            ensure_agent_interactions_schema(conn)
            ensure_agent_children_schema(conn)
            ensure_agent_platform_requests_schema(conn)
            from .schema_account_control import ensure_account_control_schema
            ensure_account_control_schema(conn)
            ensure_lesson_plan_schema(conn)
            ensure_assessment_plan_schema(conn)
            ensure_teacher_evaluation_schema(conn)
            ensure_session_knowledge_tree_schema(conn)
            ensure_resume_schema(conn)
            ensure_career_path_schema(conn)
            ensure_prompt_pool_schema(conn)
            ensure_user_ui_preferences_schema(conn)
            ensure_academic_final_material_schema(conn)
            ensure_academic_evaluation_schema(conn)
            ensure_blog_closed_loop_schema(conn)
            from ..services.minigame_platform import ensure_all_schema
            ensure_all_schema(conn)
            conn.commit()
            mark_schema_ready_after_commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        print("[DB] V4.0 数据库架构初始化/验证完成。")
        _ensure_blog_closed_loop(label="SQLite")

        # 初始化默认试卷（MID.html 期中测试）
        init_default_exam_paper()
    except sqlite3.Error as e:
        print(f"[DB ERROR] 初始化 V4.0 数据库失败: {e}")
        sys.exit(1)
