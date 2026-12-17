import asyncio
import json
import sqlite3
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from fastapi import HTTPException

from classroom_app.routers.materials_parts import node_ops
from classroom_app.routers.materials_parts import learning as learning_router
from classroom_app.routers.materials_parts.generation_helpers import (
    _build_ai_material_rewrite_system_prompt,
    _normalize_material_scope_level,
    _normalize_rewrite_strictness,
)


TEACHER = {"id": 1, "role": "teacher", "name": "T1"}


def _make_conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE teachers (id INTEGER PRIMARY KEY, is_active INTEGER DEFAULT 1, is_super_admin INTEGER DEFAULT 0,
            school_code TEXT DEFAULT '', school_name TEXT DEFAULT '', college TEXT DEFAULT '', department TEXT DEFAULT '');
        CREATE TABLE course_materials (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            teacher_id INTEGER, parent_id INTEGER, root_id INTEGER,
            material_path TEXT, name TEXT, node_type TEXT,
            mime_type TEXT DEFAULT '', preview_type TEXT DEFAULT '', ai_capability TEXT DEFAULT '',
            file_ext TEXT DEFAULT '', file_hash TEXT, file_size INTEGER DEFAULT 0,
            ai_parse_status TEXT DEFAULT 'idle', ai_parse_result_json TEXT,
            check_questions_json TEXT DEFAULT '', check_questions_status TEXT DEFAULT 'idle',
            check_questions_error TEXT DEFAULT '', check_questions_generated_at TEXT,
            ai_optimize_status TEXT DEFAULT 'idle', ai_optimized_markdown TEXT,
            owner_role TEXT DEFAULT 'teacher', owner_user_pk INTEGER,
            scope_level TEXT DEFAULT 'private',
            school_code TEXT DEFAULT '', school_name TEXT DEFAULT '', college TEXT DEFAULT '', department TEXT DEFAULT '',
            published_at TEXT, created_at TEXT, updated_at TEXT
        );
        """
    )
    conn.execute("INSERT INTO teachers (id) VALUES (1)")
    conn.commit()
    return conn


class _NodeOpsPatches:
    """Patch node_ops externals so endpoints run against a bare sqlite conn."""

    def __init__(self, conn):
        self.conn = conn
        self.written_files = {}

        @contextmanager
        def fake_get_db_connection():
            yield conn

        async def fake_write_material_file(file_hash, payload_bytes):
            self.written_files[file_hash] = payload_bytes

        self._patches = [
            patch.object(node_ops, "get_db_connection", fake_get_db_connection),
            patch.object(node_ops, "refresh_root_git_metadata", lambda *a, **k: {}),
            patch.object(node_ops, "_fetch_material_response_item", lambda conn_, mid, user: {"id": int(mid)}),
            patch.object(node_ops, "load_teacher_org_scope", lambda conn_, tid: {
                "school_code": "gx", "school_name": "GX", "college": "IT学院", "department": "软件工程系",
            }),
            patch.object(node_ops, "_write_material_file", fake_write_material_file),
        ]

    def __enter__(self):
        for item in self._patches:
            item.start()
        return self

    def __exit__(self, *exc):
        for item in self._patches:
            item.stop()
        return False


def _row(conn, material_id):
    return conn.execute("SELECT * FROM course_materials WHERE id = ?", (material_id,)).fetchone()


class MaterialNodeOpsTests(unittest.TestCase):
    def setUp(self):
        self.conn = _make_conn()
        self.patcher = _NodeOpsPatches(self.conn)
        self.patcher.__enter__()

    def tearDown(self):
        self.patcher.__exit__()
        self.conn.close()

    # -------- helpers --------
    def _create_folder(self, name, parent_id=None):
        result = asyncio.run(
            node_ops.create_material_folder(node_ops.MaterialFolderCreateRequest(name=name, parent_id=parent_id), TEACHER)
        )
        return int(result["material"]["id"])

    def _create_file(self, name, parent_id=None, content=""):
        result = asyncio.run(
            node_ops.create_material_markdown_file(
                node_ops.MaterialFileCreateRequest(name=name, parent_id=parent_id, content=content), TEACHER
            )
        )
        return int(result["material"]["id"])

    def _move(self, material_id, target_parent_id):
        return asyncio.run(
            node_ops.move_material_node(material_id, node_ops.MaterialMoveRequest(target_parent_id=target_parent_id), TEACHER)
        )

    # -------- name / scope normalization --------
    def test_normalize_node_name_rejects_path_chars(self):
        with self.assertRaises(HTTPException):
            node_ops._normalize_node_name("a/b")
        with self.assertRaises(HTTPException):
            node_ops._normalize_node_name(".git")
        with self.assertRaises(HTTPException):
            node_ops._normalize_node_name("   ")
        self.assertEqual(node_ops._normalize_node_name(" 第4次课 "), "第4次课")

    def test_scope_level_normalization(self):
        self.assertEqual(_normalize_material_scope_level("public"), "public")
        self.assertEqual(_normalize_material_scope_level("SCHOOL"), "school")
        self.assertEqual(_normalize_material_scope_level("bogus"), "private")

    def test_rewrite_strictness(self):
        self.assertEqual(_normalize_rewrite_strictness("strict"), "strict")
        self.assertEqual(_normalize_rewrite_strictness("nope"), "balanced")
        strict_prompt = _build_ai_material_rewrite_system_prompt("optimize", "strict")
        self.assertIn("一字不改", strict_prompt)
        polish_prompt = _build_ai_material_rewrite_system_prompt("polish")
        self.assertIn("润色", polish_prompt)

    # -------- create --------
    def test_create_root_folder_is_own_root_and_private(self):
        folder_id = self._create_folder("课程A")
        row = _row(self.conn, folder_id)
        self.assertEqual(row["node_type"], "folder")
        self.assertIsNone(row["parent_id"])
        self.assertEqual(int(row["root_id"]), folder_id)
        self.assertEqual(row["scope_level"], "private")
        self.assertEqual(row["material_path"], "课程A")

    def test_nested_folder_inherits_root_scope(self):
        root_id = self._create_folder("课程B")
        self.conn.execute("UPDATE course_materials SET scope_level='public' WHERE id=?", (root_id,))
        self.conn.commit()
        child_id = self._create_folder("第1章", parent_id=root_id)
        row = _row(self.conn, child_id)
        self.assertEqual(int(row["parent_id"]), root_id)
        self.assertEqual(int(row["root_id"]), root_id)
        self.assertEqual(row["scope_level"], "public")
        self.assertEqual(row["material_path"], "课程B/第1章")

    def test_create_markdown_file_appends_extension(self):
        root_id = self._create_folder("课程C")
        file_id = self._create_file("讲义", parent_id=root_id)
        row = _row(self.conn, file_id)
        self.assertEqual(row["name"], "讲义.md")
        self.assertEqual(row["preview_type"], "markdown")
        self.assertEqual(row["material_path"], "课程C/讲义.md")
        self.assertTrue(self.patcher.written_files)

    def test_duplicate_name_gets_unique_suffix(self):
        self._create_folder("重复")
        second_id = self._create_folder("重复")
        row = _row(self.conn, second_id)
        self.assertEqual(row["name"], "重复 (2)")

    # -------- move --------
    def test_move_file_updates_path_root_and_scope(self):
        src_root = self._create_folder("源目录")
        dst_root = self._create_folder("目标目录")
        self.conn.execute("UPDATE course_materials SET scope_level='school' WHERE id=?", (dst_root,))
        self.conn.commit()
        file_id = self._create_file("讲义", parent_id=src_root)

        result = self._move(file_id, dst_root)
        self.assertEqual(result["status"], "success")
        row = _row(self.conn, file_id)
        self.assertEqual(int(row["parent_id"]), dst_root)
        self.assertEqual(int(row["root_id"]), dst_root)
        self.assertEqual(row["material_path"], "目标目录/讲义.md")
        self.assertEqual(row["scope_level"], "school")

    def test_move_folder_moves_subtree(self):
        src_root = self._create_folder("A")
        child = self._create_folder("子层", parent_id=src_root)
        file_id = self._create_file("笔记", parent_id=child)
        dst_root = self._create_folder("B")

        self._move(child, dst_root)
        child_row = _row(self.conn, child)
        file_row = _row(self.conn, file_id)
        self.assertEqual(child_row["material_path"], "B/子层")
        self.assertEqual(file_row["material_path"], "B/子层/笔记.md")
        self.assertEqual(int(file_row["root_id"]), dst_root)

    def test_move_into_own_descendant_rejected(self):
        root = self._create_folder("外层")
        inner = self._create_folder("内层", parent_id=root)
        with self.assertRaises(HTTPException) as ctx:
            self._move(root, inner)
        self.assertEqual(ctx.exception.status_code, 400)

    def test_move_to_root_becomes_own_root(self):
        root = self._create_folder("外层2")
        inner = self._create_folder("内层2", parent_id=root)
        self._move(inner, None)
        row = _row(self.conn, inner)
        self.assertIsNone(row["parent_id"])
        self.assertEqual(int(row["root_id"]), inner)
        self.assertEqual(row["material_path"], "内层2")

    def test_move_conflict_auto_renames(self):
        root_a = self._create_folder("甲")
        root_b = self._create_folder("乙")
        self._create_file("讲义", parent_id=root_b)
        file_id = self._create_file("讲义", parent_id=root_a)
        result = self._move(file_id, root_b)
        self.assertTrue(result["renamed"])
        row = _row(self.conn, file_id)
        self.assertEqual(row["name"], "讲义 (2).md")
        self.assertEqual(row["material_path"], "乙/讲义 (2).md")

    def test_get_material_subtree_sorts_tree_and_hides_git_internal_nodes(self):
        root = self._create_folder("课程树")
        lesson = self._create_folder("第1课", parent_id=root)
        file_id = self._create_file("导读", parent_id=lesson, content="# 导读")
        root_file = self._create_file("说明", parent_id=root, content="# 说明")
        self.conn.execute(
            """
            INSERT INTO course_materials
                (teacher_id, parent_id, root_id, material_path, name, node_type, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 'folder', ?, ?)
            """,
            (1, root, root, "课程树/.git", ".git", "2026-01-01T00:00:00", "2026-01-01T00:00:00"),
        )
        self.conn.commit()

        result = asyncio.run(node_ops.get_material_subtree(file_id, TEACHER))

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["selected_id"], file_id)
        self.assertEqual(result["tree"]["id"], root)
        self.assertEqual(result["stats"]["folder_count"], 2)
        self.assertEqual(result["stats"]["file_count"], 2)
        self.assertEqual(result["stats"]["total_size"], len("# 导读".encode("utf-8")) + len("# 说明".encode("utf-8")))
        self.assertEqual([child["name"] for child in result["tree"]["children"]], ["第1课", "说明.md"])
        self.assertEqual(result["tree"]["children"][0]["children"][0]["id"], file_id)
        self.assertNotIn(".git", json.dumps(result["tree"], ensure_ascii=False))

    def test_folder_options_excludes_source_subtree_and_respects_super_admin_owner(self):
        src = self._create_folder("待移动目录")
        src_child = self._create_folder("子目录", parent_id=src)
        dst = self._create_folder("目标目录")

        result = asyncio.run(node_ops.list_material_folder_options(exclude_subtree_of=src, user=TEACHER))
        folder_ids = [item["id"] for item in result["folders"]]
        self.assertIn(dst, folder_ids)
        self.assertNotIn(src, folder_ids)
        self.assertNotIn(src_child, folder_ids)

        # 超管查看另一位教师的目录选项时，应返回该材料所属教师的文件夹（而非超管自己的文件夹）
        self.conn.execute("INSERT INTO teachers (id, is_super_admin) VALUES (2, 1)")
        self.conn.execute("INSERT INTO teachers (id, is_super_admin) VALUES (3, 0)")
        self.conn.commit()
        admin = {"id": 2, "role": "teacher", "name": "Admin"}
        other = {"id": 3, "role": "teacher", "name": "Other"}
        admin_folder = asyncio.run(
            node_ops.create_material_folder(node_ops.MaterialFolderCreateRequest(name="超管目录"), admin)
        )["material"]["id"]
        other_src = asyncio.run(
            node_ops.create_material_folder(node_ops.MaterialFolderCreateRequest(name="他人源目录"), other)
        )["material"]["id"]
        other_dst = asyncio.run(
            node_ops.create_material_folder(node_ops.MaterialFolderCreateRequest(name="他人目标目录"), other)
        )["material"]["id"]

        admin_options = asyncio.run(node_ops.list_material_folder_options(exclude_subtree_of=other_src, user=admin))
        admin_folder_ids = [item["id"] for item in admin_options["folders"]]
        self.assertIn(other_dst, admin_folder_ids)
        self.assertNotIn(other_src, admin_folder_ids)
        self.assertNotIn(admin_folder, admin_folder_ids)

    def test_move_root_folder_with_git_metadata_into_another_folder(self):
        repo = self._create_folder("408临考必背考点")
        note = self._create_file("考点汇总", parent_id=repo, content="# 408")
        self.conn.execute(
            """
            INSERT INTO course_materials
                (teacher_id, parent_id, root_id, material_path, name, node_type, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 'folder', ?, ?)
            """,
            (1, repo, repo, "408临考必背考点/.git", ".git", "2026-12-17T00:00:00", "2026-12-17T00:00:00"),
        )
        dst = self._create_folder("我的考试")
        self.conn.commit()

        result = self._move(repo, dst)
        self.assertEqual(result["status"], "success")
        repo_row = _row(self.conn, repo)
        note_row = _row(self.conn, note)
        self.assertEqual(int(repo_row["parent_id"]), dst)
        self.assertEqual(int(repo_row["root_id"]), dst)
        self.assertEqual(repo_row["material_path"], "我的考试/408临考必背考点")
        self.assertEqual(note_row["material_path"], "我的考试/408临考必背考点/考点汇总.md")
        self.assertEqual(int(note_row["root_id"]), dst)


class MaterialLearningBindingContextTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(
            """
            CREATE TABLE classes (id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE courses (id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE class_offerings (id INTEGER PRIMARY KEY, class_id INTEGER, course_id INTEGER,
                teacher_id INTEGER, semester TEXT, home_learning_material_id INTEGER);
            CREATE TABLE class_offering_sessions (id INTEGER PRIMARY KEY, class_offering_id INTEGER,
                order_index INTEGER, title TEXT, learning_material_id INTEGER);
            CREATE TABLE class_offering_learning_materials (id INTEGER PRIMARY KEY AUTOINCREMENT,
                class_offering_id INTEGER, session_id INTEGER, material_id INTEGER, sort_order INTEGER,
                created_by_teacher_id INTEGER, created_at TEXT, updated_at TEXT);
            """
        )
        self.conn.execute("INSERT INTO classes (id,name) VALUES (1,'软工2406')")
        self.conn.execute("INSERT INTO courses (id,name) VALUES (1,'服务器配置')")
        self.conn.execute(
            "INSERT INTO class_offerings (id,class_id,course_id,teacher_id,semester,home_learning_material_id)"
            " VALUES (5,1,1,1,'2025-2026-1',NULL)"
        )
        self.conn.execute(
            "INSERT INTO class_offering_sessions (id,class_offering_id,order_index,title,learning_material_id)"
            " VALUES (10,5,1,'第一课',NULL)"
        )
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def test_bindings_merge_list_table_and_legacy_columns(self):
        # 列表表绑定到课次 10；旧单列绑定首页
        self.conn.execute(
            "INSERT INTO class_offering_learning_materials (class_offering_id,session_id,material_id,sort_order,created_by_teacher_id)"
            " VALUES (5,10,100,0,1)"
        )
        self.conn.execute("UPDATE class_offerings SET home_learning_material_id=100 WHERE id=5")
        self.conn.commit()
        context = learning_router._load_material_learning_binding_context(self.conn, 100, 1)
        offering = context["offerings"][0]
        self.assertTrue(offering["home_bound"])
        self.assertEqual(offering["bound_session_ids"], [10])
        self.assertIn((5, 0), context["bound_targets"])
        self.assertIn((5, 10), context["bound_targets"])

    def test_bindings_empty_material(self):
        context = learning_router._load_material_learning_binding_context(self.conn, 999, 1)
        offering = context["offerings"][0]
        self.assertFalse(offering["home_bound"])
        self.assertEqual(offering["bound_session_ids"], [])
        self.assertEqual(context["bound_targets"], [])


class MaterialTransferWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(
            """
            CREATE TABLE teachers (
                id INTEGER PRIMARY KEY, is_active INTEGER DEFAULT 1, is_super_admin INTEGER DEFAULT 0,
                school_code TEXT DEFAULT '', school_name TEXT DEFAULT '', college TEXT DEFAULT '', department TEXT DEFAULT ''
            );
            CREATE TABLE classes (id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE courses (id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE class_offerings (
                id INTEGER PRIMARY KEY, class_id INTEGER, course_id INTEGER,
                teacher_id INTEGER, semester TEXT, home_learning_material_id INTEGER
            );
            CREATE TABLE class_offering_sessions (
                id INTEGER PRIMARY KEY, class_offering_id INTEGER,
                order_index INTEGER, title TEXT, learning_material_id INTEGER, updated_at TEXT
            );
            CREATE TABLE class_offering_learning_materials (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                class_offering_id INTEGER, session_id INTEGER, material_id INTEGER, sort_order INTEGER DEFAULT 0,
                created_by_teacher_id INTEGER, created_at TEXT, updated_at TEXT
            );
            CREATE TABLE course_material_assignments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                material_id INTEGER, class_offering_id INTEGER, assigned_by_teacher_id INTEGER,
                publication_mode TEXT DEFAULT 'explicit', created_at TEXT
            );
            CREATE TABLE material_ai_import_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                teacher_id INTEGER, document_type TEXT,
                parse_status TEXT DEFAULT 'completed',
                package_material_id INTEGER, source_material_id INTEGER, parsed_material_id INTEGER
            );
            CREATE TABLE course_materials (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                teacher_id INTEGER, parent_id INTEGER, root_id INTEGER,
                material_path TEXT, name TEXT, node_type TEXT,
                mime_type TEXT DEFAULT '', preview_type TEXT DEFAULT 'binary', ai_capability TEXT DEFAULT 'none',
                file_ext TEXT DEFAULT '', file_hash TEXT, file_size INTEGER DEFAULT 0,
                ai_parse_status TEXT DEFAULT 'idle', ai_parse_result_json TEXT,
                check_questions_json TEXT DEFAULT '', check_questions_status TEXT DEFAULT 'idle',
                check_questions_error TEXT DEFAULT '', check_questions_generated_at TEXT,
                ai_optimize_status TEXT DEFAULT 'idle', ai_optimized_markdown TEXT,
                summary TEXT DEFAULT '',
                git_repo_status TEXT DEFAULT 'plain',
                owner_role TEXT DEFAULT 'teacher', owner_user_pk INTEGER,
                scope_level TEXT DEFAULT 'private',
                student_visible INTEGER NOT NULL DEFAULT 0,
                school_code TEXT DEFAULT '', school_name TEXT DEFAULT '', college TEXT DEFAULT '', department TEXT DEFAULT '',
                published_at TEXT, created_at TEXT, updated_at TEXT
            );
            """
        )
        self.conn.execute(
            "INSERT INTO teachers (id, school_code, school_name, college, department) VALUES (1, 'gx', 'GX', 'IT学院', '软件工程系')"
        )
        self.conn.execute(
            "INSERT INTO teachers (id, school_code, school_name, college, department) VALUES (2, 'gx', 'GX', '理学院', '数学系')"
        )
        self.conn.execute("INSERT INTO classes (id, name) VALUES (1, '软工2401')")
        self.conn.execute("INSERT INTO courses (id, name) VALUES (1, '计算机网络')")
        self.conn.execute(
            "INSERT INTO class_offerings (id, class_id, course_id, teacher_id, semester, home_learning_material_id)"
            " VALUES (50, 1, 1, 1, '2026-2027-1', NULL)"
        )
        self.conn.execute(
            "INSERT INTO class_offering_sessions (id, class_offering_id, order_index, title, learning_material_id, updated_at)"
            " VALUES (501, 50, 1, '第1次课', NULL, '2026-12-17T00:00:00')"
        )
        self.conn.commit()
        self.patcher = _NodeOpsPatches(self.conn)
        self.patcher.__enter__()
        self.transfer_org_patch = patch(
            "classroom_app.services.material_transfer_service.load_teacher_org_scope",
            lambda conn_, tid: {
                "school_code": "gx", "school_name": "GX", "college": "IT学院", "department": "软件工程系",
            },
        )
        self.transfer_org_patch.start()

    def tearDown(self):
        self.transfer_org_patch.stop()
        self.patcher.__exit__()
        self.conn.close()

    def _create_folder(self, name, parent_id=None, user=TEACHER):
        res = asyncio.run(
            node_ops.create_material_folder(node_ops.MaterialFolderCreateRequest(name=name, parent_id=parent_id), user)
        )
        return int(res["material"]["id"])

    def _create_file(self, name, parent_id=None, content="# demo", user=TEACHER):
        res = asyncio.run(
            node_ops.create_material_markdown_file(
                node_ops.MaterialFileCreateRequest(name=name, parent_id=parent_id, content=content), user
            )
        )
        return int(res["material"]["id"])

    def test_folder_options_root_only_keyword_view_and_excludes_files(self):
        exam_root = self._create_folder("我的考试")
        exam_sub = self._create_folder("考试子目录", parent_id=exam_root)
        other_root = self._create_folder("课程讲义")
        postclass_root = self._create_folder("AI生成-试卷分析表-软工2401")
        self.conn.execute(
            "INSERT INTO material_ai_import_records (teacher_id, document_type, parse_status, package_material_id) VALUES (1, 'exam_analysis', 'completed', ?)",
            (postclass_root,),
        )
        self.conn.commit()
        exam_file = self._create_file("考试大纲", parent_id=None)

        # 仅返回文件夹，且 root_only=True 与 keyword 搜索可同时生效
        root_search = asyncio.run(
            node_ops.list_material_folder_options(exclude_subtree_of=None, root_only=True, keyword="考试", user=TEACHER)
        )
        ids = [item["id"] for item in root_search["folders"]]
        self.assertEqual(ids, [exam_root])
        self.assertNotIn(exam_sub, ids)
        self.assertNotIn(exam_file, ids)
        self.assertTrue(root_search["folders"][0]["is_root"])

        # learning 视图自动排除课后/试卷分析表归档目录
        learning_only = asyncio.run(
            node_ops.list_material_folder_options(exclude_subtree_of=None, root_only=True, library_view="learning", user=TEACHER)
        )
        learning_ids = [item["id"] for item in learning_only["folders"]]
        self.assertIn(exam_root, learning_ids)
        self.assertIn(other_root, learning_ids)
        self.assertNotIn(postclass_root, learning_ids)

        # exclude_subtree_ids 支持排除多个目录及其子树
        excluded = asyncio.run(
            node_ops.list_material_folder_options(
                exclude_subtree_of=None,
                exclude_subtree_ids=f"{exam_root},{postclass_root}",
                user=TEACHER,
            )
        )
        excluded_ids = [item["id"] for item in excluded["folders"]]
        self.assertEqual(excluded_ids, [other_root])

    def test_classroom_binding_blocks_move_allows_copy_and_unbind_unlocks_move(self):
        folder = self._create_folder("计网课程包")
        sub = self._create_folder("第1章", parent_id=folder)
        inner_file = self._create_file("绪论", parent_id=sub, content="# 绪论")
        dst = self._create_folder("归档总目录")

        # 绑定外层文件夹到课堂分配，并绑定内部文件到课次与首页
        self.conn.execute(
            "INSERT INTO course_material_assignments (material_id, class_offering_id, assigned_by_teacher_id) VALUES (?, 50, 1)",
            (folder,),
        )
        self.conn.execute(
            "INSERT INTO class_offering_learning_materials (class_offering_id, session_id, material_id, created_by_teacher_id)"
            " VALUES (50, 501, ?, 1)",
            (inner_file,),
        )
        self.conn.execute("UPDATE class_offering_sessions SET learning_material_id = ? WHERE id = 501", (inner_file,))
        self.conn.execute("UPDATE class_offerings SET home_learning_material_id = ? WHERE id = 50", (inner_file,))
        self.conn.commit()

        # 1. preflight 检测到绑定：禁止移动，允许复制
        preflight = asyncio.run(
            node_ops.material_transfer_preflight(
                node_ops.MaterialTransferPreflightRequest(material_ids=[folder], action="move"), TEACHER
            )
        )
        self.assertTrue(preflight["any_bound_to_classroom"])
        self.assertFalse(preflight["can_move_all"])
        self.assertTrue(preflight["can_copy_all"])
        self.assertEqual(preflight["bound_item_count"], 1)
        bound_node_ids = {node["id"] for node in preflight["bound_items"][0]["bound_nodes"]}
        self.assertIn(folder, bound_node_ids)
        self.assertIn(inner_file, bound_node_ids)

        # 2. 单个/批量移动均被 409 拦截
        with self.assertRaises(HTTPException) as single_ctx:
            asyncio.run(node_ops.move_material_node(folder, node_ops.MaterialMoveRequest(target_parent_id=dst), TEACHER))
        self.assertEqual(single_ctx.exception.status_code, 409)
        self.assertIn("绑定课堂", str(single_ctx.exception.detail))

        with self.assertRaises(HTTPException) as batch_ctx:
            asyncio.run(
                node_ops.batch_transfer_materials(
                    node_ops.MaterialBatchTransferRequest(action="move", material_ids=[folder], target_parent_id=dst),
                    TEACHER,
                )
            )
        self.assertEqual(batch_ctx.exception.status_code, 409)

        # 3. 复制允许执行，完整克隆子树且不继承课堂绑定
        copy_res = asyncio.run(
            node_ops.copy_material_node(folder, node_ops.MaterialCopyRequest(target_parent_id=dst), TEACHER)
        )
        self.assertEqual(copy_res["status"], "success")
        self.assertEqual(copy_res["copied_count"], 3)
        copied_id = int(copy_res["material"]["id"])
        copied_row = _row(self.conn, copied_id)
        self.assertEqual(copied_row["material_path"], "归档总目录/计网课程包")
        copied_file = self.conn.execute(
            "SELECT * FROM course_materials WHERE material_path = ?",
            ("归档总目录/计网课程包/第1章/绪论.md",),
        ).fetchone()
        self.assertIsNotNone(copied_file)
        self.assertEqual(copied_file["file_hash"], _row(self.conn, inner_file)["file_hash"])
        # 副本无课堂绑定
        copy_preflight = asyncio.run(
            node_ops.material_transfer_preflight(
                node_ops.MaterialTransferPreflightRequest(material_ids=[copied_id], action="move"), TEACHER
            )
        )
        self.assertFalse(copy_preflight["any_bound_to_classroom"])
        self.assertTrue(copy_preflight["can_move_all"])

        # 4. 解绑后允许移动
        unbind_res = asyncio.run(
            node_ops.unbind_material_classrooms(
                node_ops.MaterialUnbindClassroomsRequest(material_ids=[folder]), TEACHER
            )
        )
        self.assertEqual(unbind_res["status"], "success")
        self.assertGreaterEqual(unbind_res["unbound_count"], 2)
        self.assertIsNone(
            self.conn.execute("SELECT learning_material_id FROM class_offering_sessions WHERE id = 501").fetchone()[0]
        )
        self.assertIsNone(
            self.conn.execute("SELECT home_learning_material_id FROM class_offerings WHERE id = 50").fetchone()[0]
        )

        after_unbind = asyncio.run(
            node_ops.material_transfer_preflight(
                node_ops.MaterialTransferPreflightRequest(material_ids=[folder], action="move"), TEACHER
            )
        )
        self.assertFalse(after_unbind["any_bound_to_classroom"])
        self.assertTrue(after_unbind["can_move_all"])

        move_res = asyncio.run(
            node_ops.move_material_node(folder, node_ops.MaterialMoveRequest(target_parent_id=dst), TEACHER)
        )
        self.assertEqual(move_res["status"], "success")
        self.assertEqual(int(_row(self.conn, folder)["parent_id"]), dst)
        self.assertEqual(int(_row(self.conn, inner_file)["root_id"]), dst)

    def test_permission_alignment_for_folder_and_root_on_move_and_copy(self):
        public_dst = self._create_folder("全校公开目录")
        self.conn.execute(
            "UPDATE course_materials SET scope_level = 'school', student_visible = 1, published_at = '2026-12-01T00:00:00' WHERE id = ?",
            (public_dst,),
        )
        self.conn.commit()

        priv_folder = self._create_folder("私有备考夹")
        priv_file = self._create_file("考点", parent_id=priv_folder, content="# 考点")

        # 1. 复制私有文件夹到全校公开目录 -> 副本整棵子树对齐为 school + student_visible=1
        copy_to_school = asyncio.run(
            node_ops.copy_material_node(priv_folder, node_ops.MaterialCopyRequest(target_parent_id=public_dst), TEACHER)
        )
        copied_folder_id = int(copy_to_school["material"]["id"])
        copied_folder = _row(self.conn, copied_folder_id)
        copied_child = self.conn.execute(
            "SELECT * FROM course_materials WHERE parent_id = ?",
            (copied_folder_id,),
        ).fetchone()
        self.assertEqual(copied_folder["scope_level"], "school")
        self.assertEqual(int(copied_folder["student_visible"]), 1)
        self.assertEqual(copied_child["scope_level"], "school")
        self.assertEqual(int(copied_child["student_visible"]), 1)

        # 2. 移动私有文件夹到全校公开目录 -> 整棵子树对齐为 school + student_visible=1
        asyncio.run(node_ops.move_material_node(priv_folder, node_ops.MaterialMoveRequest(target_parent_id=public_dst), TEACHER))
        self.assertEqual(_row(self.conn, priv_folder)["scope_level"], "school")
        self.assertEqual(int(_row(self.conn, priv_folder)["student_visible"]), 1)
        self.assertEqual(_row(self.conn, priv_file)["scope_level"], "school")
        self.assertEqual(int(_row(self.conn, priv_file)["student_visible"]), 1)

        # 3. 从公开目录移回根目录 -> 整棵子树默认重置为 private + student_visible=0
        asyncio.run(node_ops.move_material_node(priv_folder, node_ops.MaterialMoveRequest(target_parent_id=None), TEACHER))
        moved_root = _row(self.conn, priv_folder)
        moved_file = _row(self.conn, priv_file)
        self.assertIsNone(moved_root["parent_id"])
        self.assertEqual(moved_root["scope_level"], "private")
        self.assertEqual(int(moved_root["student_visible"]), 0)
        self.assertIsNone(moved_root["published_at"])
        self.assertEqual(moved_file["scope_level"], "private")
        self.assertEqual(int(moved_file["student_visible"]), 0)

        # 4. 复制公开目录到根目录 -> 副本默认设为 private + student_visible=0
        copy_to_root = asyncio.run(
            node_ops.copy_material_node(public_dst, node_ops.MaterialCopyRequest(target_parent_id=None), TEACHER)
        )
        root_copy_id = int(copy_to_root["material"]["id"])
        root_copy = _row(self.conn, root_copy_id)
        self.assertIsNone(root_copy["parent_id"])
        self.assertEqual(root_copy["scope_level"], "private")
        self.assertEqual(int(root_copy["student_visible"]), 0)
        self.assertIsNone(root_copy["published_at"])

    def test_batch_transfer_dedupes_descendants_and_is_atomic_on_binding_conflict(self):
        f1 = self._create_folder("408临考必背考点")
        f1_note = self._create_file("操作系统", parent_id=f1, content="# OS")
        f2 = self._create_folder("政治临考必背考点")
        f2_note = self._create_file("马原", parent_id=f2, content="# MY")
        dst = self._create_folder("我的考试")
        self.conn.execute("UPDATE course_materials SET scope_level='department', student_visible=1 WHERE id=?", (dst,))
        self.conn.commit()

        # 绑定 f2 后尝试批量移动 [f1, f2]：必须整体 409 回滚，f1 也不得被移动
        self.conn.execute(
            "INSERT INTO course_material_assignments (material_id, class_offering_id, assigned_by_teacher_id) VALUES (?, 50, 1)",
            (f2,),
        )
        self.conn.commit()
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(
                node_ops.batch_transfer_materials(
                    node_ops.MaterialBatchTransferRequest(action="move", material_ids=[f1, f2], target_parent_id=dst),
                    TEACHER,
                )
            )
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertIsNone(_row(self.conn, f1)["parent_id"])

        # 批量复制（含父文件夹和内部文件重复勾选）成功且不重复复制子文件
        batch_copy = asyncio.run(
            node_ops.batch_transfer_materials(
                node_ops.MaterialBatchTransferRequest(action="copy", material_ids=[f1, f1_note, f2], target_parent_id=dst),
                TEACHER,
            )
        )
        self.assertEqual(batch_copy["transferred_count"], 2)
        children_of_dst = self.conn.execute(
            "SELECT name, scope_level, student_visible FROM course_materials WHERE parent_id = ? ORDER BY name",
            (dst,),
        ).fetchall()
        self.assertEqual([row["name"] for row in children_of_dst], ["408临考必背考点", "政治临考必背考点"])
        self.assertTrue(all(row["scope_level"] == "department" and int(row["student_visible"]) == 1 for row in children_of_dst))

        # 解绑 f2 后批量移动 [f1, f1_note, f2] 到新目标目录，两棵子树完整迁移
        dst2 = self._create_folder("备考归档")
        asyncio.run(node_ops.unbind_material_classrooms(node_ops.MaterialUnbindClassroomsRequest(material_ids=[f2]), TEACHER))
        batch_move = asyncio.run(
            node_ops.batch_transfer_materials(
                node_ops.MaterialBatchTransferRequest(action="move", material_ids=[f1, f1_note, f2], target_parent_id=dst2),
                TEACHER,
            )
        )
        self.assertEqual(batch_move["transferred_count"], 2)
        self.assertEqual(_row(self.conn, f1)["material_path"], "备考归档/408临考必背考点")
        self.assertEqual(_row(self.conn, f1_note)["material_path"], "备考归档/408临考必背考点/操作系统.md")
        self.assertEqual(_row(self.conn, f2)["material_path"], "备考归档/政治临考必背考点")
        self.assertEqual(_row(self.conn, f2_note)["material_path"], "备考归档/政治临考必背考点/马原.md")

    def test_copy_shared_readonly_folder_into_own_library(self):
        other_teacher = {"id": 2, "role": "teacher", "name": "T2"}
        shared_folder = self._create_folder("共享题库", user=other_teacher)
        self._create_file("真题", parent_id=shared_folder, content="# 真题", user=other_teacher)
        self.conn.execute(
            "UPDATE course_materials SET scope_level = 'public', student_visible = 1 WHERE root_id = ?",
            (shared_folder,),
        )
        self.conn.commit()

        preflight = asyncio.run(
            node_ops.material_transfer_preflight(
                node_ops.MaterialTransferPreflightRequest(material_ids=[shared_folder], action="move"), TEACHER
            )
        )
        self.assertFalse(preflight["can_move_all"])
        self.assertTrue(preflight["can_copy_all"])

        copied = asyncio.run(
            node_ops.copy_material_node(shared_folder, node_ops.MaterialCopyRequest(target_parent_id=None), TEACHER)
        )
        new_id = int(copied["material"]["id"])
        new_row = _row(self.conn, new_id)
        self.assertEqual(int(new_row["teacher_id"]), 1)
        self.assertEqual(new_row["scope_level"], "private")
        self.assertEqual(int(new_row["student_visible"]), 0)

    def _mark_git_folder(self, folder_id: int):
        row = _row(self.conn, folder_id)
        path = str(row["material_path"])
        root_id = int(row["root_id"])
        now = "2026-12-17T00:00:00"
        self.conn.execute("UPDATE course_materials SET git_repo_status = 'repository' WHERE id = ?", (folder_id,))
        self.conn.execute(
            """
            INSERT INTO course_materials
                (teacher_id, parent_id, root_id, material_path, name, node_type, created_at, updated_at)
            VALUES (1, ?, ?, ?, '.git', 'folder', ?, ?)
            """,
            (folder_id, root_id, f"{path}/.git", now, now),
        )
        self.conn.commit()

    def test_git_nesting_blocked_for_direct_and_indirect_move_and_copy(self):
        repo_a = self._create_folder("仓库A")
        self._mark_git_folder(repo_a)
        repo_b = self._create_folder("仓库B")
        self._mark_git_folder(repo_b)
        repo_b_sub = self._create_folder("子章节", parent_id=repo_b)

        outer_non_git = self._create_folder("我的考试")
        nested_repo = self._create_folder("嵌套仓库C", parent_id=outer_non_git)
        self._mark_git_folder(nested_repo)

        plain_notes = self._create_folder("普通笔记")
        self._create_file("讲义", parent_id=plain_notes, content="# 讲义")

        # 1. preflight 识别 Git 仓库及含嵌套 Git 仓库的外层非 Git 目录
        pf_repo = asyncio.run(
            node_ops.material_transfer_preflight(
                node_ops.MaterialTransferPreflightRequest(material_ids=[repo_a], action="move"), TEACHER
            )
        )
        self.assertTrue(pf_repo["any_contains_git_repository"])
        pf_outer = asyncio.run(
            node_ops.material_transfer_preflight(
                node_ops.MaterialTransferPreflightRequest(material_ids=[outer_non_git], action="move"), TEACHER
            )
        )
        self.assertTrue(pf_outer["any_contains_git_repository"])
        self.assertIn("嵌套仓库C", pf_outer["git_repo_names"])
        pf_plain = asyncio.run(
            node_ops.material_transfer_preflight(
                node_ops.MaterialTransferPreflightRequest(material_ids=[plain_notes], action="move"), TEACHER
            )
        )
        self.assertFalse(pf_plain["any_contains_git_repository"])

        # 2. folder-options 精确标记根 Git 仓库、嵌套 Git 仓库与 Git 目录内部子文件夹
        opts = asyncio.run(node_ops.list_material_folder_options(exclude_subtree_of=None, user=TEACHER))
        by_id = {int(f["id"]): f for f in opts["folders"]}
        self.assertTrue(by_id[repo_b]["is_git_repository"])
        self.assertTrue(by_id[repo_b]["inside_git_repository"])
        self.assertFalse(by_id[repo_b_sub]["is_git_repository"])
        self.assertTrue(by_id[repo_b_sub]["inside_git_repository"])
        self.assertEqual(by_id[repo_b_sub]["enclosing_git_repo_id"], repo_b)
        self.assertFalse(by_id[outer_non_git]["is_git_repository"])
        self.assertFalse(by_id[outer_non_git]["inside_git_repository"])
        self.assertTrue(by_id[nested_repo]["is_git_repository"])
        self.assertTrue(by_id[nested_repo]["inside_git_repository"])

        # 3. 禁止 Git 仓库移入/复制到另一个 Git 仓库及其子目录
        for target_id in (repo_b, repo_b_sub, nested_repo):
            with self.assertRaises(HTTPException) as mv_ctx:
                asyncio.run(node_ops.move_material_node(repo_a, node_ops.MaterialMoveRequest(target_parent_id=target_id), TEACHER))
            self.assertEqual(mv_ctx.exception.status_code, 409)
            self.assertIn("Git 仓库", str(mv_ctx.exception.detail))

            with self.assertRaises(HTTPException) as cp_ctx:
                asyncio.run(node_ops.copy_material_node(repo_a, node_ops.MaterialCopyRequest(target_parent_id=target_id), TEACHER))
            self.assertEqual(cp_ctx.exception.status_code, 409)

        # 4. 禁止含嵌套 Git 仓库的普通文件夹移入/复制到另一个 Git 仓库
        with self.assertRaises(HTTPException) as indirect_ctx:
            asyncio.run(node_ops.move_material_node(outer_non_git, node_ops.MaterialMoveRequest(target_parent_id=repo_b), TEACHER))
        self.assertEqual(indirect_ctx.exception.status_code, 409)
        self.assertIn("嵌套仓库C", str(indirect_ctx.exception.detail))

        # 5. 批量移动含 Git 仓库到另一 Git 仓库必须原子拦截（普通目录也不得被部分移动）
        with self.assertRaises(HTTPException) as batch_ctx:
            asyncio.run(
                node_ops.batch_transfer_materials(
                    node_ops.MaterialBatchTransferRequest(action="move", material_ids=[plain_notes, repo_a], target_parent_id=repo_b),
                    TEACHER,
                )
            )
        self.assertEqual(batch_ctx.exception.status_code, 409)
        self.assertIsNone(_row(self.conn, plain_notes)["parent_id"])

        # 6. 非 Git 目录允许移动到 Git 目录下，并返回目标 Git 仓库信息
        moved_plain = asyncio.run(
            node_ops.move_material_node(plain_notes, node_ops.MaterialMoveRequest(target_parent_id=repo_b_sub), TEACHER)
        )
        self.assertEqual(moved_plain["status"], "success")
        self.assertEqual(moved_plain["target_git_repository"]["id"], repo_b)
        self.assertEqual(_row(self.conn, plain_notes)["material_path"], "仓库B/子章节/普通笔记")

        # 7. Git 目录允许移动到非 Git 目录下
        moved_repo = asyncio.run(
            node_ops.move_material_node(repo_a, node_ops.MaterialMoveRequest(target_parent_id=outer_non_git), TEACHER)
        )
        self.assertEqual(moved_repo["status"], "success")
        self.assertIsNone(moved_repo["target_git_repository"])
        self.assertEqual(_row(self.conn, repo_a)["material_path"], "我的考试/仓库A")


if __name__ == "__main__":
    unittest.main()
