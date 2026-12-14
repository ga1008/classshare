import re
import unittest
from pathlib import Path
from unittest.mock import patch

from classroom_app import config, database
from classroom_app.db.errors import DatabaseProgrammingError
from classroom_app.db.postgres_schema import (
    POSTGRES_RUNTIME_COLUMN_DEFINITIONS,
    POSTGRES_RUNTIME_TABLE_DEFINITIONS,
    POSTGRES_RUNTIME_UNIQUE_INDEXES,
    REQUIRED_POSTGRES_COLUMNS,
    REQUIRED_POSTGRES_TABLES,
    build_postgres_schema_report,
    ensure_postgres_runtime_constraints,
    ensure_postgres_runtime_columns,
    ensure_postgres_runtime_tables,
    validate_postgres_schema,
)


class FakeCursor:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return list(self._rows)

    def __iter__(self):
        return iter(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None


class FakePostgresConnection:
    def __init__(self, *, missing_tables=(), missing_columns=None):
        self.missing_tables = set(missing_tables)
        self.missing_columns = missing_columns or {}
        self.executed_sql = []
        self.closed = False
        self.committed = False
        self.rolled_back = False

    def execute(self, sql, params=()):
        self.executed_sql.append((sql, params))
        normalized = " ".join(str(sql).split())
        if normalized == "SELECT to_regclass('classroom_behavior_events') AS relation":
            return FakeCursor([{"relation": None if "classroom_behavior_events" in self.missing_tables else "classroom_behavior_events"}])
        if "pg_get_constraintdef" in normalized and "behavior_write_inbox_state_check" in normalized:
            return FakeCursor([{"definition": "CHECK(state IN ('pending','applied','quarantined','discarded'))"}])
        if "FROM pg_constraint" in normalized and "agent_platform_request_authority_source" in normalized:
            return FakeCursor([{'present':1}])
        if normalized.startswith("SELECT id,control_mode,hashed_password FROM students WHERE"):
            return FakeCursor([])
        if normalized in ("SET LOCAL lock_timeout = '5s'", "SET LOCAL statement_timeout = '60s'"):
            return FakeCursor([])
        if "pg_advisory_xact_lock" in normalized:
            return FakeCursor([])
        if normalized in {
            "SELECT set_config('lock_timeout', ?, false), set_config('statement_timeout', ?, false)",
            "SELECT pg_advisory_lock(?, ?)", "SELECT pg_advisory_unlock(?, ?)",
        }:
            return FakeCursor([])
        if "SELECT is_nullable FROM information_schema.columns" in normalized:
            return FakeCursor([{"is_nullable": "YES"}])
        if "information_schema.referential_constraints" in normalized:
            return FakeCursor([
                {
                    "constraint_name": "fk_classroom_todos_optional_offering",
                    "delete_rule": "SET NULL",
                }
            ])
        if "information_schema.tables" in normalized:
            rows = [
                {"table_name": table}
                for table in REQUIRED_POSTGRES_TABLES
                if table not in self.missing_tables
            ]
            return FakeCursor(rows)
        if "information_schema.columns" in normalized:
            rows = []
            for table, columns in REQUIRED_POSTGRES_COLUMNS.items():
                # Runtime Agent key migration asks for one table's columns.
                if "table_name = 'agent_runtime_api_keys'" in normalized and table != "agent_runtime_api_keys":
                    continue
                if table in self.missing_tables:
                    continue
                missing = set(self.missing_columns.get(table, ()))
                rows.extend(
                    {"table_name": table, "column_name": column}
                    for column in columns
                    if column not in missing
                )
            return FakeCursor(rows)
        if normalized.startswith("SELECT COUNT(*) AS row_count FROM"):
            return FakeCursor([{"row_count": 1}])
        if "pg_indexes" in normalized:
            return FakeCursor([])
        if "HAVING COUNT(*) > 1" in normalized:
            return FakeCursor([])
        if normalized.startswith("CREATE TABLE IF NOT EXISTS"):
            match = re.search(r"CREATE TABLE IF NOT EXISTS ([A-Za-z_][A-Za-z0-9_]*)", normalized)
            if match:
                self.missing_tables.discard(match.group(1))
            return FakeCursor([])
        if normalized.startswith(("CREATE UNIQUE INDEX IF NOT EXISTS", "CREATE INDEX IF NOT EXISTS")):
            return FakeCursor([])
        if normalized.startswith("ALTER TABLE"):
            match = re.search(r'ALTER TABLE "([^"]+)" ADD COLUMN IF NOT EXISTS "([^"]+)"', normalized)
            if match:
                table, column = match.groups()
                missing = set(self.missing_columns.get(table, ()))
                missing.discard(column)
                self.missing_columns[table] = missing
            return FakeCursor([])
        if normalized.startswith("UPDATE learning_material_progress"):
            return FakeCursor([])
        if normalized.startswith("WITH bindings AS (") and "UPDATE course_material_assignments" in normalized:
            return FakeCursor([])
        if normalized in {
            "UPDATE agent_tasks SET actor_id=teacher_id WHERE actor_id IS NULL AND actor_role='teacher'",
            "UPDATE agent_task_composers SET actor_id=teacher_id WHERE actor_id IS NULL AND actor_role='teacher'",
            "INSERT INTO agent_model_configuration_lock (id, revision) VALUES (1, 0) ON CONFLICT (id) DO NOTHING",
            "UPDATE agent_model_configuration_lock SET revision = revision WHERE id = 1",
            "UPDATE agent_runtime_api_keys SET is_active = 0 WHERE id IN ( SELECT id FROM ( "
            "SELECT id, ROW_NUMBER() OVER ( PARTITION BY provider ORDER BY enabled DESC, updated_at DESC, id DESC "
            ") AS selected_rank FROM agent_runtime_api_keys WHERE is_active = 1 ) ranked WHERE selected_rank > 1 )",
        }:
            return FakeCursor([])
        raise AssertionError(f"unexpected sql: {sql}")

    def close(self):
        self.closed = True

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True


class FakePostgresConstraintConnection(FakePostgresConnection):
    def __init__(
        self,
        *,
        existing_indexes=(),
        duplicate_indexes=(),
        todo_scope_nullable=False,
        todo_scope_delete_rule="CASCADE",
    ):
        super().__init__()
        self.existing_indexes = set(existing_indexes)
        self.duplicate_indexes = set(duplicate_indexes)
        self.todo_scope_nullable = bool(todo_scope_nullable)
        self.todo_scope_delete_rule = str(todo_scope_delete_rule)

    def execute(self, sql, params=()):
        self.executed_sql.append((sql, params))
        normalized = " ".join(str(sql).split())
        if "information_schema.tables" in normalized:
            rows = [{"table_name": table} for table in REQUIRED_POSTGRES_TABLES]
            return FakeCursor(rows)
        if "SELECT is_nullable FROM information_schema.columns" in normalized:
            return FakeCursor([{"is_nullable": "YES" if self.todo_scope_nullable else "NO"}])
        if "information_schema.referential_constraints" in normalized:
            return FakeCursor([
                {
                    "constraint_name": "classroom_todos_class_offering_id_fkey",
                    "delete_rule": self.todo_scope_delete_rule,
                }
            ])
        if "pg_advisory_xact_lock" in normalized:
            return FakeCursor([])
        if normalized.startswith('ALTER TABLE "classroom_todos"'):
            return FakeCursor([])
        if "pg_indexes" in normalized:
            index_name = params[1]
            return FakeCursor([{"exists_flag": 1}] if index_name in self.existing_indexes else [])
        if "HAVING COUNT(*) > 1" in normalized:
            for index_name, table, _columns in POSTGRES_RUNTIME_UNIQUE_INDEXES:
                if table in normalized and index_name in self.duplicate_indexes:
                    return FakeCursor([{"row_count": 2}])
            return FakeCursor([])
        if normalized.startswith("CREATE UNIQUE INDEX IF NOT EXISTS"):
            return FakeCursor([])
        return super().execute(sql, params)


class PostgresSchemaValidationTests(unittest.TestCase):
    # These additive Agent tables are installed after the base preflight, on
    # both database startup paths. Requiring them before startup would prevent
    # an existing database from reaching its own upgrade. The startup test below
    # verifies that exempting the modules does not hide a missing ensure call.
    AGENT_RUNTIME_TABLES_BY_MODULE = {
        "schema_agent_authority.py": {
            "agent_task_attempts", "agent_persistent_authorizations",
            "agent_task_delegations", "agent_action_executions",
        },
        "schema_agent_model.py": {"agent_model_configuration_lock", "agent_model_requests"},
        "schema_agent_request_budget.py": {"agent_request_buckets", "agent_request_budget_leases"},
        "schema_agent_interactions.py": {"agent_task_questions"},
        "schema_agent_children.py": {"agent_task_children"},
        "schema_agent_platform_requests.py": {"agent_platform_requests"},
    }

    def test_build_report_passes_without_writing_schema(self):
        conn = FakePostgresConnection()

        report = build_postgres_schema_report(conn)

        self.assertEqual("ok", report["status"])
        self.assertFalse(report["schema_writes_executed"])
        self.assertEqual(len(REQUIRED_POSTGRES_TABLES), report["present_required_table_count"])
        self.assertFalse(any(sql.strip().upper().startswith(("CREATE", "ALTER", "DROP")) for sql, _ in conn.executed_sql))

    def test_ensure_runtime_constraints_creates_missing_unique_indexes(self):
        conn = FakePostgresConstraintConnection()

        report = ensure_postgres_runtime_constraints(conn)

        self.assertTrue(report["schema_writes_executed"])
        self.assertIn("idx_ai_class_configs_unique_offering", report["created_indexes"])
        self.assertIn("idx_learning_stage_status_unique_stage", report["created_indexes"])
        self.assertIn(
            "idx_course_material_assignments_unique_target",
            report["created_indexes"],
        )
        created_sql = "\n".join(str(sql) for sql, _ in conn.executed_sql)
        self.assertIn(
            'CREATE UNIQUE INDEX IF NOT EXISTS "idx_ai_class_configs_unique_offering" '
            'ON "ai_class_configs" ("class_offering_id")', created_sql,
        )
        self.assertIn('CREATE UNIQUE INDEX IF NOT EXISTS "idx_learning_stage_status_unique_stage"', created_sql)
        self.assertIn(
            'CREATE UNIQUE INDEX IF NOT EXISTS "idx_course_material_assignments_unique_target" '
            'ON "course_material_assignments" ("material_id", "class_offering_id")',
            created_sql,
        )

    def test_ensure_runtime_constraints_makes_todo_classroom_scope_optional(self):
        conn = FakePostgresConstraintConnection(
            todo_scope_nullable=False,
            todo_scope_delete_rule="CASCADE",
        )

        report = ensure_postgres_runtime_constraints(conn)

        self.assertTrue(report["classroom_todo_scope_repaired"])
        executed_sql = "\n".join(str(sql) for sql, _ in conn.executed_sql)
        self.assertIn('ALTER COLUMN "class_offering_id" DROP NOT NULL', executed_sql)
        self.assertIn('DROP CONSTRAINT IF EXISTS "classroom_todos_class_offering_id_fkey"', executed_sql)
        self.assertIn("ON DELETE SET NULL", executed_sql)

    def test_optional_todo_scope_constraint_is_idempotent(self):
        conn = FakePostgresConstraintConnection(
            existing_indexes={name for name, _table, _columns in POSTGRES_RUNTIME_UNIQUE_INDEXES},
            todo_scope_nullable=True,
            todo_scope_delete_rule="SET NULL",
        )

        report = ensure_postgres_runtime_constraints(conn)

        self.assertFalse(report["classroom_todo_scope_repaired"])
        self.assertFalse(report["schema_writes_executed"])
        executed_sql = "\n".join(str(sql) for sql, _ in conn.executed_sql)
        self.assertNotIn('ALTER TABLE "classroom_todos"', executed_sql)

    def test_ensure_runtime_constraints_refuses_duplicate_keys(self):
        conn = FakePostgresConstraintConnection(
            duplicate_indexes={"idx_learning_stage_status_unique_stage"}
        )

        with self.assertRaises(DatabaseProgrammingError):
            ensure_postgres_runtime_constraints(conn)

    def test_ensure_runtime_columns_repairs_cultivation_feature_columns(self):
        missing_columns = {
            table: tuple(definitions.keys())
            for table, definitions in POSTGRES_RUNTIME_COLUMN_DEFINITIONS.items()
        }
        conn = FakePostgresConnection(missing_columns=missing_columns)

        report = ensure_postgres_runtime_columns(conn)

        self.assertTrue(report["schema_writes_executed"])
        self.assertEqual(
            set(POSTGRES_RUNTIME_COLUMN_DEFINITIONS["class_offerings"].keys()),
            set(report["added_columns"]["class_offerings"]),
        )
        executed_sql = "\n".join(str(sql) for sql, _ in conn.executed_sql)
        self.assertIn('ALTER TABLE "class_offerings" ADD COLUMN IF NOT EXISTS "cultivation_weights_json"', executed_sql)
        self.assertIn('ALTER TABLE "learning_certificates" ADD COLUMN IF NOT EXISTS "revealed_at"', executed_sql)
        self.assertIn("UPDATE learning_material_progress", executed_sql)

    def test_ensure_runtime_tables_creates_mapping_table(self):
        conn = FakePostgresConnection(missing_tables=POSTGRES_RUNTIME_TABLE_DEFINITIONS.keys())

        report = ensure_postgres_runtime_tables(conn)

        self.assertTrue(report["schema_writes_executed"])
        self.assertIn("teacher_academic_teaching_class_mappings", report["created_tables"])
        executed_sql = "\n".join(str(sql) for sql, _ in conn.executed_sql)
        self.assertIn("CREATE TABLE IF NOT EXISTS teacher_academic_teaching_class_mappings", executed_sql)

    def test_runtime_constraints_cover_integration_upsert_targets(self):
        runtime_index_names = {index_name for index_name, _table, _columns in POSTGRES_RUNTIME_UNIQUE_INDEXES}
        expected = {
            "idx_course_material_assignments_unique_target",
            "idx_organization_schools_unique_code",
            "idx_organization_colleges_unique_name",
            "idx_organization_departments_unique_name",
            "idx_teacher_org_memberships_one_school",
            "idx_teacher_academic_system_credentials_unique_auth",
            "idx_teacher_academic_course_sync_items_unique_schedule",
            "idx_teacher_academic_course_occurrences_unique_session",
            "idx_teacher_academic_roster_items_unique_teaching_class",
            "idx_teacher_academic_roster_memberships_unique_student",
            "idx_teacher_academic_class_mappings_unique_teaching_class",
            "idx_teacher_academic_invigilation_items_unique_key",
            "idx_teacher_academic_course_exam_items_unique_key",
            "idx_teacher_academic_exam_roster_items_unique_course",
            "idx_teacher_academic_exam_roster_students_unique_student",
            "idx_teacher_academic_teaching_places_unique_place",
            "idx_teacher_smart_classroom_credentials_unique_auth",
            "idx_smart_classroom_schedule_items_unique_remote",
            "idx_smart_classroom_checkin_sessions_unique_remote",
            "idx_smart_classroom_checkin_students_unique_student",
            "idx_smart_attendance_daily_tasks_unique_task",
            "idx_smart_attendance_student_advice_unique_fingerprint",
            "idx_class_offering_sessions_unique_order",
            "idx_student_feedback_review_notes_unique_question",
            "idx_email_outbox_unique_dedupe_key",
            "idx_email_worker_heartbeats_unique_worker",
            "idx_private_message_blocks_unique_pair",
            "idx_blog_media_assets_unique_uploader_file",
            "idx_emoji_usage_stats_unique_target",
            "idx_assignment_wrong_answer_ai_cache_unique_entry",
            "idx_exam_paper_difficulty_ai_cache_unique_entry",
            "idx_assignment_wrong_summary_jobs_unique_signature",
        }

        self.assertTrue(expected.issubset(runtime_index_names))
        self.assertIn(
            (
                "course_material_assignments",
                ("material_id", "class_offering_id"),
            ),
            {
                (table, columns)
                for _index_name, table, columns in POSTGRES_RUNTIME_UNIQUE_INDEXES
            },
        )

    def test_runtime_constraints_cover_teacher_membership_upsert_targets(self):
        runtime_targets = {
            (table, columns)
            for _index_name, table, columns in POSTGRES_RUNTIME_UNIQUE_INDEXES
        }
        expected = {
            ("organization_schools", ("school_code",)),
            ("organization_colleges", ("school_code", "college_name")),
            (
                "organization_departments",
                ("school_code", "college_name", "department_name"),
            ),
            (
                "teacher_organization_memberships",
                ("teacher_id", "school_code"),
            ),
        }

        self.assertTrue(expected.issubset(runtime_targets))

    # Schema modules whose tables are created at runtime via engine-aware
    # ensure_* helpers (idempotent CREATE TABLE IF NOT EXISTS on both engines).
    # They are intentionally NOT in REQUIRED_POSTGRES_TABLES: the preflight
    # validator must not demand these tables exist before the app has booted
    # once. A new schema module must either register its tables in
    # REQUIRED_POSTGRES_TABLES or be added here explicitly.
    SOFTWARE_TABLES = {"software_tools", "software_tool_classes", "software_uploads"}
    CLASSECHO_RUNTIME_TABLES = {
        "ce_limits", "ce_challenges", "ce_devices", "ce_runs", "ce_members", "ce_participants",
        "ce_events", "ce_commands", "ce_recordings", "ce_revisions", "ce_segments", "ce_sync_receipts",
        "ce_capture_context", "ce_evidence_audit", "ce_lan_nodes", "ce_lan_jobs", "ce_lan_edges",
    }
    RUNTIME_ENSURED_SCHEMA_MODULES = frozenset(
        {
            *AGENT_RUNTIME_TABLES_BY_MODULE,
            "schema_academic_evaluations.py",
            "schema_academic_final_materials.py",
            "schema_assessment_plans.py",
            "schema_career_engagement.py",
            "schema_course_doc_packs.py",
            "schema_lessondoc_editor.py",
            "schema_career_path.py",
            "schema_lesson_plans.py",
            "schema_life_tips.py",
            # Dedicated startup migrations have native PostgreSQL coverage.
            "schema_account_control.py",
            "schema_wanderer_world.py",
            "schema_wanderer_runtime.py",
            "schema_wanderer_reflection.py",
            "schema_wanderer_delivery.py",
            "schema_wanderer_social.py",
            # Both database startup paths call ensure_signature_workflow_schema,
            # which ensures these additive batch/snapshot/export tables.
            "schema_material_signatures.py",
            "schema_material_whiteboards.py",
            # 课表编辑模式 / 可调时段 / 全国节假日：仿 polls 的运行时 engine-aware 建表。
            "schema_national_holidays.py",
            "schema_schedule_availability.py",
            "schema_schedule_editor.py",
            # 课次知识树（课次生命周期）：运行时 engine-aware 建表。
            "schema_session_knowledge_trees.py",
            "schema_offering_class_links.py",
            "schema_offering_merge.py",
            "schema_polls.py",
            # Created after preflight, in the startup guard. Verify actual startup SQL below.
            "schema_classecho.py",
            "schema_software_tools.py",
            # 散修（AI 电子学生）：仿 polls 的运行时 engine-aware 建表。
            "schema_wanderers.py",
            # 好友/群组/统一在线：仿 wanderers 的运行时 engine-aware 建表。
            "schema_social.py",
            # 博客闭环（审核回执/申诉/敏感词/评论媒体/作者日统计/通知偏好）：运行时 engine-aware 建表。
            "schema_blog_closed_loop.py",
            "schema_prompt_pool.py",
            "schema_resume.py",
            "schema_retake.py",
            "schema_session_learning_materials.py",
            "schema_smart_schedule.py",
            "schema_study_group_scheme.py",
            "schema_project_topic_packages.py",
            "schema_project_topic_dispatch.py",
            "schema_teacher_evaluations.py",
            "schema_wechat_mp.py",
        }
    )

    def test_required_schema_covers_all_static_sqlite_schema_tables(self):
        repo_root = Path(__file__).resolve().parents[1]
        db_dir = repo_root / "classroom_app" / "db"
        existing_modules = {path.name for path in db_dir.glob("schema*.py")}
        stale_exemptions = self.RUNTIME_ENSURED_SCHEMA_MODULES - existing_modules
        self.assertEqual(set(), stale_exemptions, "remove stale runtime-ensured exemptions")

        schema_tables: set[str] = set()
        for path in db_dir.glob("schema*.py"):
            text = path.read_text(encoding="utf-8")
            declared_tables = {
                match.group(1)
                for match in re.finditer(
                    r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+([A-Za-z_][A-Za-z0-9_]*)",
                    text,
                    re.IGNORECASE,
                )
            }
            if path.name in self.AGENT_RUNTIME_TABLES_BY_MODULE:
                self.assertEqual(self.AGENT_RUNTIME_TABLES_BY_MODULE[path.name], declared_tables)
            if path.name == "schema_software_tools.py":
                self.assertEqual(self.SOFTWARE_TABLES, declared_tables)
            if path.name == "schema_classecho.py":
                self.assertEqual(self.CLASSECHO_RUNTIME_TABLES, declared_tables)
            if path.name in self.RUNTIME_ENSURED_SCHEMA_MODULES:
                continue
            schema_tables.update(declared_tables)

        self.assertTrue(schema_tables)
        self.assertEqual(set(), schema_tables - set(REQUIRED_POSTGRES_TABLES))

    def test_required_schema_covers_runtime_chat_tables(self):
        for table_name in ("chat_logs", "chat_log_migrations", "discussion_attachments"):
            self.assertIn(table_name, REQUIRED_POSTGRES_TABLES)
            self.assertIn(table_name, REQUIRED_POSTGRES_COLUMNS)
        self.assertIn("logged_at", REQUIRED_POSTGRES_COLUMNS["chat_logs"])
        self.assertIn("migrated_at", REQUIRED_POSTGRES_COLUMNS["chat_log_migrations"])
        self.assertIn("preview_file_hash", REQUIRED_POSTGRES_COLUMNS["discussion_attachments"])

    def test_required_schema_covers_email_worker_runtime_tables(self):
        for table_name in ("teacher_email_configs", "email_outbox", "email_worker_heartbeats"):
            self.assertIn(table_name, REQUIRED_POSTGRES_TABLES)
            self.assertIn(table_name, REQUIRED_POSTGRES_COLUMNS)
        for column in ("attempt_count", "sent_at", "last_error"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["email_outbox"])
        self.assertIn("smtp_password_encrypted", REQUIRED_POSTGRES_COLUMNS["teacher_email_configs"])
        self.assertIn("queue_depth", REQUIRED_POSTGRES_COLUMNS["email_worker_heartbeats"])

    def test_assignment_schema_covers_ordinary_grade_kind_override_audit(self):
        expected = {
            "ordinary_grade_kind_override",
            "ordinary_grade_kind_updated_at",
            "ordinary_grade_kind_updated_by_teacher_id",
        }
        self.assertTrue(expected.issubset(POSTGRES_RUNTIME_COLUMN_DEFINITIONS["assignments"]))
        self.assertTrue(expected.issubset(REQUIRED_POSTGRES_COLUMNS["assignments"]))

    def test_required_schema_covers_ai_chat_runtime_tables(self):
        for table_name in ("ai_chat_sessions", "ai_chat_messages", "ai_psychology_profiles"):
            self.assertIn(table_name, REQUIRED_POSTGRES_TABLES)
            self.assertIn(table_name, REQUIRED_POSTGRES_COLUMNS)
        for column in ("thinking_content", "final_answer", "attachments_json"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["ai_chat_messages"])
        for column in ("hidden_premise_prompt", "support_strategy", "raw_payload"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["ai_psychology_profiles"])

    def test_required_schema_covers_wrong_summary_runtime_tables(self):
        for table_name in (
            "assignment_wrong_answer_ai_cache",
            "exam_paper_difficulty_ai_cache",
            "assignment_wrong_summary_jobs",
        ):
            self.assertIn(table_name, REQUIRED_POSTGRES_TABLES)
            self.assertIn(table_name, REQUIRED_POSTGRES_COLUMNS)
        for column in ("answer_signature", "result_json", "updated_at"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["assignment_wrong_answer_ai_cache"])
        for column in ("questions_signature", "prompt_version", "result_json"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["exam_paper_difficulty_ai_cache"])
        for column in ("teacher_id", "pending_text_questions", "error_message", "created_at"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["assignment_wrong_summary_jobs"])

    def test_required_schema_covers_behavior_runtime_tables(self):
        for table_name in (
            "classroom_behavior_events",
            "classroom_behavior_states",
            "classroom_behavior_profiles",
        ):
            self.assertIn(table_name, REQUIRED_POSTGRES_TABLES)
            self.assertIn(table_name, REQUIRED_POSTGRES_COLUMNS)
        for column in ("user_pk", "user_role", "action_type", "payload_json"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["classroom_behavior_events"])
        for column in (
            "profile_generation_pending",
            "next_profile_due_at",
            "online_accumulated_seconds",
            "last_presence_at",
            "ai_panel_open_total_seconds",
        ):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["classroom_behavior_states"])
        for column in (
            "trigger_event_id",
            "activity_count_snapshot",
            "support_strategy",
            "hidden_premise_prompt",
            "interaction_quality",
            "interaction_quality_label",
            "interaction_quality_reason",
            "trigger_mode",
            "raw_payload",
        ):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["classroom_behavior_profiles"])

    def test_required_schema_covers_smart_attendance_runtime_tables(self):
        for table_name in (
            "teacher_smart_classroom_credentials",
            "smart_classroom_schedule_items",
            "smart_classroom_checkin_sessions",
            "smart_classroom_checkin_students",
            "smart_attendance_daily_tasks",
            "smart_attendance_student_advice",
        ):
            self.assertIn(table_name, REQUIRED_POSTGRES_TABLES)
            self.assertIn(table_name, REQUIRED_POSTGRES_COLUMNS)
        for column in ("password_encrypted", "last_verified_at", "access_method_json"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["teacher_smart_classroom_credentials"])
        for column in ("remote_schedule_id", "match_status", "metadata_json"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["smart_classroom_schedule_items"])
        for column in ("remote_checkin_id", "checked_count", "late_or_early_count", "metadata_json"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["smart_classroom_checkin_sessions"])
        for column in ("student_number", "status_label", "local_match_status"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["smart_classroom_checkin_students"])
        for column in ("task_type", "task_date", "raw_payload_json", "finished_at"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["smart_attendance_daily_tasks"])
        for column in ("fingerprint", "attempts", "context_json", "last_error"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["smart_attendance_student_advice"])

    def test_required_schema_covers_account_support_and_integration_tables(self):
        for table_name in (
            "student_login_audit_logs",
            "student_password_reset_requests",
            "classroom_todos",
            "app_feedback",
            "app_feedback_attachments",
            "teacher_git_credentials",
            "teacher_academic_system_credentials",
            "teacher_academic_teaching_places",
        ):
            self.assertIn(table_name, REQUIRED_POSTGRES_TABLES)
            self.assertIn(table_name, REQUIRED_POSTGRES_COLUMNS)
        for column in ("login_sequence", "identifier_value", "device_label", "logged_at"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["student_login_audit_logs"])
        for column in ("status", "request_student_id_number", "reviewed_by_teacher_id", "review_note"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["student_password_reset_requests"])
        for column in ("owner_role", "owner_user_pk", "deleted_at", "metadata_json"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["classroom_todos"])
        for column in ("feedback_type", "section", "page_url", "status"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["app_feedback"])
        for column in ("feedback_id", "file_hash", "mime_type"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["app_feedback_attachments"])
        for column in ("remote_key", "auth_mode", "secret_encrypted", "last_used_at"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["teacher_git_credentials"])
        for column in ("school_code", "password_encrypted", "last_verified_at", "access_method_json"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["teacher_academic_system_credentials"])
        for column in ("place_key", "room_name", "seat_count", "sync_batch_id"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["teacher_academic_teaching_places"])

    def test_required_schema_covers_classroom_collaboration_and_live_tables(self):
        for table_name in (
            "study_groups",
            "study_group_members",
            "study_group_files",
            "group_submissions",
            "peer_reviews",
            "classroom_live_activities",
            "classroom_live_options",
            "classroom_live_responses",
            "classroom_live_questions",
            "classroom_live_help_signals",
        ):
            self.assertIn(table_name, REQUIRED_POSTGRES_TABLES)
            self.assertIn(table_name, REQUIRED_POSTGRES_COLUMNS)
        for column in ("join_policy", "leader_student_id", "metadata_json"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["study_groups"])
        for column in ("contribution_score", "added_by_user_pk", "left_at"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["study_group_members"])
        for column in ("uploaded_by_user_pk", "file_hash", "metadata_json"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["study_group_files"])
        for column in ("final_file_id", "blog_post_id", "teacher_feedback_md"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["group_submissions"])
        for column in ("reviewer_student_id", "reviewee_student_id", "share_with_reviewee"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["peer_reviews"])
        for column in ("kind", "allow_anonymous", "settings_json"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["classroom_live_activities"])
        for column in ("option_key", "is_correct", "sort_order"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["classroom_live_options"])
        for column in ("option_id", "is_anonymous", "metadata_json"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["classroom_live_responses"])
        for column in ("question_text", "addressed_by_teacher_id", "metadata_json"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["classroom_live_questions"])
        for column in ("signal_type", "resolved_by_teacher_id", "metadata_json"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["classroom_live_help_signals"])

    def test_required_schema_covers_agent_runtime_tables(self):
        for table_name in (
            "agent_tasks",
            "agent_task_events",
            "agent_task_composers",
            "agent_runtime_api_keys",
            "agent_runtime_key_checks",
            "agent_runtime_usage_snapshots",
        ):
            self.assertIn(table_name, REQUIRED_POSTGRES_TABLES)
            self.assertIn(table_name, REQUIRED_POSTGRES_COLUMNS)
        for column in ("event_type", "detail_json", "created_at"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["agent_task_events"])
        for column in ("teacher_id", "teacher_name", "page_label"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["agent_task_composers"])
        for column in ("key_fingerprint", "key_encrypted", "last_test_usage_json", "last_used_at"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["agent_runtime_api_keys"])
        for column in ("key_id", "response_ms", "usage_json"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["agent_runtime_key_checks"])
        for column in ("runtime_url", "usage_json", "fetched_by_teacher_id"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["agent_runtime_usage_snapshots"])

    def test_required_schema_covers_blog_social_and_crawler_tables(self):
        for table_name in (
            "blog_news_crawler_config",
            "blog_news_crawler_runs",
            "blog_news_crawler_items",
            "blog_sections",
            "blog_posts",
            "blog_comments",
            "blog_likes",
            "blog_bookmarks",
            "blog_attachments",
            "blog_media_assets",
            "blog_moderation_logs",
            "blog_ai_reply_jobs",
            "blog_post_views",
            "blog_opportunities",
            "blog_opportunity_user_states",
            "blog_follows",
            "blog_reports",
        ):
            self.assertIn(table_name, REQUIRED_POSTGRES_TABLES)
            self.assertIn(table_name, REQUIRED_POSTGRES_COLUMNS)
        for column in ("source_templates_json", "worker_status", "updated_by_teacher_id"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["blog_news_crawler_config"])
        for column in ("trigger_source", "candidate_count", "log_json"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["blog_news_crawler_runs"])
        for column in ("url_hash", "duplicate_of_post_id", "raw_json"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["blog_news_crawler_items"])
        for column in ("section_key", "source_keywords_json", "source_templates_json"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["blog_sections"])
        for column in ("author_identity", "section_key", "visibility", "system_tags_json", "bookmark_count"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["blog_posts"])
        for column in ("parent_comment_id", "emoji_payload_json", "attachments_json"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["blog_comments"])
        for column in ("target_type", "user_identity", "user_pk"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["blog_likes"])
        for column in ("post_id", "user_identity", "created_at"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["blog_bookmarks"])
        for column in ("file_hash", "image_width", "display_order"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["blog_attachments"])
        for column in ("uploader_identity", "file_hash", "updated_at"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["blog_media_assets"])
        for column in ("moderator_identity", "action", "reason"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["blog_moderation_logs"])
        for column in ("trigger_type", "assistant_comment_id", "error_message"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["blog_ai_reply_jobs"])
        for column in ("viewer_identity", "view_bucket", "dwell_seconds", "max_scroll_ratio"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["blog_post_views"])
        for column in ("opportunity_type", "regions_json", "deadline_at", "source_level", "last_verified_at"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["blog_opportunities"])
        for column in ("user_identity", "state", "reminder_at", "deadline_reminder_sent_at"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["blog_opportunity_user_states"])
        for column in ("user_identity", "target_type", "target_key"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["blog_follows"])
        for column in ("target_type", "reporter_identity", "reason_code", "resolved_by_identity"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["blog_reports"])

    def test_required_schema_covers_private_message_controls_and_emoji_tables(self):
        for table_name in (
            "private_message_blocks",
            "private_message_audit_logs",
            "custom_emojis",
            "emoji_usage_stats",
        ):
            self.assertIn(table_name, REQUIRED_POSTGRES_TABLES)
            self.assertIn(table_name, REQUIRED_POSTGRES_COLUMNS)
        for column in ("owner_identity", "blocked_identity", "blocked_display_name"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["private_message_blocks"])
        for column in ("message_id", "sender_identity", "recipient_identity"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["private_message_audit_logs"])
        for column in ("owner_user_role", "file_hash", "image_height"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["custom_emojis"])
        for column in ("emoji_type", "emoji_key", "usage_count"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["emoji_usage_stats"])

    def test_required_schema_covers_foundation_upload_and_snapshot_tables(self):
        for table_name in (
            "system_settings",
            "teacher_onboarding_state",
            "user_sessions",
            "organization_schools",
            "organization_colleges",
            "organization_departments",
            "teacher_organization_memberships",
            "student_shared_teacher_notes",
            "academic_semester_calendar_days",
            "course_files",
            "chunked_uploads",
            "submission_draft_files",
            "student_feedback_review_notes",
            "ui_copy_snapshots",
            "discussion_mood_snapshots",
        ):
            self.assertIn(table_name, REQUIRED_POSTGRES_TABLES)
            self.assertIn(table_name, REQUIRED_POSTGRES_COLUMNS)
        for column in ("key", "value", "updated_at"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["system_settings"])
        for column in ("dismissed_at", "completed_at", "dismiss_reason"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["teacher_onboarding_state"])
        for column in ("session_user_key", "expires_at", "updated_at"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["user_sessions"])
        for column in ("school_code", "display_order", "deactivated_at"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["organization_schools"])
        for column in ("college_name", "is_active", "updated_by_teacher_id"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["organization_colleges"])
        for column in ("department_name", "source", "deactivated_at"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["organization_departments"])
        for column in ("teacher_id", "is_primary", "deactivated_at"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["teacher_organization_memberships"])
        for column in ("note_text", "created_by_teacher_id", "updated_by_teacher_id"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["student_shared_teacher_notes"])
        for column in ("date", "week_index", "metadata_json"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["academic_semester_calendar_days"])
        for column in ("file_hash", "original_link", "uploaded_by_teacher_id"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["course_files"])
        for column in ("upload_id", "received_chunks", "temp_dir"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["chunked_uploads"])
        for column in ("draft_id", "relative_path", "file_hash"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["submission_draft_files"])
        for column in ("question_key", "reflection", "metadata_json"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["student_feedback_review_notes"])
        for column in ("snapshot_date", "payload_json", "generated_at"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["ui_copy_snapshots"])
        for column in ("mood_label", "latest_message_id", "raw_payload_json"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["discussion_mood_snapshots"])

    def test_required_schema_covers_learning_portfolio_and_signature_tables(self):
        for table_name in (
            "learning_material_progress",
            "learning_progress_snapshots",
            "cultivation_score_events",
            "cultivation_score_event_archives",
            "cultivation_weekly_snapshots",
            "cultivation_alerts",
            "ai_usage_log",
            "learning_stage_status",
            "student_learning_path_item_states",
            "student_portfolio_items",
            "student_portfolio_reflections",
            "student_growth_events",
            "electronic_signatures",
            "signature_usage_logs",
            "signature_access_requests",
        ):
            self.assertIn(table_name, REQUIRED_POSTGRES_TABLES)
            self.assertIn(table_name, REQUIRED_POSTGRES_COLUMNS)
        for column in ("material_id", "active_seconds", "max_scroll_ratio", "mastered", "mastery_attempts"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["learning_material_progress"])
        for column in ("score", "components_json", "dirty"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["learning_progress_snapshots"])
        for column in ("event_type", "delta", "source_ref"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["cultivation_score_events"])
        for column in ("archive_month", "event_count", "total_delta", "last_event_at"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["cultivation_score_event_archives"])
        for column in ("week_start", "week_end", "snapshot_source"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["cultivation_weekly_snapshots"])
        for column in ("rule_key", "severity", "status", "evidence_json", "snoozed_until"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["cultivation_alerts"])
        for column in ("task_type", "priority", "duration_ms", "prompt_tokens_estimate"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["ai_usage_log"])
        for column in ("stage_key", "readiness_score", "certificate_id"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["learning_stage_status"])
        for column in ("item_key", "snoozed_until", "metadata_json"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["student_learning_path_item_states"])
        for column in ("source_type", "cover_file_hash", "teacher_recommended_by"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["student_portfolio_items"])
        for column in ("reflection_text", "ability_tags_json", "evidence_notes"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["student_portfolio_reflections"])
        for column in ("event_type", "source_id", "importance"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["student_growth_events"])
        for column in ("scope_level", "stored_path", "deleted_at"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["electronic_signatures"])
        self.assertIn("subject_id", REQUIRED_POSTGRES_COLUMNS["electronic_signatures"])
        for column in ("signature_name_snapshot", "context_label", "user_agent"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["signature_usage_logs"])
        for column in ("requester_teacher_id", "reviewed_at", "reviewed_by_teacher_id"):
            self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["signature_access_requests"])
        for table_name in (
            "signature_function_points",
            "signature_access_request_items",
            "signature_access_request_reviewers",
        ):
            self.assertIn(table_name, REQUIRED_POSTGRES_TABLES)
            self.assertIn(table_name, REQUIRED_POSTGRES_COLUMNS)

    def test_validate_schema_blocks_missing_table(self):
        conn = FakePostgresConnection(missing_tables=("submissions",))

        with self.assertRaises(DatabaseProgrammingError) as ctx:
            validate_postgres_schema(conn)

        self.assertIn("submissions", str(ctx.exception))

    def test_validate_schema_blocks_missing_column(self):
        conn = FakePostgresConnection(missing_columns={"submission_files": ("stored_path",)})

        with self.assertRaises(DatabaseProgrammingError) as ctx:
            validate_postgres_schema(conn)

        self.assertIn("submission_files", str(ctx.exception))
        self.assertIn("stored_path", str(ctx.exception))

    def test_ui_preferences_new_columns_are_required_and_repaired_by_startup_schema(self):
        from classroom_app.db.schema_user_ui_preferences import ensure_user_ui_preferences_schema

        for column in ("appearance", "glass"):
            with self.subTest(column=column):
                self.assertIn(column, REQUIRED_POSTGRES_COLUMNS["user_ui_preferences"])
                conn = FakePostgresConnection(missing_columns={"user_ui_preferences": (column,)})
                with self.assertRaises(DatabaseProgrammingError) as raised:
                    validate_postgres_schema(conn)
                self.assertIn(f"user_ui_preferences({column})", str(raised.exception))
                ensure_user_ui_preferences_schema(conn, engine="postgres")
                self.assertEqual(validate_postgres_schema(conn)["status"], "ok")

    def test_init_database_dispatches_postgres_validation_without_sqlite_initializers(self):
        original_engine = config.DB_ENGINE
        config.DB_ENGINE = "postgres"
        conn = FakePostgresConnection()
        guard_conn = FakePostgresConnection()
        try:
            with patch("classroom_app.db.startup_lock.connect_postgres", return_value=guard_conn), patch(
                "classroom_app.db.schema.get_db_connection", return_value=conn
            ), patch(
                "classroom_app.db.schema.ensure_foundation_schema"
            ) as sqlite_initializer, patch(
                "classroom_app.db.schema.ensure_cultivation_progress_schema"
            ) as cultivation_schema, patch(
                "classroom_app.db.schema.ensure_signature_workflow_schema"
            ) as signature_workflow_schema, patch(
                "classroom_app.services.cultivation_display_service.ensure_cultivation_display_schema"
            ) as display_schema, patch(
                "classroom_app.db.schema.ensure_ai_job_schema"
            ) as ai_jobs_schema, patch(
                "classroom_app.db.schema.ensure_career_path_schema"
            ) as career_schema, patch(
                "classroom_app.db.schema.ensure_resume_schema"
            ) as resume_schema, patch(
                "classroom_app.db.schema_agent_ext._SCHEMA_READY", False
            ):
                from contextlib import ExitStack
                with ExitStack() as migrations:
                    runtime_mocks={name:migrations.enter_context(patch('classroom_app.db.schema.'+name)) for name in (
                        'ensure_wanderer_schema','ensure_wanderer_world_schema','ensure_wanderer_runtime_schema',
                        'ensure_wanderer_social_schema','migrate_relationship_affinities')}
                    migrations.enter_context(patch('classroom_app.services.wanderer_resource_service.migrate_capacity'))
                    migrations.enter_context(patch('classroom_app.services.wanderer_resource_service.migrate_social_capacity'))
                    report = database.init_database()
                    for name,mock in runtime_mocks.items():
                        if name.startswith('ensure_'):
                            mock.assert_called_once_with(conn,allow_schema_changes=True)
        finally:
            config.DB_ENGINE = original_engine

        self.assertEqual("ok", report["status"])
        self.assertTrue(conn.closed)
        self.assertTrue(guard_conn.closed)
        self.assertTrue(guard_conn.rolled_back)
        self.assertTrue(any('pg_advisory_lock' in sql for sql, _ in guard_conn.executed_sql))
        self.assertTrue(any('pg_advisory_unlock' in sql for sql, _ in guard_conn.executed_sql))
        cultivation_schema.assert_called_once_with(conn, engine="postgres")
        signature_workflow_schema.assert_called_once_with(conn)
        display_schema.assert_called_once_with(conn)
        ai_jobs_schema.assert_called_once_with(conn, engine="postgres")
        career_schema.assert_called_once_with(conn)
        resume_schema.assert_called_once_with(conn)
        sqlite_initializer.assert_not_called()
        executed = [" ".join(sql.split()) for sql, _ in conn.executed_sql]
        created_tables = {
            match.group(1)
            for sql in executed
            if (match := re.match(r"CREATE TABLE IF NOT EXISTS ([A-Za-z_][A-Za-z0-9_]*)", sql))
        }
        expected_agent_tables = set().union(*self.AGENT_RUNTIME_TABLES_BY_MODULE.values())
        self.assertTrue(expected_agent_tables.issubset(created_tables))
        self.assertTrue(self.SOFTWARE_TABLES <= set(created_tables))
        self.assertEqual(self.CLASSECHO_RUNTIME_TABLES, {t for t in created_tables if t.startswith("ce_")})
        self.assertTrue(any("CREATE UNIQUE INDEX IF NOT EXISTS ce_one_active_lesson" in q for q in executed))
        for table in ("agent_tasks", "agent_task_composers"):
            self.assertIn(
                f"UPDATE {table} SET actor_id=teacher_id WHERE actor_id IS NULL AND actor_role='teacher'",
                executed,
            )
        self.assertIn(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_composers_actor ON agent_task_composers(actor_role, actor_id)",
            executed,
        )


if __name__ == "__main__":
    unittest.main()
