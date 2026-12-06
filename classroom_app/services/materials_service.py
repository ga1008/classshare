import mimetypes

from datetime import datetime
from pathlib import PurePosixPath
from typing import Iterable

from fastapi import HTTPException

from .file_preview_service import (
    TEXT_PREVIEW_TYPES,
    TEXTUAL_BASENAME_HINTS,
    TEXTUAL_EXTENSIONS,
    TEXTUAL_MIME_PREFIXES,
    TEXTUAL_MIME_TYPES,
    is_editable_preview_type as _is_editable_preview_type,
    is_preview_supported as _is_preview_supported,
    is_text_preview_type as _is_text_preview_type,
)
from .resource_access_service import (
    TeacherLibraryAccess,
    can_read_scoped_resource,
    ensure_classroom_access as ensure_scoped_classroom_access,
    is_super_admin_teacher,
)


LEARNING_DOCUMENT_NAME = "readme.md"

MATERIAL_TYPE_REGISTRY = {
    "md": {
        "mime_type": "text/markdown",
        "preview_type": "markdown",
        "type_label": "Markdown",
        "ai_capability": "markdown",
    },
    "markdown": {
        "mime_type": "text/markdown",
        "preview_type": "markdown",
        "type_label": "Markdown",
        "ai_capability": "markdown",
    },
    "pdf": {
        "mime_type": "application/pdf",
        "preview_type": "pdf",
        "type_label": "PDF",
        "ai_capability": "document",
    },
    "doc": {
        "mime_type": "application/msword",
        "preview_type": "document",
        "type_label": "Word",
        "ai_capability": "document",
    },
    "docx": {
        "mime_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "preview_type": "document",
        "type_label": "Word",
        "ai_capability": "document",
    },
    "xls": {
        "mime_type": "application/vnd.ms-excel",
        "preview_type": "spreadsheet",
        "type_label": "Excel",
        "ai_capability": "spreadsheet",
    },
    "xlsx": {
        "mime_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "preview_type": "spreadsheet",
        "type_label": "Excel",
        "ai_capability": "spreadsheet",
    },
    "ppt": {
        "mime_type": "application/vnd.ms-powerpoint",
        "preview_type": "presentation",
        "type_label": "PPT",
        "ai_capability": "presentation",
    },
    "pptx": {
        "mime_type": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "preview_type": "presentation",
        "type_label": "PPT",
        "ai_capability": "presentation",
    },
    "txt": {
        "mime_type": "text/plain",
        "preview_type": "text",
        "type_label": "文本",
        "ai_capability": "text",
    },
    "png": {
        "mime_type": "image/png",
        "preview_type": "image",
        "type_label": "图片",
        "ai_capability": "image",
    },
    "jpg": {
        "mime_type": "image/jpeg",
        "preview_type": "image",
        "type_label": "图片",
        "ai_capability": "image",
    },
    "jpeg": {
        "mime_type": "image/jpeg",
        "preview_type": "image",
        "type_label": "图片",
        "ai_capability": "image",
    },
    "gif": {
        "mime_type": "image/gif",
        "preview_type": "image",
        "type_label": "图片",
        "ai_capability": "image",
    },
    "svg": {
        "mime_type": "image/svg+xml",
        "preview_type": "image",
        "type_label": "图片",
        "ai_capability": "image",
    },
    "webp": {"mime_type": "image/webp", "preview_type": "image", "type_label": "图片", "ai_capability": "image"},
    "bmp": {"mime_type": "image/bmp", "preview_type": "image", "type_label": "图片", "ai_capability": "image"},
    "avif": {"mime_type": "image/avif", "preview_type": "image", "type_label": "图片", "ai_capability": "image"},
    "ico": {"mime_type": "image/x-icon", "preview_type": "image", "type_label": "图片", "ai_capability": "image"},
    "tif": {"mime_type": "image/tiff", "preview_type": "image", "type_label": "图片", "ai_capability": "image"},
    "tiff": {"mime_type": "image/tiff", "preview_type": "image", "type_label": "图片", "ai_capability": "image"},
}

IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "svg", "webp", "bmp", "avif", "ico", "tif", "tiff"}


def is_image_material(row) -> bool:
    """Image by stored preview type or by extension (rows imported before a format was registered)."""
    if str(row["preview_type"] if "preview_type" in row.keys() else "") == "image":
        return True
    ext = str(row["file_ext"] if "file_ext" in row.keys() else "").lower().lstrip(".")
    if not ext:
        name = str(row["name"] if "name" in row.keys() else "")
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return ext in IMAGE_EXTENSIONS


def normalize_material_path(raw_path: str, fallback_name: str = "untitled") -> str:
    normalized = (raw_path or "").replace("\\", "/").strip().strip("/")
    if not normalized:
        normalized = fallback_name

    parts = []
    for part in PurePosixPath(normalized).parts:
        if part in ("", "."):
            continue
        if part == "..":
            raise HTTPException(400, "材料路径不能包含上级目录跳转")
        parts.append(part.strip())

    if not parts:
        raise HTTPException(400, "材料路径不能为空")

    return "/".join(parts)


def is_descendant_path(path_value: str, ancestor_path: str) -> bool:
    return path_value == ancestor_path or path_value.startswith(f"{ancestor_path}/")


def is_git_internal_material_path(path_value: str | None) -> bool:
    parts = [segment for segment in str(path_value or "").split("/") if segment and segment != "."]
    return any(segment == ".git" for segment in parts[1:])


def is_learning_document_name(name: str | None) -> bool:
    return str(name or "").strip().lower() == LEARNING_DOCUMENT_NAME


def is_text_preview_type(preview_type: str | None) -> bool:
    return _is_text_preview_type(preview_type)


def is_preview_supported(preview_type: str | None) -> bool:
    return _is_preview_supported(preview_type)


def is_editable_material(item) -> bool:
    node_type = ""
    preview_type = ""
    if isinstance(item, dict):
        node_type = str(item.get("node_type") or "")
        preview_type = str(item.get("preview_type") or "")
    else:
        try:
            node_type = str(item["node_type"] or "")
            preview_type = str(item["preview_type"] or "")
        except (KeyError, TypeError):
            return False
    return node_type == "file" and _is_editable_preview_type(preview_type)


def _is_textual_material(file_name: str, mime_type: str | None = None) -> bool:
    normalized_name = str(file_name or "").strip()
    lower_name = normalized_name.lower()
    extension = ""
    if "." in normalized_name:
        extension = normalized_name.rsplit(".", 1)[-1].lower()

    normalized_mime = str(mime_type or "").strip().lower()
    if normalized_mime.startswith(TEXTUAL_MIME_PREFIXES) or normalized_mime in TEXTUAL_MIME_TYPES:
        return True
    if extension in TEXTUAL_EXTENSIONS:
        return True
    return lower_name in TEXTUAL_BASENAME_HINTS


def _infer_text_type_label(file_name: str, extension: str) -> str:
    if extension in {"md", "markdown"}:
        return "Markdown"
    if extension == "txt":
        return "文本"
    if extension:
        return extension.upper()

    normalized_name = str(file_name or "").strip()
    return normalized_name or "文本"


def infer_material_profile(file_name: str, content_type: str | None = None) -> dict:
    extension = ""
    if "." in file_name:
        extension = file_name.rsplit(".", 1)[-1].lower()

    profile = MATERIAL_TYPE_REGISTRY.get(extension, {}).copy()
    guessed_mime = content_type or profile.get("mime_type") or mimetypes.guess_type(file_name)[0] or "application/octet-stream"
    if not profile and _is_textual_material(file_name, guessed_mime):
        profile = {
            "mime_type": guessed_mime if guessed_mime != "application/octet-stream" else "text/plain",
            "preview_type": "text",
            "type_label": _infer_text_type_label(file_name, extension),
            "ai_capability": "text",
        }
        guessed_mime = profile["mime_type"]

    return {
        "file_ext": extension,
        "mime_type": guessed_mime,
        "preview_type": profile.get("preview_type", "binary"),
        "type_label": profile.get("type_label", extension.upper() if extension else "文件"),
        "ai_capability": profile.get("ai_capability", "none"),
        "preview_supported": is_preview_supported(profile.get("preview_type")),
        "is_markdown": profile.get("preview_type") == "markdown",
        "is_text": is_text_preview_type(profile.get("preview_type")),
        "editable": profile.get("preview_type") in TEXT_PREVIEW_TYPES,
    }


def serialize_material_row(row, extra: dict | None = None) -> dict:
    item = dict(row)
    preview_type = str(item.get("preview_type") or "")
    item["is_folder"] = item.get("node_type") == "folder"
    item["preview_supported"] = is_preview_supported(preview_type)
    item["can_ai_parse"] = item.get("ai_capability") == "markdown"
    item["can_ai_optimize"] = item.get("node_type") in {"file", "folder"}
    item["can_ai_regenerate"] = item["can_ai_optimize"]
    item["is_markdown"] = preview_type == "markdown"
    item["is_text"] = is_text_preview_type(preview_type)
    item["is_image"] = preview_type == "image"
    item["editable"] = is_editable_material(item)
    item["can_edit_source"] = item["editable"]
    item["path_depth"] = len([segment for segment in str(item.get("material_path", "")).split("/") if segment])
    item["git_repo_status"] = str(item.get("git_repo_status") or "plain")
    item["git_provider"] = str(item.get("git_provider") or "")
    item["git_remote_name"] = str(item.get("git_remote_name") or "")
    item["git_remote_url"] = str(item.get("git_remote_url") or "")
    item["git_remote_host"] = str(item.get("git_remote_host") or "")
    item["git_remote_protocol"] = str(item.get("git_remote_protocol") or "")
    item["git_default_branch"] = str(item.get("git_default_branch") or "")
    item["git_head_branch"] = str(item.get("git_head_branch") or "")
    item["git_detect_error"] = str(item.get("git_detect_error") or "")
    item["git_detected_at"] = str(item.get("git_detected_at") or "")
    item["is_git_repository"] = (
        item.get("node_type") == "folder"
        and int(item.get("id") or 0) == int(item.get("root_id") or 0)
        and item["git_repo_status"] == "repository"
    )
    if extra:
        item.update(extra)
    return item


def _normalize_positive_ids(values: Iterable[int | str | None]) -> list[int]:
    normalized: list[int] = []
    seen: set[int] = set()
    for value in values:
        try:
            parsed = int(value or 0)
        except (TypeError, ValueError):
            continue
        if parsed <= 0 or parsed in seen:
            continue
        seen.add(parsed)
        normalized.append(parsed)
    return normalized


def build_learning_material_brief(row, render_target: dict | None = None) -> dict:
    item = dict(row)
    material_id = int(item.get("id") or 0)
    markdown_viewer_url = f"/materials/view/{material_id}" if material_id > 0 else ""
    render_url = str((render_target or {}).get("render_url") or "")
    shell_url = str((render_target or {}).get("shell_url") or "")
    # 课次/首页绑定材料的"打开"入口：HTML 走全屏渲染壳页（带工具栏/AI 助手），
    # 其余沿用 Markdown 阅读器。
    open_url = shell_url or render_url or markdown_viewer_url
    return {
        "id": material_id,
        "parent_id": int(item["parent_id"]) if item.get("parent_id") is not None else None,
        "root_id": int(item.get("root_id") or 0),
        "name": str(item.get("name") or "").strip(),
        "material_path": str(item.get("material_path") or "").strip(),
        "preview_type": str(item.get("preview_type") or "").strip(),
        "node_type": str(item.get("node_type") or "").strip(),
        "viewer_url": open_url,
        "markdown_viewer_url": markdown_viewer_url,
        "render_url": render_url,
        "shell_url": shell_url,
        "render_kind": str((render_target or {}).get("kind") or ""),
        "is_renderable": bool(render_target),
    }


def is_bindable_learning_material(conn, row) -> bool:
    """判断一个材料节点能否作为课次/首页学习材料绑定。

    支持：Markdown 文档（file），或可渲染的 HTML（单体文件 / 含 html 的文件夹）。
    """
    if is_git_internal_material_path(_row_value_compat(row, "material_path")):
        return False
    node_type = str(_row_value_compat(row, "node_type") or "")
    preview_type = str(_row_value_compat(row, "preview_type") or "")
    if node_type == "file" and preview_type == "markdown":
        return True
    from .material_render_service import resolve_render_target

    return bool(resolve_render_target(conn, row))


def _row_value_compat(row, key, default=None):
    if isinstance(row, dict):
        return row.get(key, default)
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return default


def get_learning_material_brief_map(
    conn,
    material_ids: Iterable[int | str | None],
    *,
    teacher_id: int | None = None,
    markdown_only: bool = False,
    owned_only: bool = False,
    access: TeacherLibraryAccess | None = None,
) -> dict[int, dict]:
    normalized_ids = _normalize_positive_ids(material_ids)
    if not normalized_ids:
        return {}

    placeholders = ",".join("?" for _ in normalized_ids)
    rows = conn.execute(
        f"""
        SELECT *
        FROM course_materials
        WHERE id IN ({placeholders})
        ORDER BY id
        """,
        list(normalized_ids),
    ).fetchall()

    from .material_render_service import resolve_render_targets

    result: dict[int, dict] = {}
    if teacher_id is not None and access is None:
        access = TeacherLibraryAccess(conn, int(teacher_id))
    visible_rows = [
        row for row in rows if not is_git_internal_material_path(row["material_path"])
        and (access is None or int(row["teacher_id"] or 0) == access.teacher_id
             or (not owned_only and access.can_use(row)))
    ]
    targets = resolve_render_targets(conn, visible_rows)
    for row in visible_rows:
        render_target = targets[int(row["id"])]
        # markdown_only 现已升级为"可绑定材料"语义：Markdown 文档或可渲染 HTML。
        if markdown_only:
            is_markdown_file = row["node_type"] == "file" and str(row["preview_type"] or "") == "markdown"
            if not is_markdown_file and not render_target:
                continue
        brief = build_learning_material_brief(row, render_target=render_target)
        result[int(brief["id"])] = brief
    return result


def attach_learning_material_briefs(
    conn,
    items: list[dict],
    *,
    id_field: str = "learning_material_id",
    teacher_id: int | None = None,
    markdown_only: bool = False,
    access: TeacherLibraryAccess | None = None,
) -> list[dict]:
    material_map = get_learning_material_brief_map(
        conn,
        (item.get(id_field) for item in items),
        teacher_id=teacher_id,
        markdown_only=markdown_only,
        access=access,
    )

    for item in items:
        try:
            material_id = int(item.get(id_field) or 0)
        except (TypeError, ValueError):
            material_id = 0
        material = material_map.get(material_id)
        if not material:
            item[id_field] = None
            item["learning_material"] = None
            item["learning_material_name"] = ""
            item["learning_material_path"] = ""
            item["learning_material_parent_id"] = None
            item["learning_material_viewer_url"] = ""
            continue

        item[id_field] = int(material["id"])
        item["learning_material"] = material
        item["learning_material_name"] = material["name"]
        item["learning_material_path"] = material["material_path"]
        item["learning_material_parent_id"] = material["parent_id"]
        item["learning_material_viewer_url"] = material["viewer_url"]
        item["learning_material_render_url"] = material.get("render_url") or ""
        item["learning_material_is_renderable"] = bool(material.get("is_renderable"))

    return items


def attach_home_learning_material_briefs(
    conn,
    items: list[dict],
    *,
    id_field: str = "home_learning_material_id",
    teacher_id: int | None = None,
    markdown_only: bool = True,
) -> list[dict]:
    material_map = get_learning_material_brief_map(
        conn,
        (item.get(id_field) for item in items),
        teacher_id=teacher_id,
        markdown_only=markdown_only,
    )

    for item in items:
        try:
            material_id = int(item.get(id_field) or 0)
        except (TypeError, ValueError):
            material_id = 0
        material = material_map.get(material_id)
        if not material:
            item[id_field] = None
            item["home_learning_material"] = None
            item["home_learning_material_name"] = ""
            item["home_learning_material_path"] = ""
            item["home_learning_material_parent_id"] = None
            item["home_learning_material_viewer_url"] = ""
            item["has_home_learning_material"] = False
            continue

        item[id_field] = int(material["id"])
        item["home_learning_material"] = material
        item["home_learning_material_name"] = material["name"]
        item["home_learning_material_path"] = material["material_path"]
        item["home_learning_material_parent_id"] = material["parent_id"]
        item["home_learning_material_viewer_url"] = material["viewer_url"]
        item["home_learning_material_render_url"] = material.get("render_url") or ""
        item["home_learning_material_is_renderable"] = bool(material.get("is_renderable"))
        item["has_home_learning_material"] = True

    return items


def get_learning_document_map(conn, folder_ids: list[int]) -> dict[int, dict]:
    normalized_ids = [int(folder_id) for folder_id in folder_ids if folder_id]
    if not normalized_ids:
        return {}

    placeholders = ",".join("?" for _ in normalized_ids)
    rows = conn.execute(
        f"""
        SELECT id, parent_id, name, material_path, preview_type, node_type
        FROM course_materials
        WHERE node_type = 'file'
          AND parent_id IN ({placeholders})
          AND LOWER(name) = ?
        ORDER BY parent_id, name COLLATE NOCASE
        """,
        normalized_ids + [LEARNING_DOCUMENT_NAME],
    ).fetchall()

    result: dict[int, dict] = {}
    for row in rows:
        parent_id = row["parent_id"]
        if parent_id is None:
            continue
        result[int(parent_id)] = dict(row)
    return result


def attach_learning_document_metadata(conn, items: list[dict]) -> list[dict]:
    folder_ids = [int(item["id"]) for item in items if item.get("node_type") == "folder" and item.get("id")]
    learning_doc_map = get_learning_document_map(conn, folder_ids)

    for item in items:
        learning_doc = learning_doc_map.get(int(item["id"])) if item.get("node_type") == "folder" and item.get("id") else None
        item["document_readme_id"] = int(learning_doc["id"]) if learning_doc else None
        item["document_readme_name"] = learning_doc["name"] if learning_doc else None
        item["is_learning_document_dir"] = bool(learning_doc)
        item["has_document_view"] = bool(learning_doc)
    return items


def _query_sibling(conn, teacher_id: int, parent_id: int | None, name: str):
    if parent_id is None:
        return conn.execute(
            "SELECT id FROM course_materials WHERE teacher_id = ? AND parent_id IS NULL AND name = ? LIMIT 1",
            (teacher_id, name),
        ).fetchone()

    return conn.execute(
        "SELECT id FROM course_materials WHERE teacher_id = ? AND parent_id = ? AND name = ? LIMIT 1",
        (teacher_id, parent_id, name),
    ).fetchone()


def make_unique_material_name(conn, teacher_id: int, parent_id: int | None, desired_name: str) -> str:
    # Ordinary uploads, generated documents and Agent drafts share one naming
    # namespace. Keep the lock until their caller commits the inserted node.
    conn.execute('UPDATE teachers SET id=id WHERE id=?', (int(teacher_id),))
    candidate = desired_name.strip() or "untitled"
    if not _query_sibling(conn, teacher_id, parent_id, candidate):
        return candidate

    base_name = candidate
    extension = ""
    if "." in candidate and not candidate.startswith("."):
        base_name, extension = candidate.rsplit(".", 1)
        extension = f".{extension}"

    counter = 2
    while True:
        next_name = f"{base_name} ({counter}){extension}"
        if not _query_sibling(conn, teacher_id, parent_id, next_name):
            return next_name
        counter += 1


def ensure_classroom_access(conn, class_offering_id: int, user: dict):
    return ensure_scoped_classroom_access(conn, class_offering_id, user)


def ensure_teacher_material_owner(conn, material_id: int, teacher_id: int):
    row = conn.execute(
        "SELECT * FROM course_materials WHERE id = ?",
        (material_id,),
    ).fetchone()
    if not row or (int(row["teacher_id"]) != int(teacher_id) and not is_super_admin_teacher(conn, teacher_id)):
        raise HTTPException(404, "材料不存在或无权操作")
    if is_git_internal_material_path(row["material_path"]):
        raise HTTPException(404, "材料不存在或无权操作")
    return row


def ensure_teacher_learning_material_owner(conn, material_id: int, teacher_id: int):
    row = ensure_teacher_material_owner(conn, material_id, teacher_id)
    if not is_bindable_learning_material(conn, row):
        raise HTTPException(400, "只能选择已上传的 Markdown 文档，或可渲染的 HTML 材料（单体文件或前端项目目录）")
    return row


def _get_student_offering_ids(conn, student_id: int) -> list[int]:
    from .account_control_service import student_is_ai_controlled
    if student_is_ai_controlled(conn, student_id):
        return []
    rows = conn.execute(
        """
        SELECT o.id
        FROM class_offerings o
        JOIN students s ON (s.class_id = o.class_id OR EXISTS (SELECT 1 FROM class_offering_class_links cocl_m WHERE cocl_m.offering_id = o.id AND cocl_m.class_id = s.class_id))
        WHERE s.id = ?
          AND COALESCE(s.enrollment_status, 'active') = 'active'
        """,
        (student_id,),
    ).fetchall()
    return [int(row["id"]) for row in rows]


def ensure_user_material_access(
    conn, material_id: int, user: dict, *, material_row=None,
    student_offering_ids=None, student_publications=None, restricted_paths=None, student_scope_roots=None,
):
    from .material_publication_service import (
        get_classroom_publication_nodes_for_offerings, get_restricted_material_paths, is_restricted_material,
    )

    material = material_row if material_row is not None and int(material_row["id"]) == int(material_id) else conn.execute(
        "SELECT * FROM course_materials WHERE id = ?",
        (material_id,),
    ).fetchone()
    if not material:
        raise HTTPException(404, "材料不存在")
    if is_git_internal_material_path(material["material_path"]):
        raise HTTPException(404, "材料不存在")

    role = user["role"]
    user_id = int(user["id"])
    if role == "teacher" and (
        int(material["teacher_id"]) == user_id or can_read_scoped_resource(conn, material, user)
    ):
        return material

    if restricted_paths is None:
        restricted_paths = get_restricted_material_paths(conn, [material["root_id"]])
    if is_restricted_material(material, restricted_paths):
        raise HTTPException(403, "无权访问该材料")

    if role not in {"student", "teacher"}:
        if can_read_scoped_resource(conn, material, user):
            return material
        raise HTTPException(403, "Permission denied")

    root_id = int(material["root_id"] or material_id)
    if role == "student":
        offering_ids = student_offering_ids if student_offering_ids is not None else _get_student_offering_ids(conn, user_id)
    else:
        offering_ids = [
            row["id"] for row in conn.execute("SELECT id FROM class_offerings WHERE teacher_id = ?", (user_id,)).fetchall()
        ]
    publications = student_publications if role == "student" and student_publications is not None else (
        get_classroom_publication_nodes_for_offerings(conn, offering_ids, root_id=root_id, restricted_paths=restricted_paths)
    )
    if any(
        int(anchor["root_id"] or 0) == root_id and is_descendant_path(material["material_path"], anchor["material_path"])
        for offering_id in offering_ids
        for anchor in publications.get(int(offering_id), ())
    ):
        return material
    if role == "student":
        root = material if root_id == int(material_id) else None
        if root is None:
            root = student_scope_roots.get(root_id) if student_scope_roots is not None else conn.execute(
                "SELECT * FROM course_materials WHERE id = ?", (root_id,),
            ).fetchone()
        if root is not None and str(_row_value_compat(root, "student_visible", 0)).lower() in {"1", "true"}:
            scope = str(_row_value_compat(root, "scope_level", "") or "")
            if scope in {"public", "school", "college", "department"} and can_read_scoped_resource(conn, root, user):
                from .account_control_service import student_is_ai_controlled
                if scope != "public" or offering_ids or student_is_ai_controlled(conn, user_id) or conn.execute(
                    "SELECT 1 FROM students WHERE id = ? AND COALESCE(enrollment_status, 'active') = 'active'",
                    (user_id,),
                ).fetchone():
                    return material
    raise HTTPException(403, "无权访问该材料")


def get_material_breadcrumbs(conn, material_id: int) -> list[dict]:
    breadcrumbs = []
    current = conn.execute(
        "SELECT id, parent_id, name, node_type, material_path FROM course_materials WHERE id = ?",
        (material_id,),
    ).fetchone()
    while current:
        breadcrumbs.append(
            {
                "id": current["id"],
                "parent_id": current["parent_id"],
                "name": current["name"],
                "node_type": current["node_type"],
                "material_path": current["material_path"],
            }
        )
        if current["parent_id"] is None:
            break
        current = conn.execute(
            "SELECT id, parent_id, name, node_type, material_path FROM course_materials WHERE id = ?",
            (current["parent_id"],),
        ).fetchone()
    breadcrumbs.reverse()
    return breadcrumbs


def get_effective_assignment_nodes(conn, class_offering_id: int, *, publication_nodes=None) -> list[dict]:
    from .material_publication_service import get_classroom_publication_nodes

    rows = get_classroom_publication_nodes(conn, class_offering_id) if publication_nodes is None else publication_nodes
    effective = []
    for row in rows:
        row_dict = dict(row)
        if is_git_internal_material_path(row_dict["material_path"]):
            continue
        if any(
            existing["root_id"] == row_dict["root_id"]
            and is_descendant_path(row_dict["material_path"], existing["material_path"])
            for existing in effective
        ):
            continue
        effective.append(row_dict)
    return effective


def get_learning_material_assignment_anchor(conn, material_row, *, package_read_index=None):
    if not material_row["parent_id"] or (
        material_row["node_type"] == "file" and material_row["preview_type"] == "markdown"
    ):
        return material_row

    # HTML 包成员（main.html / lesson_N.html）锚定到包根：学生打开课次页面时，
    # 页面会相对引用包内其他课次与共享资源目录，必须整包分配给课堂。
    from .html_package_service import find_html_package_root, is_package_entry_candidate_name

    if is_package_entry_candidate_name(material_row["name"]):
        package = (
            find_html_package_root(conn, material_row) if package_read_index is None
            else package_read_index.find_package(material_row)
        )
        if package and int(package.get("root_node_id") or 0) > 0:
            package_root = package_read_index.get_node(package["root_node_id"]) if package_read_index is not None else conn.execute(
                """
                SELECT * FROM course_materials WHERE id = ? LIMIT 1
                """,
                (int(package["root_node_id"]),),
            ).fetchone()
            if package_root:
                return package_root

    return material_row


def sync_classroom_learning_material_assignments(
    conn,
    *,
    class_offering_id: int,
    teacher_id: int,
    material_ids: Iterable[int | str | None],
) -> list[dict]:
    from .material_publication_service import (
        get_restricted_material_paths, is_restricted_material, record_classroom_material_publication,
    )

    owned_offering = conn.execute(
        "SELECT id FROM class_offerings WHERE id = ? AND teacher_id = ? LIMIT 1",
        (class_offering_id, teacher_id),
    ).fetchone()
    if not owned_offering:
        raise HTTPException(404, "课堂不存在或无权操作")

    normalized_ids = _normalize_positive_ids(material_ids)
    if not normalized_ids:
        return []

    material_map = get_learning_material_brief_map(
        conn,
        normalized_ids,
        teacher_id=teacher_id,
        markdown_only=True,
        owned_only=True,
    )
    missing_ids = [material_id for material_id in normalized_ids if material_id not in material_map]
    if missing_ids:
        raise HTTPException(400, "所选课堂文档不存在、无权访问，或不是 Markdown 文档")

    restricted_paths = get_restricted_material_paths(conn, (row["root_id"] for row in material_map.values()))
    inserted_anchors: list[dict] = []
    assigned_anchor_ids = {
        int(row["material_id"])
        for row in conn.execute(
            "SELECT material_id FROM course_material_assignments WHERE class_offering_id = ?",
            (class_offering_id,),
        ).fetchall()
    }
    now = datetime.now().isoformat()

    for material_id in normalized_ids:
        material = material_map[material_id]
        anchor_row = get_learning_material_assignment_anchor(conn, material)
        if is_restricted_material(material, restricted_paths) or is_restricted_material(anchor_row, restricted_paths):
            raise HTTPException(403, "过程材料仅供教师归档")
        anchor = build_learning_material_brief(anchor_row)
        anchor_id = int(anchor["id"] or 0)
        if anchor_id <= 0 or anchor_id in assigned_anchor_ids:
            continue

        record_classroom_material_publication(
            conn, anchor_id, class_offering_id, teacher_id, mode="binding", now=now,
        )
        assigned_anchor_ids.add(anchor_id)
        inserted_anchors.append(anchor)

    return inserted_anchors


def get_nearest_assignment_anchor(
    conn, class_offering_id: int, material_row, *, publication_nodes=None, restricted_paths=None,
) -> dict | None:
    from .material_publication_service import (
        get_classroom_publication_nodes_for_offerings, get_restricted_material_paths, is_restricted_material,
    )

    root_id = material_row["root_id"]
    if restricted_paths is None:
        restricted_paths = get_restricted_material_paths(conn, [root_id])
    if is_git_internal_material_path(material_row["material_path"]) or is_restricted_material(material_row, restricted_paths):
        return None
    if publication_nodes is None:
        publication_nodes = get_classroom_publication_nodes_for_offerings(
            conn, [class_offering_id], root_id=root_id, restricted_paths=restricted_paths,
        ).get(class_offering_id, ())
    return max(
        (
            anchor for anchor in publication_nodes
            if anchor["root_id"] == root_id and is_descendant_path(material_row["material_path"], anchor["material_path"])
        ),
        key=lambda anchor: len(anchor["material_path"]),
        default=None,
    )
