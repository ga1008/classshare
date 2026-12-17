"""Material library move/copy helpers: classroom binding checks, unbinding, permission alignment, and subtree copy."""
from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from fastapi import HTTPException

from ..db.connection import execute_insert_returning_id, get_configured_db_engine
from .material_attributes_service import collect_subtree_rows, subtree_pattern
from .materials_service import (
    is_descendant_path,
    is_git_internal_material_path,
    make_unique_material_name,
    normalize_material_path,
)
from .organization_scope_service import load_teacher_org_scope

_BINDING_TABLES = (
    "course_material_assignments",
    "class_offering_learning_materials",
    "class_offering_sessions",
    "class_offerings",
)

SCOPE_LABELS = {
    "private": "私有",
    "department": "本系部公开",
    "college": "本院级公开",
    "school": "全校公开",
    "classroom": "课堂可见",
    "public": "完全公开",
}


def _safe_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _table_set(conn, names: tuple[str, ...]) -> set[str]:
    placeholders = ",".join("?" for _ in names)
    if get_configured_db_engine() == "postgres":
        rows = conn.execute(
            f"SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' AND table_name IN ({placeholders})",
            names,
        ).fetchall()
        return {str(dict(row).get("table_name") or "") for row in rows}
    rows = conn.execute(
        f"SELECT name FROM sqlite_master WHERE type = 'table' AND name IN ({placeholders})",
        names,
    ).fetchall()
    return {str(dict(row).get("name") or "") for row in rows}


def _course_materials_columns(conn) -> set[str]:
    if get_configured_db_engine() == "postgres":
        rows = conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'course_materials'"
        ).fetchall()
        return {str(dict(row).get("column_name") or "") for row in rows}
    rows = conn.execute("PRAGMA table_info(course_materials)").fetchall()
    return {str(dict(row).get("name") or "") for row in rows}


def _classroom_label(row: dict[str, Any]) -> str:
    course_name = str(row.get("course_name") or "").strip()
    class_name = str(row.get("class_name") or "").strip()
    semester = str(row.get("semester") or "").strip()
    base = " · ".join(part for part in (course_name, class_name) if part) or f"课堂 #{_safe_int(row.get('class_offering_id'))}"
    return f"{base}（{semester}）" if semester else base


def _query_rows_safe(conn, sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
    try:
        return [dict(row) for row in conn.execute(sql, params).fetchall()]
    except sqlite3.OperationalError:
        return []


def inspect_subtree_classroom_bindings(conn, material_row: Any) -> dict[str, Any]:
    """Check whether a material node or any descendant in its subtree is bound to any classroom."""
    material = dict(material_row)
    root_id = _safe_int(material.get("root_id") or material.get("id"))
    path = str(material.get("material_path") or "")
    params = (root_id, path, subtree_pattern(path))
    subtree_sql = (
        "SELECT id FROM course_materials "
        "WHERE root_id = ? AND (material_path = ? OR material_path LIKE ? ESCAPE '!')"
    )
    available = _table_set(conn, _BINDING_TABLES)

    assignments: list[dict[str, Any]] = []
    session_bindings: list[dict[str, Any]] = []
    home_bindings: list[dict[str, Any]] = []

    if "course_material_assignments" in available:
        assignments = _query_rows_safe(
            conn,
            f"""
            SELECT a.id AS reference_id, a.material_id, a.class_offering_id,
                   m.name AS material_name, m.material_path,
                   o.semester, c.name AS course_name, cl.name AS class_name
            FROM course_material_assignments a
            JOIN course_materials m ON m.id = a.material_id
            LEFT JOIN class_offerings o ON o.id = a.class_offering_id
            LEFT JOIN courses c ON c.id = o.course_id
            LEFT JOIN classes cl ON cl.id = o.class_id
            WHERE a.material_id IN ({subtree_sql})
            ORDER BY a.class_offering_id, a.id
            """,
            params,
        )

    has_multi = "class_offering_learning_materials" in available
    if has_multi:
        session_bindings.extend(
            _query_rows_safe(
                conn,
                f"""
                SELECT lm.id AS reference_id, lm.material_id, lm.class_offering_id, lm.session_id,
                       m.name AS material_name, m.material_path,
                       s.order_index, s.title AS session_title,
                       o.semester, c.name AS course_name, cl.name AS class_name
                FROM class_offering_learning_materials lm
                JOIN course_materials m ON m.id = lm.material_id
                LEFT JOIN class_offerings o ON o.id = lm.class_offering_id
                LEFT JOIN class_offering_sessions s ON s.id = lm.session_id
                LEFT JOIN courses c ON c.id = o.course_id
                LEFT JOIN classes cl ON cl.id = o.class_id
                WHERE lm.session_id > 0 AND lm.material_id IN ({subtree_sql})
                ORDER BY lm.class_offering_id, lm.session_id, lm.id
                """,
                params,
            )
        )
        home_bindings.extend(
            _query_rows_safe(
                conn,
                f"""
                SELECT lm.id AS reference_id, lm.material_id, lm.class_offering_id,
                       m.name AS material_name, m.material_path,
                       o.semester, c.name AS course_name, cl.name AS class_name
                FROM class_offering_learning_materials lm
                JOIN course_materials m ON m.id = lm.material_id
                LEFT JOIN class_offerings o ON o.id = lm.class_offering_id
                LEFT JOIN courses c ON c.id = o.course_id
                LEFT JOIN classes cl ON cl.id = o.class_id
                WHERE lm.session_id = 0 AND lm.material_id IN ({subtree_sql})
                ORDER BY lm.class_offering_id, lm.id
                """,
                params,
            )
        )

    if "class_offering_sessions" in available:
        dedupe_clause = (
            """
            AND NOT EXISTS (
                SELECT 1 FROM class_offering_learning_materials lm
                WHERE lm.class_offering_id = s.class_offering_id
                  AND lm.session_id = s.id
                  AND lm.material_id = s.learning_material_id
            )
            """
            if has_multi
            else ""
        )
        session_bindings.extend(
            _query_rows_safe(
                conn,
                f"""
                SELECT s.id AS reference_id, s.learning_material_id AS material_id,
                       s.class_offering_id, s.id AS session_id,
                       m.name AS material_name, m.material_path,
                       s.order_index, s.title AS session_title,
                       o.semester, c.name AS course_name, cl.name AS class_name
                FROM class_offering_sessions s
                JOIN course_materials m ON m.id = s.learning_material_id
                LEFT JOIN class_offerings o ON o.id = s.class_offering_id
                LEFT JOIN courses c ON c.id = o.course_id
                LEFT JOIN classes cl ON cl.id = o.class_id
                WHERE s.learning_material_id IN ({subtree_sql})
                {dedupe_clause}
                ORDER BY s.class_offering_id, s.order_index, s.id
                """,
                params,
            )
        )

    if "class_offerings" in available:
        dedupe_clause = (
            """
            AND NOT EXISTS (
                SELECT 1 FROM class_offering_learning_materials lm
                WHERE lm.class_offering_id = o.id
                  AND lm.session_id = 0
                  AND lm.material_id = o.home_learning_material_id
            )
            """
            if has_multi
            else ""
        )
        home_bindings.extend(
            _query_rows_safe(
                conn,
                f"""
                SELECT o.id AS reference_id, o.home_learning_material_id AS material_id,
                       o.id AS class_offering_id,
                       m.name AS material_name, m.material_path,
                       o.semester, c.name AS course_name, cl.name AS class_name
                FROM class_offerings o
                JOIN course_materials m ON m.id = o.home_learning_material_id
                LEFT JOIN courses c ON c.id = o.course_id
                LEFT JOIN classes cl ON cl.id = o.class_id
                WHERE o.home_learning_material_id IN ({subtree_sql})
                {dedupe_clause}
                ORDER BY o.id
                """,
                params,
            )
        )

    classrooms_by_id: dict[int, dict[str, Any]] = {}
    bound_nodes: dict[int, dict[str, Any]] = {}

    def _record(row: dict[str, Any], kind: str) -> None:
        offering_id = _safe_int(row.get("class_offering_id"))
        node_id = _safe_int(row.get("material_id"))
        entry = classrooms_by_id.setdefault(
            offering_id,
            {
                "class_offering_id": offering_id,
                "label": _classroom_label(row),
                "course_name": str(row.get("course_name") or ""),
                "class_name": str(row.get("class_name") or ""),
                "semester": str(row.get("semester") or ""),
                "binding_types": [],
            },
        )
        if kind not in entry["binding_types"]:
            entry["binding_types"].append(kind)
        if node_id and node_id not in bound_nodes:
            bound_nodes[node_id] = {
                "id": node_id,
                "name": str(row.get("material_name") or ""),
                "material_path": str(row.get("material_path") or ""),
            }

    for row in assignments:
        _record(row, "课堂分配")
    for row in session_bindings:
        _record(row, "课次绑定")
    for row in home_bindings:
        _record(row, "首页绑定")

    total_bindings = len(assignments) + len(session_bindings) + len(home_bindings)
    classrooms = list(classrooms_by_id.values())
    return {
        "has_bindings": total_bindings > 0,
        "total_binding_count": total_bindings,
        "assignment_count": len(assignments),
        "session_binding_count": len(session_bindings),
        "home_binding_count": len(home_bindings),
        "classroom_count": len(classrooms),
        "classrooms": classrooms,
        "bound_nodes": list(bound_nodes.values()),
    }


def format_classroom_binding_block_message(material_name: str, report: dict[str, Any]) -> str:
    classrooms = report.get("classrooms") or []
    labels = [str(item.get("label") or "").strip() for item in classrooms[:3] if item.get("label")]
    suffix = f"等 {len(classrooms)} 个课堂" if len(classrooms) > 3 else ""
    classroom_desc = "、".join(labels) + suffix if labels else f"{report.get('classroom_count') or 1} 个课堂"
    return (
        f"《{material_name}》或其内部文件已绑定课堂（{classroom_desc}），"
        "请先解除课堂绑定后再移动，否则只能复制。"
    )


def unbind_subtree_classroom_bindings(conn, material_row: Any, *, now_text: str | None = None) -> dict[str, int]:
    """Unbind all classroom assignments and learning bindings for a material subtree."""
    material = dict(material_row)
    root_id = _safe_int(material.get("root_id") or material.get("id"))
    path = str(material.get("material_path") or "")
    params = (root_id, path, subtree_pattern(path))
    subtree_sql = (
        "SELECT id FROM course_materials "
        "WHERE root_id = ? AND (material_path = ? OR material_path LIKE ? ESCAPE '!')"
    )
    available = _table_set(conn, _BINDING_TABLES)
    now = now_text or datetime.now().isoformat()

    assignment_removed = 0
    learning_removed = 0
    session_updated = 0
    home_updated = 0

    if "course_material_assignments" in available:
        cursor = conn.execute(
            f"DELETE FROM course_material_assignments WHERE material_id IN ({subtree_sql})",
            params,
        )
        assignment_removed = max(0, int(cursor.rowcount or 0))

    has_multi = "class_offering_learning_materials" in available
    if has_multi:
        cursor = conn.execute(
            f"DELETE FROM class_offering_learning_materials WHERE material_id IN ({subtree_sql})",
            params,
        )
        learning_removed = max(0, int(cursor.rowcount or 0))

    if "class_offering_sessions" in available:
        if has_multi:
            cursor = conn.execute(
                f"""
                UPDATE class_offering_sessions
                SET learning_material_id = (
                        SELECT lm.material_id
                        FROM class_offering_learning_materials lm
                        JOIN course_materials remaining ON remaining.id = lm.material_id
                        WHERE lm.class_offering_id = class_offering_sessions.class_offering_id
                          AND lm.session_id = class_offering_sessions.id
                        ORDER BY lm.sort_order, lm.id
                        LIMIT 1
                    ),
                    updated_at = ?
                WHERE learning_material_id IN ({subtree_sql})
                """,
                (now, *params),
            )
        else:
            cursor = conn.execute(
                f"UPDATE class_offering_sessions SET learning_material_id = NULL, updated_at = ? WHERE learning_material_id IN ({subtree_sql})",
                (now, *params),
            )
        session_updated = max(0, int(cursor.rowcount or 0))

    if "class_offerings" in available:
        if has_multi:
            cursor = conn.execute(
                f"""
                UPDATE class_offerings
                SET home_learning_material_id = (
                    SELECT lm.material_id
                    FROM class_offering_learning_materials lm
                    JOIN course_materials remaining ON remaining.id = lm.material_id
                    WHERE lm.class_offering_id = class_offerings.id
                      AND lm.session_id = 0
                    ORDER BY lm.sort_order, lm.id
                    LIMIT 1
                )
                WHERE home_learning_material_id IN ({subtree_sql})
                """,
                params,
            )
        else:
            cursor = conn.execute(
                f"UPDATE class_offerings SET home_learning_material_id = NULL WHERE home_learning_material_id IN ({subtree_sql})",
                params,
            )
        home_updated = max(0, int(cursor.rowcount or 0))

    return {
        "assignment_removed": assignment_removed,
        "learning_binding_removed": learning_removed,
        "session_pointer_updated": session_updated,
        "home_pointer_updated": home_updated,
    }


def resolve_destination_permissions(
    conn,
    *,
    target_parent: Any | None,
    owner_teacher_id: int,
    now_text: str,
) -> dict[str, Any]:
    """Resolve authoritative permissions for a moved/copied subtree at its destination.

    - Inside a folder: align strictly with the destination outermost root folder.
    - At library root: default to private (scope_level='private', student_visible=0, published_at=None).
    """
    if target_parent is not None:
        target_dict = dict(target_parent)
        dest_root_id = _safe_int(target_dict.get("root_id") or target_dict.get("id"))
        dest_root_row = conn.execute(
            "SELECT * FROM course_materials WHERE id = ?",
            (dest_root_id,),
        ).fetchone()
        dest_root = dict(dest_root_row) if dest_root_row else target_dict
        scope_level = str(dest_root.get("scope_level") or "private").strip().lower() or "private"
        student_visible = 1 if dest_root.get("student_visible") else 0
        published_at = None if scope_level == "private" else (dest_root.get("published_at") or now_text)
        return {
            "scope_level": scope_level,
            "student_visible": student_visible,
            "school_code": dest_root.get("school_code") or "",
            "school_name": dest_root.get("school_name") or "",
            "college": dest_root.get("college") or "",
            "department": dest_root.get("department") or "",
            "owner_role": str(dest_root.get("owner_role") or "teacher"),
            "owner_user_pk": _safe_int(dest_root.get("owner_user_pk") or dest_root.get("teacher_id") or owner_teacher_id),
            "published_at": published_at,
        }

    owner_scope = load_teacher_org_scope(conn, int(owner_teacher_id))
    return {
        "scope_level": "private",
        "student_visible": 0,
        "school_code": owner_scope.get("school_code") or "",
        "school_name": owner_scope.get("school_name") or "",
        "college": owner_scope.get("college") or "",
        "department": owner_scope.get("department") or "",
        "owner_role": "teacher",
        "owner_user_pk": int(owner_teacher_id),
        "published_at": None,
    }


def apply_subtree_permissions(
    conn,
    *,
    subtree_ids: list[int],
    permissions: dict[str, Any],
) -> None:
    if not subtree_ids:
        return
    cols = _course_materials_columns(conn)
    set_clauses: list[str] = []
    values: list[Any] = []
    for col in (
        "scope_level",
        "student_visible",
        "school_code",
        "school_name",
        "college",
        "department",
        "owner_role",
        "owner_user_pk",
        "published_at",
    ):
        if col in cols:
            set_clauses.append(f"{col} = ?")
            values.append(permissions.get(col))
    if not set_clauses:
        return
    placeholders = ",".join("?" for _ in subtree_ids)
    conn.execute(
        f"UPDATE course_materials SET {', '.join(set_clauses)} WHERE id IN ({placeholders})",
        [*values, *subtree_ids],
    )


def _folder_has_direct_git_dir(conn, folder_row: dict[str, Any]) -> bool:
    """Return True if folder_row directly contains a `.git` entry or is marked as a Git repository."""
    if str(folder_row.get("node_type") or "") != "folder":
        return False
    folder_path = str(folder_row.get("material_path") or "").strip("/")
    if not folder_path or is_git_internal_material_path(folder_path):
        return False
    if str(folder_row.get("git_repo_status") or "") == "repository":
        return True
    tree_root_id = _safe_int(folder_row.get("root_id") or folder_row.get("id"))
    git_path = f"{folder_path}/.git"
    hit = conn.execute(
        """
        SELECT 1
        FROM course_materials
        WHERE root_id = ?
          AND (material_path = ? OR material_path LIKE ? ESCAPE '!')
        LIMIT 1
        """,
        (tree_root_id, git_path, subtree_pattern(git_path)),
    ).fetchone()
    return hit is not None


def _git_repo_brief(folder_row: dict[str, Any]) -> dict[str, Any]:
    remote_url = str(folder_row.get("git_remote_url") or "").strip()
    branch = str(folder_row.get("git_default_branch") or folder_row.get("git_head_branch") or "").strip()
    return {
        "id": _safe_int(folder_row.get("id")),
        "name": str(folder_row.get("name") or ""),
        "material_path": str(folder_row.get("material_path") or ""),
        "root_id": _safe_int(folder_row.get("root_id") or folder_row.get("id")),
        "git_remote_url": remote_url,
        "git_default_branch": branch,
        "can_commit_push": bool(remote_url and branch),
    }


def find_enclosing_git_repository(conn, folder_row: Any) -> dict[str, Any] | None:
    """Return the Git repository brief if folder_row itself or any ancestor folder is a Git repository."""
    if folder_row is None:
        return None
    current = dict(folder_row)
    seen: set[int] = set()
    while current:
        cid = _safe_int(current.get("id"))
        if cid <= 0 or cid in seen:
            break
        seen.add(cid)
        if _folder_has_direct_git_dir(conn, current):
            return _git_repo_brief(current)
        parent_id = current.get("parent_id")
        if parent_id is None:
            break
        parent_row = conn.execute(
            "SELECT * FROM course_materials WHERE id = ?",
            (int(parent_id),),
        ).fetchone()
        if not parent_row:
            break
        current = dict(parent_row)
    return None


def find_subtree_git_repositories(conn, material_row: Any) -> list[dict[str, Any]]:
    """Return all Git repository folders equal to or nested inside material_row's subtree (shallowest first)."""
    if material_row is None:
        return []
    material = dict(material_row)
    if str(material.get("node_type") or "") != "folder":
        return []
    path = str(material.get("material_path") or "").strip("/")
    if not path or is_git_internal_material_path(path):
        return []
    tree_root_id = _safe_int(material.get("root_id") or material.get("id"))
    subtree_rows = [
        dict(row)
        for row in conn.execute(
            """
            SELECT *
            FROM course_materials
            WHERE root_id = ?
              AND (material_path = ? OR material_path LIKE ? ESCAPE '!')
            ORDER BY LENGTH(material_path), id
            """,
            (tree_root_id, path, subtree_pattern(path)),
        ).fetchall()
    ]
    folders_by_path: dict[str, dict[str, Any]] = {}
    repo_paths: set[str] = set()
    for row in subtree_rows:
        row_path = str(row.get("material_path") or "").strip("/")
        if not row_path:
            continue
        if row.get("node_type") == "folder" and not is_git_internal_material_path(row_path):
            folders_by_path[row_path] = row
            if str(row.get("git_repo_status") or "") == "repository":
                repo_paths.add(row_path)
        parts = row_path.split("/")
        if ".git" in parts:
            git_idx = parts.index(".git")
            if git_idx > 0:
                repo_paths.add("/".join(parts[:git_idx]))

    repos: list[dict[str, Any]] = []
    for repo_path in sorted(repo_paths, key=lambda item: (item.count("/"), len(item), item)):
        folder = folders_by_path.get(repo_path)
        if folder:
            repos.append(_git_repo_brief(folder))
    return repos


def ensure_no_nested_git_repository(
    conn,
    *,
    source_material: Any,
    target_parent: Any | None,
    action: str = "move",
) -> dict[str, Any] | None:
    """Reject moving/copying any Git repository (or folder containing one) into another Git repository.

    Returns the enclosing target Git repository brief when a non-Git item is transferred into a Git repo,
    otherwise returns None.
    """
    if target_parent is None:
        return None
    target_repo = find_enclosing_git_repository(conn, target_parent)
    if target_repo is None:
        return None
    source_dict = dict(source_material)
    source_repos = find_subtree_git_repositories(conn, source_dict)
    if source_repos:
        verb = "移动" if str(action or "move").strip().lower() == "move" else "复制"
        first_repo = source_repos[0]
        if int(first_repo["id"]) == _safe_int(source_dict.get("id")):
            raise HTTPException(
                409,
                f"《{source_dict.get('name') or ''}》是 Git 仓库目录，不允许{verb}到另一个 Git 仓库《{target_repo['name']}》下，否则会导致同步出错。",
            )
        raise HTTPException(
            409,
            f"《{source_dict.get('name') or ''}》内部包含 Git 仓库《{first_repo['name']}》，不允许{verb}到 Git 仓库《{target_repo['name']}》下，否则会导致同步出错。",
        )
    return target_repo


def deduplicate_selected_subtrees(materials: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop descendants when an ancestor folder is already in the selected batch."""
    ordered = sorted(
        materials,
        key=lambda row: (len(str(row.get("material_path") or "").split("/")), _safe_int(row.get("id"))),
    )
    kept: list[dict[str, Any]] = []
    for candidate in ordered:
        c_root = _safe_int(candidate.get("root_id") or candidate.get("id"))
        c_path = str(candidate.get("material_path") or "")
        covered = False
        for existing in kept:
            if existing.get("node_type") != "folder":
                continue
            if _safe_int(existing.get("root_id") or existing.get("id")) != c_root:
                continue
            e_path = str(existing.get("material_path") or "")
            if c_path == e_path or is_descendant_path(c_path, e_path):
                covered = True
                break
        if not covered:
            kept.append(candidate)
    return kept


def copy_material_subtree(
    conn,
    *,
    source_material: Any,
    target_parent: Any | None,
    dest_owner_id: int,
    now_text: str | None = None,
) -> dict[str, Any]:
    """Deep-copy a file or folder subtree intact into target_parent (or root), aligning destination permissions."""
    source_material = dict(source_material)
    target_parent = dict(target_parent) if target_parent is not None else None
    if is_git_internal_material_path(source_material.get("material_path")):
        raise HTTPException(400, "不能复制 Git 内部内容")

    target_parent_id = _safe_int(target_parent["id"]) if target_parent is not None else None
    if target_parent is not None:
        if target_parent.get("node_type") != "folder":
            raise HTTPException(400, "只能复制到文件夹中")
        if is_git_internal_material_path(target_parent.get("material_path")):
            raise HTTPException(400, "不能复制到 Git 内部目录")
        if source_material.get("node_type") == "folder":
            if _safe_int(target_parent["id"]) == _safe_int(source_material["id"]):
                raise HTTPException(400, "不能把文件夹复制到它自己里面")
            if (
                _safe_int(target_parent.get("root_id") or target_parent["id"])
                == _safe_int(source_material.get("root_id") or source_material["id"])
                and is_descendant_path(str(target_parent.get("material_path") or ""), str(source_material.get("material_path") or ""))
            ):
                raise HTTPException(400, "不能把文件夹复制到自己的子目录中")

    now = now_text or datetime.now().isoformat()
    old_path = str(source_material.get("material_path") or "")
    subtree = [dict(row) for row in collect_subtree_rows(conn, source_material, include_internal=True)]
    subtree.sort(key=lambda row: (str(row.get("material_path") or "").count("/"), len(str(row.get("material_path") or "")), _safe_int(row.get("id"))))

    unique_name = make_unique_material_name(
        conn, int(dest_owner_id), target_parent_id, str(source_material.get("name") or "未命名材料")
    )
    renamed = unique_name != str(source_material.get("name") or "")
    base_prefix = str(target_parent.get("material_path") or "") if target_parent is not None else ""
    new_base_path = normalize_material_path(f"{base_prefix}/{unique_name}" if base_prefix else unique_name)
    permissions = resolve_destination_permissions(
        conn,
        target_parent=target_parent,
        owner_teacher_id=int(dest_owner_id),
        now_text=now,
    )

    cols = _course_materials_columns(conn)
    insert_cols = [
        "teacher_id",
        "parent_id",
        "root_id",
        "material_path",
        "name",
        "node_type",
        "mime_type",
        "preview_type",
        "ai_capability",
        "file_ext",
        "file_hash",
        "file_size",
        "created_at",
        "updated_at",
    ]
    optional_copy_cols = ("summary",)
    for col in optional_copy_cols:
        if col in cols:
            insert_cols.append(col)
    for col in (
        "owner_role",
        "owner_user_pk",
        "scope_level",
        "student_visible",
        "school_code",
        "school_name",
        "college",
        "department",
        "published_at",
    ):
        if col in cols:
            insert_cols.append(col)

    placeholders = ",".join("?" for _ in insert_cols)
    insert_sql = f"INSERT INTO course_materials ({', '.join(insert_cols)}) VALUES ({placeholders})"

    id_map: dict[int, int] = {}
    new_root_id = _safe_int(target_parent.get("root_id") or target_parent["id"]) if target_parent is not None else None
    new_top_id: int | None = None
    source_top_id = _safe_int(source_material["id"])

    for row in subtree:
        old_id = _safe_int(row["id"])
        is_top = old_id == source_top_id
        row_path = str(row.get("material_path") or "")
        suffix = row_path[len(old_path):] if row_path.startswith(old_path) else ""
        next_path = f"{new_base_path}{suffix}"
        next_name = unique_name if is_top else str(row.get("name") or "")
        next_parent_id = target_parent_id if is_top else id_map.get(_safe_int(row.get("parent_id")))
        if not is_top and next_parent_id is None:
            # Guard against corrupt parent links: attach under new_top_id so no orphan node can be created.
            next_parent_id = new_top_id

        row_values: dict[str, Any] = {
            "teacher_id": int(dest_owner_id),
            "parent_id": next_parent_id,
            "root_id": new_root_id,
            "material_path": next_path,
            "name": next_name,
            "node_type": str(row.get("node_type") or "file"),
            "mime_type": row.get("mime_type") or "",
            "preview_type": str(row.get("preview_type") or "binary"),
            "ai_capability": str(row.get("ai_capability") or "none"),
            "file_ext": str(row.get("file_ext") or ""),
            "file_hash": row.get("file_hash"),
            "file_size": _safe_int(row.get("file_size")),
            "created_at": now,
            "updated_at": now,
            "summary": row.get("summary") or "",
            **permissions,
        }
        inserted_id = execute_insert_returning_id(
            conn,
            insert_sql,
            tuple(row_values[c] for c in insert_cols),
        )
        id_map[old_id] = inserted_id
        if is_top:
            new_top_id = inserted_id
            if new_root_id is None:
                new_root_id = inserted_id
                conn.execute("UPDATE course_materials SET root_id = ? WHERE id = ?", (new_root_id, inserted_id))

    assert new_top_id is not None and new_root_id is not None
    return {
        "new_id": new_top_id,
        "new_root_id": new_root_id,
        "unique_name": unique_name,
        "renamed": renamed,
        "copied_count": len(subtree),
    }
