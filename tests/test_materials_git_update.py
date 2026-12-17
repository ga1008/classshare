"""Real Git pulls with the material publication boundary observed separately."""

import hashlib
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from contextlib import ExitStack, nullcontext
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from classroom_app.services import materials_git_service as service
from classroom_app.services.lessondoc import git_sync


@unittest.skipUnless(shutil.which("git"), "Git is required")
class MaterialRepositoryUpdateTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="materials-git-update-test-")
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        empty_config = self.base / "empty.gitconfig"
        empty_config.write_text("", encoding="utf-8")
        env = {
            key: value for key, value in os.environ.items()
            if not key.startswith("GIT_") and key not in {"GCM_INTERACTIVE"}
        }
        env.update(GIT_CONFIG_GLOBAL=str(empty_config), GIT_CONFIG_NOSYSTEM="1", LC_ALL="C")
        environment = mock.patch.dict(os.environ, env, clear=True)
        environment.start()
        self.addCleanup(environment.stop)

        self.remote = self.base / "remote.git"
        self.author = self.base / "author"
        self.server = self.base / "server"
        self.published = self.base / "published"
        self.git(self.base, "init", "--bare", "--initial-branch=master", str(self.remote))
        self.git(self.base, "clone", str(self.remote), str(self.author))
        self.commit_file(self.author, "lesson.md", "baseline\n", "initial lesson")
        self.git(self.author, "push", "origin", "master")
        self.git(self.base, "clone", str(self.remote), str(self.server))
        self.root = {"id": 17, "teacher_id": 9, "material_path": "python-course"}
        self.detail = {
            "material_id": 17,
            "remote_url": str(self.remote),
            "remote_name": "origin",
            "default_branch": "master",
            "can_update": True,
        }
        self.conn = mock.MagicMock()
        self.conn.execute.return_value.fetchone.return_value = self.root

    def git(self, cwd, *args):
        completed = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        return completed.stdout.strip()

    def commit_file(self, repo, name, content, message):
        (repo / name).write_text(content, encoding="utf-8")
        self.git(repo, "add", "--", name)
        self.git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", "commit", "-m", message)
        return self.git(repo, "rev-parse", "HEAD")

    def push_file(self, name="lesson.md", content="remote lesson\n"):
        head = self.commit_file(self.author, name, content, "remote update")
        self.git(self.author, "push", "origin", "master")
        return head

    def snapshot(self):
        return {
            path.relative_to(self.server).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in self.server.rglob("*") if path.is_file()
        }

    async def update(self, action="update", message=""):
        def export(_conn, _root, workspace):
            shutil.copytree(self.server, workspace)

        def publish(_conn, _root, workspace, **_kwargs):
            shutil.copytree(workspace, self.published)
            return {"inserted": 0, "updated": 1, "deleted": 0, "unchanged": 0}, [], []

        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(service, "get_material_repository_detail", return_value=self.detail))
            stack.enter_context(mock.patch.object(service, "_load_saved_git_credential", return_value=None))
            stack.enter_context(mock.patch.object(service, "_export_repository_workspace", side_effect=export))
            stack.enter_context(mock.patch.object(service, "_fetch_subtree_rows", return_value=[]))
            stack.enter_context(mock.patch.object(service, "refresh_root_git_metadata", return_value={}))
            stack.enter_context(mock.patch.object(service, "sync_repository_learning_bindings", return_value={"unresolved": []}))
            stack.enter_context(mock.patch.object(git_sync, "capture", return_value={}))
            stack.enter_context(mock.patch.object(git_sync, "lock_and_check"))
            self.prepare = stack.enter_context(mock.patch.object(git_sync, "prepare", wraps=git_sync.prepare))
            self.publish = stack.enter_context(mock.patch.object(service, "_sync_workspace_to_repository", side_effect=publish))
            self.run_command = stack.enter_context(mock.patch.object(service, "_run_git_command", wraps=service._run_git_command))
            return await service.execute_material_repository_action(
                lambda: nullcontext(self.conn), 17,
                {"id": 9, "name": "Course Teacher", "email": "teacher@example.test"}, action, message,
            )

    async def test_commit_then_push_are_separate(self):
        self.detail["can_commit_push"] = True
        before = self.git(self.remote, "rev-parse", "master")
        (self.server / "实验.md").write_text("synthetic", encoding="utf-8")
        committed = await self.update("commit", "课堂实验")
        self.assertEqual("success", committed["status"], committed["combined_output"])
        self.assertEqual(before, self.git(self.remote, "rev-parse", "master"))
        self.server = self.published
        self.published = self.base / "after-push"
        pushed = await self.update("push")
        self.assertEqual("success", pushed["status"], pushed["combined_output"])
        self.assertEqual("课堂实验", self.git(self.remote, "log", "-1", "--format=%s"))
        self.assertEqual("synthetic", self.git(self.remote, "show", "master:实验.md"))

    def assert_not_published(self, result, before):
        self.prepare.assert_not_called()
        self.publish.assert_not_called()
        self.conn.commit.assert_not_called()
        self.assertFalse(self.published.exists())
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(result["sync_summary"], {"inserted": 0, "updated": 0, "deleted": 0, "unchanged": 0})
        self.assertEqual(result["readme_candidates"], [])

    async def test_divergent_pull_merges_both_histories_and_overrides_imported_pull_settings(self):
        server_head = self.commit_file(self.server, "server-only.md", "server material\n", "server change")
        remote_head = self.push_file()
        self.git(self.server, "config", "pull.ff", "only")
        self.git(self.server, "config", "pull.rebase", "true")
        result = await self.update()
        self.assertEqual(result["status"], "success", result["combined_output"])
        self.assertEqual(self.git(self.published, "rev-list", "--parents", "-n", "1", "HEAD").split()[1:], [server_head, remote_head])
        self.assertEqual((self.published / "lesson.md").read_text(), "remote lesson\n")
        self.assertEqual((self.published / "server-only.md").read_text(), "server material\n")
        self.assertEqual(self.git(self.published, "status", "--porcelain"), "")
        self.assertEqual(self.git(self.published, "log", "-1", "--format=%cn <%ce>"), "Course Teacher <teacher@example.test>")
        command = service._repository_command_strings({"git_remote_name": "origin", "git_default_branch": "master"})["update"]
        self.assertIn(command, result["combined_output"])
        self.publish.assert_called_once()

    async def test_fast_forward_reaches_remote_without_creating_a_merge_commit(self):
        remote_head = self.push_file()
        result = await self.update()
        self.assertEqual(result["status"], "success", result["combined_output"])
        self.assertEqual(self.git(self.published, "rev-parse", "HEAD"), remote_head)
        self.assertEqual((self.published / "lesson.md").read_text(), "remote lesson\n")

    async def test_merge_conflict_does_not_publish_markers_or_fetched_git_state(self):
        self.commit_file(self.server, "lesson.md", "server lesson\n", "server change")
        self.push_file()
        before = self.snapshot()
        result = await self.update()
        self.assertEqual(result["status"], "failed")
        self.assertIn("CONFLICT", result["combined_output"])
        self.assertIn("合并冲突", result["message"])
        self.assert_not_published(result, before)

    async def test_dirty_tracked_material_is_preserved_when_pull_would_overwrite_it(self):
        self.push_file()
        (self.server / "lesson.md").write_text("unsaved server lesson\n", encoding="utf-8")
        before = self.snapshot()
        result = await self.update()
        self.assertEqual(result["status"], "failed")
        self.assertIn("未提交修改", result["message"])
        self.assert_not_published(result, before)

    async def test_untracked_material_is_preserved_when_remote_adds_the_same_path(self):
        self.push_file("new.md", "remote new lesson\n")
        (self.server / "new.md").write_text("server untracked lesson\n", encoding="utf-8")
        before = self.snapshot()
        result = await self.update()
        self.assertEqual(result["status"], "failed")
        self.assertIn("未提交修改", result["message"])
        self.assert_not_published(result, before)

    async def test_unavailable_remote_does_not_publish_identity_or_git_metadata_changes(self):
        self.git(self.server, "remote", "set-url", "origin", str(self.base / "missing.git"))
        before = self.snapshot()
        result = await self.update()
        self.assertEqual(result["status"], "failed")
        self.assertIn("服务器材料保持不变", result["message"])
        self.assert_not_published(result, before)

    async def test_identity_configuration_failure_stops_before_pull(self):
        (self.server / ".git" / "config.lock").write_text("locked", encoding="utf-8")
        before = self.snapshot()
        result = await self.update()
        self.assertEqual(result["status"], "failed")
        self.assertFalse(any(call.args[0][1] == "pull" for call in self.run_command.call_args_list))
        self.assert_not_published(result, before)

    async def test_authentication_failure_keeps_credential_retry_and_skips_publication(self):
        class RequireAuthentication(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="course-test"')
                self.end_headers()

            def log_message(self, *_args):
                pass

        httpd = HTTPServer(("127.0.0.1", 0), RequireAuthentication)
        worker = threading.Thread(target=httpd.serve_forever, daemon=True)
        worker.start()
        try:
            url = f"http://127.0.0.1:{httpd.server_port}/course.git"
            self.git(self.server, "remote", "set-url", "origin", url)
            self.detail["remote_url"] = url
            before = self.snapshot()
            result = await self.update()
            self.assertEqual(result["status"], "auth_required", result["combined_output"])
            self.assertTrue(result["credential_supported"])
            self.assertFalse(result["credential_saved"])
            self.assert_not_published(result, before)
        finally:
            httpd.shutdown()
            httpd.server_close()
            worker.join(timeout=5)

    async def test_commit_push_auto_generates_commit_message_for_moved_non_git_folder(self):
        self.detail["can_commit_push"] = True
        moved_dir = self.server / "备考资料"
        moved_dir.mkdir(parents=True, exist_ok=True)
        (moved_dir / "考点1.md").write_text("# 考点1\n", encoding="utf-8")
        (moved_dir / "考点2.md").write_text("# 考点2\n", encoding="utf-8")

        result = await self.update("commit_push", "")
        self.assertEqual("success", result["status"], result["combined_output"])
        self.assertTrue(result["commit_message"].startswith("LanShare:"))
        self.assertIn("新增", result["commit_message"])
        self.assertIn("备考资料", result["commit_message"])
        self.assertIn("2 个文件", result["commit_message"])
        self.assertEqual(result["commit_message"], self.git(self.remote, "log", "-1", "--format=%s"))
        self.assertEqual("# 考点1", self.git(self.remote, "show", "master:备考资料/考点1.md"))
        self.assertEqual("# 考点2", self.git(self.remote, "show", "master:备考资料/考点2.md"))

    async def test_nested_git_repository_inside_non_git_folder_isolated_update_and_commit_push(self):
        import sqlite3
        from contextlib import contextmanager
        from fastapi import HTTPException
        from classroom_app.services import file_service

        blob_root = self.base / "blobs"
        blob_root.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        self.addCleanup(conn.close)
        conn.executescript(
            """
            CREATE TABLE teachers (id INTEGER PRIMARY KEY, name TEXT DEFAULT 'T', email TEXT DEFAULT 't@example.test');
            CREATE TABLE teacher_git_credentials (
                id INTEGER PRIMARY KEY AUTOINCREMENT, teacher_id INTEGER, remote_key TEXT, remote_host TEXT,
                remote_url TEXT, provider TEXT, auth_mode TEXT, username TEXT, secret_encrypted TEXT,
                created_at TEXT, updated_at TEXT, last_used_at TEXT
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
                git_repo_status TEXT DEFAULT 'unscanned', git_provider TEXT DEFAULT '',
                git_remote_name TEXT DEFAULT '', git_remote_url TEXT DEFAULT '',
                git_remote_host TEXT DEFAULT '', git_remote_protocol TEXT DEFAULT '',
                git_default_branch TEXT DEFAULT '', git_head_branch TEXT DEFAULT '',
                git_detect_error TEXT DEFAULT '', git_detected_at TEXT DEFAULT '',
                git_last_sync_at TEXT, git_last_sync_status TEXT DEFAULT '',
                git_last_sync_summary TEXT DEFAULT '', git_head_commit TEXT DEFAULT '',
                owner_role TEXT DEFAULT 'teacher', owner_user_pk INTEGER DEFAULT 9,
                scope_level TEXT DEFAULT 'private', student_visible INTEGER NOT NULL DEFAULT 0,
                school_code TEXT DEFAULT 'gx', school_name TEXT DEFAULT 'GX',
                college TEXT DEFAULT 'IT', department TEXT DEFAULT 'SE',
                published_at TEXT, created_at TEXT, updated_at TEXT
            );
            """
        )
        conn.execute("INSERT INTO teachers (id, name, email) VALUES (9, 'Course Teacher', 'teacher@example.test')")

        def fake_write_path(file_hash: str) -> Path:
            return blob_root / file_hash

        def fake_resolve_path(file_hash: str) -> Path | None:
            candidate = blob_root / file_hash
            return candidate if candidate.exists() else None

        @contextmanager
        def conn_factory():
            yield conn

        now = "2026-12-17T00:00:00"
        # 外层非 Git 目录（全校公开 + 学生可见）及一个同级文件
        outer_id = conn.execute(
            """
            INSERT INTO course_materials
                (teacher_id, parent_id, root_id, material_path, name, node_type, scope_level, student_visible, published_at, created_at, updated_at)
            VALUES (9, NULL, 1, '我的考试', '我的考试', 'folder', 'school', 1, ?, ?, ?)
            """,
            (now, now, now),
        ).lastrowid
        conn.execute("UPDATE course_materials SET root_id = ? WHERE id = ?", (outer_id, outer_id))

        sibling_bytes = b"# outer note\n"
        sibling_hash = hashlib.sha256(sibling_bytes).hexdigest()
        (blob_root / sibling_hash).write_bytes(sibling_bytes)
        conn.execute(
            """
            INSERT INTO course_materials
                (teacher_id, parent_id, root_id, material_path, name, node_type, file_hash, file_size, scope_level, student_visible, published_at, created_at, updated_at)
            VALUES (9, ?, ?, '我的考试/外层说明.md', '外层说明.md', 'file', ?, ?, 'school', 1, ?, ?, ?)
            """,
            (outer_id, outer_id, sibling_hash, len(sibling_bytes), now, now, now),
        )

        # 嵌套在非 Git 目录内的 Git 仓库目录（root_id 指向外层 outer_id！）
        nested_repo_id = conn.execute(
            """
            INSERT INTO course_materials
                (teacher_id, parent_id, root_id, material_path, name, node_type, scope_level, student_visible, published_at, created_at, updated_at)
            VALUES (9, ?, ?, '我的考试/408考点', '408考点', 'folder', 'school', 1, ?, ?, ?)
            """,
            (outer_id, outer_id, now, now, now),
        ).lastrowid

        # 将真实克隆仓库 self.server 导入到 我的考试/408考点 下，并放入一个移入的非 Git 子目录
        extra_dir = self.server / "复习笔记"
        extra_dir.mkdir(parents=True, exist_ok=True)
        (extra_dir / "day1.md").write_text("# Day 1\n", encoding="utf-8")

        path_ids = {"": nested_repo_id}
        for p in sorted(self.server.rglob("*"), key=lambda item: (len(item.relative_to(self.server).parts), str(item))):
            rel = p.relative_to(self.server).as_posix()
            parent_rel = "" if p.parent == self.server else p.parent.relative_to(self.server).as_posix()
            parent_id = path_ids[parent_rel]
            mat_path = f"我的考试/408考点/{rel}"
            if p.is_dir():
                cid = conn.execute(
                    """
                    INSERT INTO course_materials
                        (teacher_id, parent_id, root_id, material_path, name, node_type, scope_level, student_visible, published_at, created_at, updated_at)
                    VALUES (9, ?, ?, ?, ?, 'folder', 'school', 1, ?, ?, ?)
                    """,
                    (parent_id, outer_id, mat_path, p.name, now, now, now),
                ).lastrowid
                path_ids[rel] = cid
            else:
                data = p.read_bytes()
                h = hashlib.sha256(data).hexdigest()
                (blob_root / h).write_bytes(data)
                conn.execute(
                    """
                    INSERT INTO course_materials
                        (teacher_id, parent_id, root_id, material_path, name, node_type, file_hash, file_size, scope_level, student_visible, published_at, created_at, updated_at)
                    VALUES (9, ?, ?, ?, ?, 'file', ?, ?, 'school', 1, ?, ?, ?)
                    """,
                    (parent_id, outer_id, mat_path, p.name, h, len(data), now, now, now),
                )
        conn.commit()

        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(service, "global_file_write_path", side_effect=fake_write_path))
            stack.enter_context(mock.patch.object(service, "resolve_global_file_path", side_effect=fake_resolve_path))
            stack.enter_context(mock.patch.object(file_service, "global_file_write_path", side_effect=fake_write_path))
            stack.enter_context(mock.patch.object(file_service, "resolve_global_file_path", side_effect=fake_resolve_path))
            stack.enter_context(mock.patch.object(service, "delete_global_file", new=mock.AsyncMock()))
            stack.enter_context(mock.patch.object(service, "sync_repository_learning_bindings", return_value={"unresolved": []}))
            stack.enter_context(mock.patch.object(git_sync, "capture", return_value={}))
            stack.enter_context(mock.patch.object(git_sync, "lock_and_check"))
            stack.enter_context(mock.patch.object(git_sync, "prepare", return_value={"protected": frozenset()}))
            stack.enter_context(mock.patch.object(git_sync, "apply", return_value=([], [])))
            stack.enter_context(mock.patch("classroom_app.services.session_knowledge_tree_service.upgrade_repository_source_fingerprints", return_value=0))

            # 1. 元数据刷新：外层非 Git 目录不具 Git 属性；嵌套 Git 目录被精确识别
            service.refresh_subtree_git_metadata(conn, outer_id)
            conn.commit()
            with self.assertRaises(HTTPException):
                service.get_material_repository_detail(conn, outer_id, 9)
            nested_detail = service.get_material_repository_detail(conn, nested_repo_id, 9)
            self.assertEqual(nested_detail["material_id"], nested_repo_id)
            self.assertTrue(nested_detail["can_commit_push"])

            # 2. 在嵌套 Git 目录内执行一键提交并推送：自动生成提交说明，仅推送 408考点 内部，不影响外层同级文件
            push_res = await service.execute_material_repository_action(
                conn_factory, nested_repo_id, {"id": 9, "name": "Course Teacher", "email": "teacher@example.test"}, "commit_push", "",
            )
            self.assertEqual(push_res["status"], "success", push_res.get("combined_output"))
            self.assertIn("复习笔记", push_res["commit_message"])
            self.assertEqual("# Day 1", self.git(self.remote, "show", "master:复习笔记/day1.md"))
            # 确认外层同级文件既未推送进仓库，也未从数据库被删除
            remote_files = self.git(self.remote, "ls-tree", "-r", "--name-only", "master").splitlines()
            self.assertNotIn("外层说明.md", remote_files)
            self.assertIsNotNone(conn.execute("SELECT id FROM course_materials WHERE material_path = '我的考试/外层说明.md'").fetchone())

            # 3. 远端新增文件后在嵌套 Git 目录内执行一键更新：新文件写回时 root_id = outer_id 且继承外层全校公开权限
            self.git(self.author, "pull", "--ff-only", "origin", "master")
            self.push_file("remote_added.md", "# remote\n")
            pull_res = await service.execute_material_repository_action(
                conn_factory, nested_repo_id, {"id": 9, "name": "Course Teacher", "email": "teacher@example.test"}, "update", "",
            )
            self.assertEqual(pull_res["status"], "success", pull_res.get("combined_output"))
            pulled_row = conn.execute(
                "SELECT * FROM course_materials WHERE material_path = '我的考试/408考点/remote_added.md'"
            ).fetchone()
            self.assertIsNotNone(pulled_row)
            self.assertEqual(int(pulled_row["root_id"]), outer_id)
            self.assertEqual(int(pulled_row["parent_id"]), nested_repo_id)
            self.assertEqual(pulled_row["scope_level"], "school")
            self.assertEqual(int(pulled_row["student_visible"]), 1)
            # 外层同级文件完好无损
            self.assertIsNotNone(conn.execute("SELECT id FROM course_materials WHERE material_path = '我的考试/外层说明.md'").fetchone())


if __name__ == "__main__":
    unittest.main()
