"""材料库节点管理：新建文件夹 / 新建 Markdown 文档 / 移动 / 文件夹选项 / AI 续写材料。"""

from .common import *
from .generation_helpers import *
from .final_material_helpers import *
from ...services.material_tree_service import (
    lock_material_trees, ensure_plain_tree_operation, touch_material_nodes, check_material_revision, related_active_packs,
)
from ...services.materials_git_service import (
    attach_git_repository_metadata,
    refresh_subtree_git_metadata,
)
from ...services.material_transfer_service import (
    SCOPE_LABELS,
    apply_subtree_permissions,
    copy_material_subtree,
    deduplicate_selected_subtrees,
    ensure_no_nested_git_repository,
    find_subtree_git_repositories,
    format_classroom_binding_block_message,
    inspect_subtree_classroom_bindings,
    resolve_destination_permissions,
    unbind_subtree_classroom_bindings,
)


router = APIRouter()

MATERIAL_NODE_NAME_MAX_LEN = 120


class MaterialFolderCreateRequest(BaseModel):
    class_offering_id: int | None = None
    name: str = ""
    parent_id: int | None = None


class MaterialFileCreateRequest(BaseModel):
    name: str = ""
    parent_id: int | None = None
    content: str = ""


class MaterialMoveRequest(BaseModel):
    class_offering_id: int | None = None
    target_parent_id: int | None = None
    expected_updated_at: str | None = None
    expected_target_updated_at: str | None = None


class MaterialCopyRequest(BaseModel):
    target_parent_id: int | None = None
    expected_target_updated_at: str | None = None


class MaterialTransferPreflightRequest(BaseModel):
    material_ids: list[int]
    action: str = "move"


class MaterialUnbindClassroomsRequest(BaseModel):
    material_ids: list[int]


class MaterialBatchTransferRequest(BaseModel):
    action: str = "move"
    material_ids: list[int]
    target_parent_id: int | None = None
    expected_updated_at_map: dict[str, str] | None = None
    expected_target_updated_at: str | None = None


class MaterialAiExpandRequest(BaseModel):
    parent_id: int
    prompt: str = ""


def _normalize_node_name(raw_name: str, *, fallback: str = "") -> str:
    name = str(raw_name or "").strip()[:MATERIAL_NODE_NAME_MAX_LEN]
    if not name and fallback:
        name = fallback
    if not name:
        raise HTTPException(400, "请填写名称")
    normalized = normalize_material_path(name, fallback_name=name)
    if "/" in normalized or normalized in {"", ".", ".git"}:
        raise HTTPException(400, "名称不能包含 / 等路径字符，也不能叫 .git")
    return normalized


def _resolve_create_base(conn, parent_id: int | None, teacher_id: int):
    """Return (base_parent_row_or_None, base_prefix, inherited_root_id, inherited_scope)."""
    locked = lock_material_trees(conn, teacher_id=teacher_id, material_ids=(parent_id,))
    if parent_id is None:
        return None, "", None, "private"
    base_parent = locked[parent_id]
    if base_parent["node_type"] != "folder":
        raise HTTPException(400, "只能在文件夹中新建")
    if is_git_internal_material_path(base_parent["material_path"]):
        raise HTTPException(400, "不能在 Git 内部目录中新建")
    ensure_plain_tree_operation(conn, base_parent, action='create')
    inherited_scope = str(base_parent["scope_level"] or "private").strip().lower() or "private"
    return base_parent, str(base_parent["material_path"]), int(base_parent["root_id"]), inherited_scope


@router.post("/api/materials/folders", response_class=JSONResponse)
async def create_material_folder(
    payload: MaterialFolderCreateRequest,
    user: dict = Depends(get_current_teacher),
):
    name = _normalize_node_name(payload.name)
    with get_db_connection() as conn:
        if payload.class_offering_id:
            from .library import _check_destination
            _check_destination(conn, payload.class_offering_id, user, payload.parent_id, lock=True)
        base_parent, base_prefix, inherited_root_id, inherited_scope = _resolve_create_base(
            conn, payload.parent_id, user["id"]
        )
        owner_user = {**user, 'id': int(base_parent['teacher_id']) if base_parent else int(user['id'])}
        unique_name = make_unique_material_name(
            conn, owner_user['id'], int(base_parent["id"]) if base_parent else None, name
        )
        material_path = normalize_material_path(f"{base_prefix}/{unique_name}" if base_prefix else unique_name)
        owner_scope = load_teacher_org_scope(conn, owner_user['id'])
        now = datetime.now().isoformat()
        folder_id, actual_root_id = _insert_material_folder_row(
            conn,
            user=owner_user,
            name=unique_name,
            material_path=material_path,
            parent_id=int(base_parent["id"]) if base_parent else None,
            inherited_root_id=inherited_root_id,
            owner_scope=owner_scope,
            now=now,
            scope_level="classroom" if payload.class_offering_id and not base_parent else inherited_scope,
        )
        if payload.class_offering_id and not base_parent:
            from ...services.material_publication_service import record_classroom_material_publication
            record_classroom_material_publication(conn, folder_id, payload.class_offering_id, user["id"], now=now)
        refresh_root_git_metadata(conn, int(actual_root_id))
        touch_material_nodes(conn, (inherited_root_id, payload.parent_id), now)
        conn.commit()
        item = _fetch_material_response_item(conn, folder_id, user)
    return {
        "status": "success",
        "message": f"文件夹《{unique_name}》已创建",
        "material": item,
    }


@router.post("/api/materials/files", response_class=JSONResponse)
async def create_material_markdown_file(
    payload: MaterialFileCreateRequest,
    user: dict = Depends(get_current_teacher),
):
    name = _normalize_node_name(payload.name)
    if not name.lower().endswith((".md", ".markdown")):
        name = f"{name}.md"
    content = str(payload.content or "")
    if not content.strip():
        title = name.rsplit(".", 1)[0]
        content = f"# {title}\n\n"
    try:
        payload_bytes = content.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise HTTPException(400, '文档内容包含无效字符。') from exc
    file_hash = hashlib.sha256(payload_bytes).hexdigest()

    with get_db_connection() as conn:
        base_parent, base_prefix, inherited_root_id, inherited_scope = _resolve_create_base(
            conn, payload.parent_id, user["id"]
        )
        await _write_material_file(file_hash, payload_bytes)
        owner_user = {**user, 'id': int(base_parent['teacher_id']) if base_parent else int(user['id'])}
        unique_name = make_unique_material_name(
            conn, owner_user['id'], int(base_parent["id"]) if base_parent else None, name
        )
        material_path = normalize_material_path(f"{base_prefix}/{unique_name}" if base_prefix else unique_name)
        owner_scope = load_teacher_org_scope(conn, owner_user['id'])
        now = datetime.now().isoformat()
        file_profile = infer_material_profile(unique_name, "text/markdown")
        file_id = _insert_material_file_row(
            conn,
            user=owner_user,
            name=unique_name,
            material_path=material_path,
            parent_id=int(base_parent["id"]) if base_parent else None,
            root_id=inherited_root_id,
            file_profile=file_profile,
            file_hash=file_hash,
            file_size=len(payload_bytes),
            owner_scope=owner_scope,
            now=now,
            scope_level=inherited_scope,
        )
        actual_root_id = inherited_root_id or file_id
        refresh_root_git_metadata(conn, int(actual_root_id))
        touch_material_nodes(conn, (inherited_root_id, payload.parent_id), now)
        conn.commit()
        item = _fetch_material_response_item(conn, file_id, user)
    return {
        "status": "success",
        "message": f"文档《{unique_name}》已创建",
        "material": item,
        "viewer_url": f"/materials/view/{file_id}",
    }


def _parse_positive_id_csv(raw: str) -> list[int]:
    ids: list[int] = []
    seen: set[int] = set()
    for part in str(raw or "").split(","):
        text = part.strip()
        if not text:
            continue
        try:
            value = int(text)
        except ValueError:
            continue
        if value > 0 and value not in seen:
            seen.add(value)
            ids.append(value)
    return ids


def _load_postclass_material_ids(conn, teacher_id: int) -> set[int]:
    from ...services.material_transfer_service import _table_set

    available = _table_set(conn, ("material_ai_import_records", "session_material_generation_tasks"))
    ids: set[int] = set()
    if "material_ai_import_records" in available:
        try:
            rows = conn.execute(
                """
                SELECT package_material_id, source_material_id, parsed_material_id
                FROM material_ai_import_records
                WHERE teacher_id = ? AND COALESCE(parse_status, '') = 'completed'
                """,
                (int(teacher_id),),
            ).fetchall()
            for row in rows:
                d = dict(row)
                for col in ("package_material_id", "source_material_id", "parsed_material_id"):
                    val = int(d.get(col) or 0)
                    if val > 0:
                        ids.add(val)
        except Exception:
            pass
    if "session_material_generation_tasks" in available:
        try:
            rows = conn.execute(
                "SELECT generated_material_id FROM session_material_generation_tasks WHERE generated_material_id IS NOT NULL"
            ).fetchall()
            for row in rows:
                val = int(dict(row).get("generated_material_id") or 0)
                if val > 0:
                    ids.add(val)
        except Exception:
            pass
    return ids


@router.get("/api/materials/folder-options", response_class=JSONResponse)
async def list_material_folder_options(
    exclude_subtree_of: int | None = Query(default=None),
    exclude_subtree_ids: str = "",
    root_only: bool = False,
    keyword: str = "",
    library_view: str = "",
    user: dict = Depends(get_current_teacher),
):
    """材料所属教师的全部文件夹（用于“移动到 / 复制到 / 新建位置”筛选选择，仅返回文件夹）。"""
    from ...services.material_transfer_service import _course_materials_columns

    normalized_keyword = " ".join(str(keyword or "").split()).strip().lower()
    normalized_view = _normalize_material_library_view(library_view)
    extra_exclude_ids = _parse_positive_id_csv(exclude_subtree_ids)

    with get_db_connection() as conn:
        excluded_rules: list[tuple[int, int, str]] = []
        owner_teacher_id = int(user["id"])
        if exclude_subtree_of is not None:
            excluded = ensure_teacher_material_owner(conn, int(exclude_subtree_of), user["id"])
            excluded_rules.append((int(excluded["root_id"]), int(excluded["id"]), f"{excluded['material_path']}/"))
            owner_teacher_id = int(excluded["teacher_id"])
        if extra_exclude_ids:
            owners_seen: set[int] = set()
            for mid in extra_exclude_ids[:200]:
                try:
                    mat = ensure_user_material_access(conn, mid, user)
                except HTTPException:
                    continue
                if mat["node_type"] == "folder":
                    excluded_rules.append((int(mat["root_id"]), int(mat["id"]), f"{mat['material_path']}/"))
                owners_seen.add(int(mat["teacher_id"]))
            if exclude_subtree_of is None and len(owners_seen) == 1:
                only_owner = next(iter(owners_seen))
                if only_owner != owner_teacher_id and is_super_admin_teacher(conn, int(user["id"])):
                    owner_teacher_id = only_owner

        cols = _course_materials_columns(conn)
        select_cols = ["id", "parent_id", "root_id", "name", "material_path", "updated_at"]
        for opt_col in (
            "scope_level",
            "git_repo_status",
            "git_remote_url",
            "git_default_branch",
            "git_head_branch",
            "student_visible",
        ):
            if opt_col in cols:
                select_cols.append(opt_col)
        rows = conn.execute(
            f"""
            SELECT {', '.join(select_cols)}
            FROM course_materials
            WHERE teacher_id = ?
              AND node_type = 'folder'
            ORDER BY material_path COLLATE NOCASE
            """,
            (owner_teacher_id,),
        ).fetchall()
        postclass_ids = _load_postclass_material_ids(conn, owner_teacher_id)
        git_marker_rows = conn.execute(
            """
            SELECT parent_id, material_path
            FROM course_materials
            WHERE teacher_id = ?
              AND (name = '.git' OR material_path LIKE '%/.git/%')
            """,
            (owner_teacher_id,),
        ).fetchall()

    row_dicts = [dict(row) for row in rows]
    root_scope_map: dict[int, tuple[str, bool]] = {}
    for item in row_dicts:
        if item.get("parent_id") is None:
            scope = str(item.get("scope_level") or "private").strip().lower() or "private"
            root_scope_map[int(item["id"])] = (scope, bool(item.get("student_visible")))

    git_repo_ids: set[int] = set()
    git_repo_paths: set[str] = set()
    for marker in git_marker_rows:
        md = dict(marker)
        pid = int(md.get("parent_id") or 0)
        if pid > 0 and str(md.get("material_path") or "").endswith("/.git"):
            git_repo_ids.add(pid)
        mpath = str(md.get("material_path") or "").strip("/")
        parts = mpath.split("/")
        if ".git" in parts:
            idx = parts.index(".git")
            if idx > 0:
                git_repo_paths.add("/".join(parts[:idx]))

    git_repo_by_path: dict[str, dict[str, Any]] = {}
    for item in row_dicts:
        row_id = int(item["id"])
        row_path = str(item.get("material_path") or "").strip("/")
        if not row_path or is_git_internal_material_path(row_path):
            continue
        is_repo = (
            str(item.get("git_repo_status") or "") == "repository"
            or row_id in git_repo_ids
            or row_path in git_repo_paths
        )
        if is_repo:
            remote_url = str(item.get("git_remote_url") or "").strip()
            branch = str(item.get("git_default_branch") or item.get("git_head_branch") or "").strip()
            git_repo_by_path[row_path] = {
                "id": row_id,
                "name": str(item.get("name") or ""),
                "can_commit_push": bool(remote_url and branch),
            }

    def _find_enclosing_repo(folder_path: str) -> dict[str, Any] | None:
        parts = [p for p in str(folder_path or "").strip("/").split("/") if p]
        for end in range(len(parts), 0, -1):
            candidate = "/".join(parts[:end])
            found = git_repo_by_path.get(candidate)
            if found is not None:
                return found
        return None

    options = []
    for item in row_dicts:
        row_id = int(item["id"])
        row_root_id = int(item.get("root_id") or row_id)
        row_parent_id = int(item["parent_id"]) if item.get("parent_id") is not None else None
        row_path = str(item.get("material_path") or "")
        row_name = str(item.get("name") or "")
        if is_git_internal_material_path(row_path):
            continue
        if any(
            row_root_id == ex_root and (row_id == ex_id or row_path.startswith(ex_prefix))
            for ex_root, ex_id, ex_prefix in excluded_rules
        ):
            continue
        is_root = row_parent_id is None
        if root_only and not is_root:
            continue
        is_postclass = row_id in postclass_ids or row_root_id in postclass_ids
        if normalized_view == "learning" and is_postclass:
            continue
        if normalized_view == "postclass" and not is_postclass:
            continue
        if normalized_keyword and normalized_keyword not in row_name.lower() and normalized_keyword not in row_path.lower():
            continue
        inherited_scope, inherited_student_visible = root_scope_map.get(
            row_root_id,
            (str(item.get("scope_level") or "private").strip().lower() or "private", bool(item.get("student_visible"))),
        )
        normalized_row_path = row_path.strip("/")
        is_git_repo = normalized_row_path in git_repo_by_path
        enclosing_repo = _find_enclosing_repo(normalized_row_path)
        options.append(
            {
                "id": row_id,
                "parent_id": row_parent_id,
                "root_id": row_root_id,
                "name": row_name,
                "material_path": row_path,
                "depth": row_path.count("/"),
                "is_root": is_root,
                "is_git_repository": is_git_repo,
                "inside_git_repository": enclosing_repo is not None,
                "enclosing_git_repo_id": enclosing_repo["id"] if enclosing_repo else None,
                "enclosing_git_repo_name": enclosing_repo["name"] if enclosing_repo else "",
                "enclosing_git_can_commit_push": bool(enclosing_repo["can_commit_push"]) if enclosing_repo else False,
                "is_postclass": is_postclass,
                "scope_level": inherited_scope,
                "scope_label": SCOPE_LABELS.get(inherited_scope, "私有"),
                "student_visible": inherited_student_visible,
                "updated_at": str(item.get("updated_at") or "legacy"),
            }
        )
    return {"status": "success", "folders": options}


@router.post("/api/materials/transfer-preflight", response_class=JSONResponse)
async def material_transfer_preflight(
    payload: MaterialTransferPreflightRequest,
    user: dict = Depends(get_current_teacher),
):
    """检查所选材料（文件夹/文件）在移动或复制前的权限、课堂绑定及结构限制。"""
    action = str(payload.action or "move").strip().lower()
    if action not in {"move", "copy"}:
        raise HTTPException(400, "不支持的操作类型")
    unique_ids: list[int] = []
    seen: set[int] = set()
    for raw_id in payload.material_ids or []:
        mid = int(raw_id or 0)
        if mid > 0 and mid not in seen:
            seen.add(mid)
            unique_ids.append(mid)
    if not unique_ids:
        raise HTTPException(400, "请先选择要操作的材料")
    if len(unique_ids) > 200:
        raise HTTPException(400, "单次最多同时操作 200 项材料")

    with get_db_connection() as conn:
        is_super = is_super_admin_teacher(conn, int(user["id"]))
        raw_rows: list[dict[str, Any]] = []
        for mid in unique_ids:
            row = ensure_user_material_access(conn, mid, user)
            raw_rows.append(dict(row))

        effective_rows = deduplicate_selected_subtrees(raw_rows)
        effective_ids = {int(row["id"]) for row in effective_rows}
        items_payload: list[dict[str, Any]] = []
        bound_items: list[dict[str, Any]] = []
        bound_classrooms_map: dict[int, dict[str, Any]] = {}
        owner_ids: set[int] = set()
        git_repo_names: list[str] = []
        can_move_all = True
        can_copy_all = True

        for row in raw_rows:
            mid = int(row["id"])
            covered = mid not in effective_ids
            can_manage = int(row["teacher_id"]) == int(user["id"]) or is_super
            scope_level = str(row.get("scope_level") or "private").strip().lower() or "private"
            bindings = inspect_subtree_classroom_bindings(conn, row)
            subtree_git_repos = find_subtree_git_repositories(conn, row)
            is_git_repo = any(int(repo["id"]) == mid for repo in subtree_git_repos)
            contains_git_repo = len(subtree_git_repos) > 0
            packs = related_active_packs(conn, row)
            structural_blocker = "该材料包含已登记的学习文档包，请使用学习文档编辑功能。" if packs else None
            block_reason = ""
            if not can_manage:
                block_reason = "无管理权限（共享材料仅支持复制）"
            elif bindings["has_bindings"]:
                block_reason = format_classroom_binding_block_message(str(row.get("name") or ""), bindings)
            elif structural_blocker:
                block_reason = structural_blocker

            can_move = can_manage and not bindings["has_bindings"] and not structural_blocker
            can_copy = not is_git_internal_material_path(row.get("material_path"))
            if not covered:
                owner_ids.add(int(row["teacher_id"]))
                for repo in subtree_git_repos:
                    rname = str(repo.get("name") or "")
                    if rname and rname not in git_repo_names:
                        git_repo_names.append(rname)
                if not can_move:
                    can_move_all = False
                if not can_copy:
                    can_copy_all = False

            entry = {
                "id": mid,
                "name": str(row.get("name") or ""),
                "node_type": str(row.get("node_type") or "file"),
                "material_path": str(row.get("material_path") or ""),
                "parent_id": int(row["parent_id"]) if row.get("parent_id") is not None else None,
                "root_id": int(row.get("root_id") or mid),
                "teacher_id": int(row["teacher_id"]),
                "updated_at": str(row.get("updated_at") or "legacy"),
                "scope_level": scope_level,
                "scope_label": SCOPE_LABELS.get(scope_level, "私有"),
                "can_manage": can_manage,
                "is_git_repository": is_git_repo,
                "contains_git_repository": contains_git_repo,
                "contained_git_repo_names": [str(repo.get("name") or "") for repo in subtree_git_repos],
                "covered_by_ancestor": covered,
                "classroom_bindings": bindings,
                "structural_blocker": structural_blocker,
                "can_move": can_move,
                "can_copy": can_copy,
                "block_reason": block_reason,
            }
            items_payload.append(entry)
            if not covered and bindings["has_bindings"]:
                bound_items.append(entry)
                for cls in bindings.get("classrooms") or []:
                    cid = int(cls.get("class_offering_id") or 0)
                    existing = bound_classrooms_map.setdefault(
                        cid,
                        {
                            "class_offering_id": cid,
                            "label": cls.get("label") or "",
                            "binding_types": [],
                        },
                    )
                    for bt in cls.get("binding_types") or []:
                        if bt not in existing["binding_types"]:
                            existing["binding_types"].append(bt)

    mixed_owners = len(owner_ids) > 1
    if mixed_owners:
        can_move_all = False

    return {
        "status": "success",
        "action": action,
        "items": items_payload,
        "effective_ids": [int(row["id"]) for row in effective_rows],
        "total_count": len(effective_rows),
        "raw_count": len(raw_rows),
        "can_move_all": can_move_all,
        "can_copy_all": can_copy_all,
        "any_bound_to_classroom": len(bound_items) > 0,
        "bound_item_count": len(bound_items),
        "bound_items": [
            {
                "id": item["id"],
                "name": item["name"],
                "node_type": item["node_type"],
                "classroom_count": item["classroom_bindings"]["classroom_count"],
                "total_binding_count": item["classroom_bindings"]["total_binding_count"],
                "classrooms": item["classroom_bindings"]["classrooms"],
                "bound_nodes": item["classroom_bindings"]["bound_nodes"],
            }
            for item in bound_items
        ],
        "bound_classrooms": list(bound_classrooms_map.values()),
        "any_contains_git_repository": len(git_repo_names) > 0,
        "git_repo_names": git_repo_names,
        "mixed_owners": mixed_owners,
        "owner_teacher_ids": sorted(owner_ids),
    }


@router.post("/api/materials/unbind-classrooms", response_class=JSONResponse)
async def unbind_material_classrooms(
    payload: MaterialUnbindClassroomsRequest,
    user: dict = Depends(get_current_teacher),
):
    """解除所选材料及其内部全部子项的课堂分配与课次/首页绑定（移动前闭环解绑）。"""
    unique_ids: list[int] = []
    seen: set[int] = set()
    for raw_id in payload.material_ids or []:
        mid = int(raw_id or 0)
        if mid > 0 and mid not in seen:
            seen.add(mid)
            unique_ids.append(mid)
    if not unique_ids:
        raise HTTPException(400, "请先选择要解绑的材料")
    if len(unique_ids) > 200:
        raise HTTPException(400, "单次最多同时解绑 200 项材料")

    now_text = datetime.now().isoformat()
    total_assignments = 0
    total_learning = 0
    total_sessions = 0
    total_homes = 0
    with get_db_connection() as conn:
        locked = lock_material_trees(conn, teacher_id=user["id"], material_ids=unique_ids)
        effective_rows = deduplicate_selected_subtrees([dict(locked[mid]) for mid in unique_ids])
        touch_ids: list[int | None] = []
        for row in effective_rows:
            counts = unbind_subtree_classroom_bindings(conn, row, now_text=now_text)
            total_assignments += counts["assignment_removed"]
            total_learning += counts["learning_binding_removed"]
            total_sessions += counts["session_pointer_updated"]
            total_homes += counts["home_pointer_updated"]
            touch_ids.extend([row.get("root_id"), row.get("parent_id"), row.get("id")])
        touch_material_nodes(conn, touch_ids, now_text)
        conn.commit()
        refreshed_revisions: dict[str, str] = {}
        for mid in unique_ids:
            refreshed_row = conn.execute(
                "SELECT updated_at FROM course_materials WHERE id = ?",
                (mid,),
            ).fetchone()
            refreshed_revisions[str(mid)] = str(
                (dict(refreshed_row).get("updated_at") if refreshed_row else None) or "legacy"
            )

    total_unbound = total_assignments + total_learning + total_sessions + total_homes
    return {
        "status": "success",
        "message": f"已解除 {len(effective_rows)} 项材料及内部文件的课堂绑定，现在可以继续移动。",
        "unbound_count": total_unbound,
        "unbound_assignment_count": total_assignments,
        "unbound_learning_binding_count": total_learning,
        "updated_at_map": refreshed_revisions,
    }


@router.post("/api/materials/batch-transfer", response_class=JSONResponse)
async def batch_transfer_materials(
    payload: MaterialBatchTransferRequest,
    user: dict = Depends(get_current_teacher),
):
    """批量移动或复制所选文件夹/文件到目标文件夹或材料库根目录（单事务原子执行，严格对齐权限）。"""
    action = str(payload.action or "move").strip().lower()
    if action not in {"move", "copy"}:
        raise HTTPException(400, "不支持的操作类型")
    unique_ids: list[int] = []
    seen: set[int] = set()
    for raw_id in payload.material_ids or []:
        mid = int(raw_id or 0)
        if mid > 0 and mid not in seen:
            seen.add(mid)
            unique_ids.append(mid)
    if not unique_ids:
        raise HTTPException(400, "请先选择要操作的材料")
    if len(unique_ids) > 200:
        raise HTTPException(400, "单次最多同时操作 200 项材料")

    now_text = datetime.now().isoformat()
    expected_map = payload.expected_updated_at_map or {}
    transferred_items: list[dict[str, Any]] = []
    skipped_unchanged = 0
    renamed_count = 0
    target_git_repo: dict[str, Any] | None = None

    with get_db_connection() as conn:
        if action == "move":
            locked = lock_material_trees(
                conn,
                teacher_id=user["id"],
                material_ids=(*unique_ids, payload.target_parent_id),
            )
            target_parent = dict(locked[int(payload.target_parent_id)]) if payload.target_parent_id is not None else None
            if target_parent is not None:
                if target_parent["node_type"] != "folder":
                    raise HTTPException(400, "只能移动到文件夹中")
                if is_git_internal_material_path(target_parent["material_path"]):
                    raise HTTPException(400, "不能移动到 Git 内部目录")
                ensure_plain_tree_operation(conn, target_parent, action="move")
            check_material_revision(target_parent, payload.expected_target_updated_at, target=True)

            effective_rows = deduplicate_selected_subtrees([dict(locked[mid]) for mid in unique_ids])
            owner_ids = {int(row["teacher_id"]) for row in effective_rows}
            if len(owner_ids) > 1:
                raise HTTPException(400, "不能同时移动属于不同教师的材料。")
            if target_parent is not None and owner_ids and int(target_parent["teacher_id"]) not in owner_ids:
                raise HTTPException(400, "移动不能隐式转移材料所属教师。")

            # 全部前置校验通过后再执行更新，确保事务原子一致。
            for material in effective_rows:
                mid = int(material["id"])
                expected_rev = expected_map.get(str(mid))
                if expected_rev is not None:
                    check_material_revision(material, expected_rev)
                if is_git_internal_material_path(material["material_path"]):
                    raise HTTPException(400, "不能移动 Git 内部内容")
                if target_parent is not None:
                    if int(target_parent["id"]) == mid:
                        raise HTTPException(400, "不能把项目移动到它自己里面")
                    if (
                        int(target_parent["root_id"]) == int(material["root_id"])
                        and is_descendant_path(str(target_parent["material_path"]), str(material["material_path"]))
                    ):
                        raise HTTPException(400, "不能移动到自己的子目录中")
                enclosing = ensure_no_nested_git_repository(
                    conn,
                    source_material=material,
                    target_parent=target_parent,
                    action="move",
                )
                if enclosing is not None:
                    target_git_repo = enclosing
                binding_report = inspect_subtree_classroom_bindings(conn, material)
                if binding_report["has_bindings"]:
                    raise HTTPException(409, format_classroom_binding_block_message(str(material["name"] or ""), binding_report))
                current_parent_id = int(material["parent_id"]) if material["parent_id"] is not None else None
                target_parent_id = int(target_parent["id"]) if target_parent else None
                if current_parent_id != target_parent_id:
                    ensure_plain_tree_operation(conn, material, action="move")

            target_parent_id = int(target_parent["id"]) if target_parent else None
            affected_roots: set[int] = set()
            touch_ids: list[int | None] = [target_parent_id]
            moved_ids: list[int] = []
            for material in effective_rows:
                mid = int(material["id"])
                current_parent_id = int(material["parent_id"]) if material["parent_id"] is not None else None
                if current_parent_id == target_parent_id:
                    skipped_unchanged += 1
                    continue
                old_root_id = int(material["root_id"])
                old_path = str(material["material_path"])
                subtree = [dict(row) for row in _collect_subtree_rows(conn, material)]
                unique_name = make_unique_material_name(
                    conn, int(material["teacher_id"]), target_parent_id, str(material["name"])
                )
                if unique_name != str(material["name"]):
                    renamed_count += 1
                base_prefix = str(target_parent["material_path"]) if target_parent else ""
                new_path = normalize_material_path(f"{base_prefix}/{unique_name}" if base_prefix else unique_name)
                new_root_id = int(target_parent["root_id"]) if target_parent else mid
                dest_permissions = resolve_destination_permissions(
                    conn,
                    target_parent=target_parent,
                    owner_teacher_id=int(material["teacher_id"]),
                    now_text=now_text,
                )
                for row in subtree:
                    row_path = str(row["material_path"] or "")
                    suffix = row_path[len(old_path):] if row_path.startswith(old_path) else ""
                    conn.execute(
                        """
                        UPDATE course_materials
                        SET material_path = ?,
                            root_id = ?,
                            parent_id = CASE WHEN id = ? THEN ? ELSE parent_id END,
                            name = CASE WHEN id = ? THEN ? ELSE name END,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            f"{new_path}{suffix}",
                            new_root_id,
                            mid,
                            target_parent_id,
                            mid,
                            unique_name,
                            now_text,
                            int(row["id"]),
                        ),
                    )
                apply_subtree_permissions(
                    conn,
                    subtree_ids=[int(row["id"]) for row in subtree],
                    permissions=dest_permissions,
                )
                affected_roots.update({old_root_id, new_root_id})
                touch_ids.extend([old_root_id, new_root_id, current_parent_id, mid])
                moved_ids.append(mid)

            for rid in sorted(affected_roots):
                _refresh_tree_git_metadata(conn, rid)
            if moved_ids:
                touch_material_nodes(conn, touch_ids, now_text)
            conn.commit()
            transferred_items = [
                item for item in (_fetch_material_response_item(conn, mid, user) for mid in moved_ids) if item
            ]
        else:
            # Copy mode: source only requires read access; target requires manage permission.
            target_parent = None
            if payload.target_parent_id is not None:
                locked_target = lock_material_trees(conn, teacher_id=user["id"], material_ids=(payload.target_parent_id,))
                target_parent = dict(locked_target[int(payload.target_parent_id)])
                if target_parent["node_type"] != "folder":
                    raise HTTPException(400, "只能复制到文件夹中")
                if is_git_internal_material_path(target_parent["material_path"]):
                    raise HTTPException(400, "不能复制到 Git 内部目录")
                ensure_plain_tree_operation(conn, target_parent, action="create")
                dest_owner_id = int(target_parent["teacher_id"])
            else:
                lock_material_trees(conn, teacher_id=user["id"], material_ids=())
                dest_owner_id = int(user["id"])
            check_material_revision(target_parent, payload.expected_target_updated_at, target=True)

            source_rows = [dict(ensure_user_material_access(conn, mid, user)) for mid in unique_ids]
            effective_rows = deduplicate_selected_subtrees(source_rows)
            for source_row in effective_rows:
                enclosing = ensure_no_nested_git_repository(
                    conn,
                    source_material=source_row,
                    target_parent=target_parent,
                    action="copy",
                )
                if enclosing is not None:
                    target_git_repo = enclosing

            target_parent_id = int(target_parent["id"]) if target_parent else None
            new_ids: list[int] = []
            affected_roots = set()
            for source_row in effective_rows:
                copied = copy_material_subtree(
                    conn,
                    source_material=source_row,
                    target_parent=target_parent,
                    dest_owner_id=dest_owner_id,
                    now_text=now_text,
                )
                if copied["renamed"]:
                    renamed_count += 1
                new_ids.append(copied["new_id"])
                affected_roots.add(copied["new_root_id"])

            for rid in sorted(affected_roots):
                _refresh_tree_git_metadata(conn, rid)
            touch_material_nodes(conn, (*affected_roots, target_parent_id), now_text)
            conn.commit()
            transferred_items = [
                item for item in (_fetch_material_response_item(conn, mid, user) for mid in new_ids) if item
            ]

    target_label = target_parent["name"] if target_parent else "材料库根目录"
    verb = "移动" if action == "move" else "复制"
    transferred_count = len(transferred_items)
    if action == "move" and transferred_count == 0 and skipped_unchanged > 0:
        message = f"所选 {skipped_unchanged} 项材料已在 {target_label}"
    else:
        message = f"已{verb} {transferred_count} 项材料到 {target_label}"
        if skipped_unchanged:
            message += f"（另有 {skipped_unchanged} 项已在目标位置）"
        if renamed_count:
            message += f"，其中 {renamed_count} 项因重名已自动改名"
    return {
        "status": "success",
        "action": action,
        "message": message,
        "transferred_count": transferred_count,
        "skipped_unchanged_count": skipped_unchanged,
        "renamed_count": renamed_count,
        "items": transferred_items,
        "target_git_repository": target_git_repo if transferred_count > 0 else None,
    }


@router.post("/api/materials/{material_id}/copy", response_class=JSONResponse)
async def copy_material_node(
    material_id: int,
    payload: MaterialCopyRequest,
    user: dict = Depends(get_current_teacher),
):
    """复制单个文件夹或文件（含完整子树）到目标文件夹或材料库根目录，并按目标位置对齐权限。"""
    now_text = datetime.now().isoformat()
    with get_db_connection() as conn:
        target_parent = None
        if payload.target_parent_id is not None:
            locked = lock_material_trees(conn, teacher_id=user["id"], material_ids=(payload.target_parent_id,))
            target_parent = dict(locked[int(payload.target_parent_id)])
            if target_parent["node_type"] != "folder":
                raise HTTPException(400, "只能复制到文件夹中")
            if is_git_internal_material_path(target_parent["material_path"]):
                raise HTTPException(400, "不能复制到 Git 内部目录")
            ensure_plain_tree_operation(conn, target_parent, action="create")
            dest_owner_id = int(target_parent["teacher_id"])
        else:
            lock_material_trees(conn, teacher_id=user["id"], material_ids=())
            dest_owner_id = int(user["id"])
        check_material_revision(target_parent, payload.expected_target_updated_at, target=True)

        source_material = dict(ensure_user_material_access(conn, material_id, user))
        target_git_repo = ensure_no_nested_git_repository(
            conn,
            source_material=source_material,
            target_parent=target_parent,
            action="copy",
        )
        copied = copy_material_subtree(
            conn,
            source_material=source_material,
            target_parent=target_parent,
            dest_owner_id=dest_owner_id,
            now_text=now_text,
        )
        _refresh_tree_git_metadata(conn, copied["new_root_id"])
        touch_material_nodes(conn, (copied["new_root_id"], payload.target_parent_id), now_text)
        conn.commit()
        item = _fetch_material_response_item(conn, copied["new_id"], user)

    target_label = target_parent["name"] if target_parent else "材料库根目录"
    message = f"《{source_material['name']}》已复制到 {target_label}"
    if copied["renamed"]:
        message += f"，因重名自动改名为《{copied['unique_name']}》"
    return {
        "status": "success",
        "message": message,
        "material": item,
        "copied_count": copied["copied_count"],
        "renamed": copied["renamed"],
        "target_git_repository": target_git_repo,
    }


@router.post("/api/materials/{material_id}/move", response_class=JSONResponse)
async def move_material_node(
    material_id: int,
    payload: MaterialMoveRequest,
    user: dict = Depends(get_current_teacher),
):
    with get_db_connection() as conn:
        if payload.class_offering_id:
            from .library import _check_destination
            _check_destination(conn, payload.class_offering_id, user, payload.target_parent_id, lock=True)
        locked = lock_material_trees(conn, teacher_id=user['id'], material_ids=(material_id, payload.target_parent_id))
        material = locked[material_id]
        if payload.class_offering_id:
            from ...services.materials_service import get_nearest_assignment_anchor
            if not get_nearest_assignment_anchor(conn, payload.class_offering_id, material):
                raise HTTPException(409, "材料已移出本课堂")
            if dict(material).get("git_repo_status") == "repository" and payload.target_parent_id:
                raise HTTPException(409, "Git 仓库须保留在根目录")
        check_material_revision(material, payload.expected_updated_at)
        if is_git_internal_material_path(material["material_path"]):
            raise HTTPException(400, "不能移动 Git 内部内容")

        target_parent = None
        if payload.target_parent_id is not None:
            target_parent = locked[int(payload.target_parent_id)]
            if int(target_parent['teacher_id']) != int(material['teacher_id']):
                raise HTTPException(400, '移动不能隐式转移材料所属教师。')
            if target_parent["node_type"] != "folder":
                raise HTTPException(400, "只能移动到文件夹中")
            if is_git_internal_material_path(target_parent["material_path"]):
                raise HTTPException(400, "不能移动到 Git 内部目录")
            if int(target_parent["id"]) == int(material["id"]):
                raise HTTPException(400, "不能把项目移动到它自己里面")
            if is_descendant_path(str(target_parent["material_path"]), str(material["material_path"])):
                raise HTTPException(400, "不能移动到自己的子目录中")
            ensure_plain_tree_operation(conn, target_parent, action='move')
        check_material_revision(target_parent, payload.expected_target_updated_at, target=True)

        current_parent_id = int(material["parent_id"]) if material["parent_id"] is not None else None
        target_parent_id = int(target_parent["id"]) if target_parent else None
        target_git_repo = ensure_no_nested_git_repository(
            conn,
            source_material=material,
            target_parent=target_parent,
            action="move",
        )
        if not payload.class_offering_id:
            binding_report = inspect_subtree_classroom_bindings(conn, material)
            if binding_report["has_bindings"]:
                raise HTTPException(409, format_classroom_binding_block_message(str(material["name"] or ""), binding_report))
        if current_parent_id == target_parent_id:
            return {"status": "success", "message": "材料已在目标位置", "unchanged": True}
        ensure_plain_tree_operation(conn, material, action='move')

        old_root_id = int(material["root_id"])
        old_path = str(material["material_path"])
        subtree = [dict(row) for row in _collect_subtree_rows(conn, material)]

        unique_name = make_unique_material_name(
            conn, int(material["teacher_id"]), target_parent_id, str(material["name"])
        )
        renamed = unique_name != str(material["name"])
        base_prefix = str(target_parent["material_path"]) if target_parent else ""
        new_path = normalize_material_path(f"{base_prefix}/{unique_name}" if base_prefix else unique_name)
        new_root_id = int(target_parent["root_id"]) if target_parent else int(material["id"])

        now_text = datetime.now().isoformat()
        # 移入新文件夹后权限严格对齐目标最外层文件夹；移至材料库根目录默认设为私有。
        dest_permissions = (
            resolve_destination_permissions(
                conn,
                target_parent=target_parent,
                owner_teacher_id=int(material["teacher_id"]),
                now_text=now_text,
            )
            if (target_parent is not None or not payload.class_offering_id)
            else None
        )

        for row in subtree:
            row_path = str(row["material_path"] or "")
            suffix = row_path[len(old_path):] if row_path.startswith(old_path) else ""
            conn.execute(
                """
                UPDATE course_materials
                SET material_path = ?,
                    root_id = ?,
                    parent_id = CASE WHEN id = ? THEN ? ELSE parent_id END,
                    name = CASE WHEN id = ? THEN ? ELSE name END,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    f"{new_path}{suffix}",
                    new_root_id,
                    int(material["id"]),
                    target_parent_id,
                    int(material["id"]),
                    unique_name,
                    now_text,
                    int(row["id"]),
                ),
            )
        if dest_permissions is not None:
            apply_subtree_permissions(
                conn,
                subtree_ids=[int(row["id"]) for row in subtree],
                permissions=dest_permissions,
            )

        if payload.class_offering_id and not target_parent:
            from ...services.material_publication_service import record_classroom_material_publication
            record_classroom_material_publication(conn, material_id, payload.class_offering_id, user["id"], now=now_text)
        for root_id in {old_root_id, new_root_id}:
            _refresh_tree_git_metadata(conn, int(root_id))
        touch_material_nodes(conn, (old_root_id, new_root_id, current_parent_id, target_parent_id, material_id), now_text)
        conn.commit()
        item = _fetch_material_response_item(conn, int(material["id"]), user)

    target_label = target_parent["name"] if target_parent else "材料库根目录"
    message = f"《{material['name']}》已移动到 {target_label}"
    if renamed:
        message += f"，因重名自动改名为《{unique_name}》"
    return {
        "status": "success",
        "message": message,
        "material": item,
        "renamed": renamed,
        "target_git_repository": target_git_repo,
    }


def _refresh_tree_git_metadata(conn, tree_root_id: int) -> None:
    """Refresh Git metadata for the tree root and any nested Git repo folders inside it."""
    from ...services.material_transfer_service import _course_materials_columns

    cols = _course_materials_columns(conn)
    if "git_repo_status" not in cols or "git_detected_at" not in cols:
        refresh_root_git_metadata(conn, int(tree_root_id))
        return
    refresh_subtree_git_metadata(conn, int(tree_root_id))


def _serialize_tree_node(row: dict) -> dict[str, Any]:
    item = serialize_material_row(row)
    attach_material_document_kinds([item])
    attach_material_preview_metadata([item])
    return {
        "document_kind": item.get("document_kind"),
        "kind_label": item.get("kind_label"),
        "kind_short": item.get("kind_short"),
        "kind_tone": item.get("kind_tone"),
        "kind_color": item.get("kind_color"),
        "is_git_repository": bool(item.get("is_git_repository")),
        "preview_mode": item.get("preview_mode"),
        "preview_url": item.get("preview_url"),
        "preview_frame_url": item.get("preview_frame_url"),
        "preview_image_url": item.get("preview_image_url"),
        "preview_media_url": item.get("preview_media_url"),
        "preview_content_url": item.get("preview_content_url"),
        "id": int(row["id"]),
        "root_id": int(row["root_id"]) if row.get("root_id") is not None else int(row["id"]),
        "parent_id": int(row["parent_id"]) if row.get("parent_id") is not None else None,
        "name": str(row.get("name") or ""),
        "node_type": str(row.get("node_type") or "file"),
        "preview_type": str(row.get("preview_type") or ""),
        "type_label": str(item.get("type_label") or ""),
        "file_ext": str(row.get("file_ext") or ""),
        "file_size": int(row.get("file_size") or 0),
        "material_path": str(row.get("material_path") or ""),
        "created_at": str(row.get("created_at") or ""),
        "updated_at": str(row.get("updated_at") or ""),
        "preview_supported": bool(item.get("preview_supported")),
        "editable": bool(item.get("editable")),
        "is_markdown": bool(item.get("is_markdown")),
        "is_text": bool(item.get("is_text")),
        "is_image": bool(item.get("is_image")),
        "can_ai_parse": bool(item.get("can_ai_parse")),
        "can_ai_optimize": bool(item.get("can_ai_optimize")),
        "children": [],
    }


@router.get("/api/materials/{material_id}/tree", response_class=JSONResponse)
async def get_material_subtree(
    material_id: int,
    user: dict = Depends(get_current_user),
):
    """材料所属最外层节点的完整目录树（排除 Git 内部内容），供浮窗资源管理器使用。"""
    with get_db_connection() as conn:
        material = ensure_user_material_access(conn, material_id, user)
        root_row = conn.execute(
            "SELECT * FROM course_materials WHERE id = ?",
            (int(material["root_id"]),),
        ).fetchone()
        if not root_row:
            raise HTTPException(404, "材料根节点不存在")
        # A grant to one child is not a grant to its private siblings. Start at
        # that child when the enclosing root itself is not readable.
        try:
            ensure_user_material_access(conn, int(root_row['id']), user, material_row=root_row)
        except HTTPException as exc:
            if exc.status_code not in {403, 404}:
                raise
            root_row = material
        rows = [dict(row) for row in _collect_subtree_rows(conn, root_row, include_internal=False)]
        if user["role"] == "student":
            readable = _student_readable_material_ids(conn, rows, user)
            rows = [row for row in rows if int(row["id"]) in readable]
        else:
            visible_rows = []
            for row in rows:
                try:
                    ensure_user_material_access(conn, int(row['id']), user, material_row=row)
                except HTTPException as exc:
                    if exc.status_code not in {403, 404}:
                        raise
                    continue
                visible_rows.append(row)
            rows = visible_rows
        from ...services.material_transfer_service import _course_materials_columns
        if "git_repo_status" in _course_materials_columns(conn) and "git_detected_at" in _course_materials_columns(conn):
            folder_rows = [row for row in rows if row.get("node_type") == "folder"]
            if folder_rows:
                attach_git_repository_metadata(conn, folder_rows, read_only=True)

    nodes: dict[int, dict[str, Any]] = {}
    for row in rows:
        nodes[int(row["id"])] = _serialize_tree_node(row)

    root_node = nodes.get(int(root_row["id"]))
    if not root_node:
        raise HTTPException(404, "材料根节点不存在")
    for node in nodes.values():
        parent_id = node["parent_id"]
        if node["id"] == root_node["id"] or parent_id is None:
            continue
        parent = nodes.get(parent_id)
        if parent:
            parent["children"].append(node)

    def _sort_children(node: dict[str, Any]):
        node["children"].sort(key=lambda item: (0 if item["node_type"] == "folder" else 1, item["name"].lower()))
        node["child_count"] = len(node["children"])
        for child in node["children"]:
            _sort_children(child)

    _sort_children(root_node)

    # Exclude disconnected descendants of a hidden ancestor from statistics.
    def _visible_ids(node):
        return {node['id']} | {item for child in node['children'] for item in _visible_ids(child)}
    visible_ids = _visible_ids(root_node)
    rows = [row for row in rows if int(row['id']) in visible_ids]

    file_rows = [row for row in rows if row.get("node_type") == "file"]
    stats = {
        "folder_count": sum(1 for row in rows if row.get("node_type") == "folder"),
        "file_count": len(file_rows),
        "total_size": sum(int(row.get("file_size") or 0) for row in file_rows),
        "latest_updated_at": max((str(row.get("updated_at") or "") for row in rows), default=""),
    }
    return {
        "status": "success",
        "tree": root_node,
        "selected_id": int(material["id"]),
        "stats": stats,
    }


def _build_ai_material_expand_system_prompt() -> str:
    return (
        "你是一名深度思考型课程材料续写助手。"
        "教师会给你一个课程材料文件夹的完整目录结构和其中已有材料的内容，"
        "你的任务是根据这些已有材料的体例、深度、编号顺序和相对位置，续写出下一份材料"
        "（例如根据前三次课的材料和目录文档生成第四次课的材料）。"
        "请严格返回 JSON 对象，不要输出 Markdown 代码块，也不要输出任何与材料内容无关的说明、开场白或结尾语。"
        "JSON 必须包含 file_name（含 .md 后缀、遵循同目录已有文件的命名规律）、title、summary、"
        "content_markdown、metadata、outline、keywords、teaching_value、cautions、warnings。"
        "content_markdown 必须是可直接保存为课程材料的完整 Markdown 正文，只包含材料本身。"
        "体例、术语、难度递进要与同文件夹已有材料保持一致，不得编造未提供的事实。"
    )


def _build_ai_material_expand_user_prompt(
    *,
    prompt: str,
    folder_context: dict[str, Any],
    attachment: dict[str, Any],
) -> str:
    return "\n\n".join(
        [
            "请根据下面这个文件夹里的已有材料，续写下一份材料。",
            f"目标文件夹：\n{json.dumps(folder_context, ensure_ascii=False, indent=2)}",
            f"教师补充提示（可选）：\n{prompt.strip() or '无补充提示，请根据已有材料的顺序和目录规划自动判断下一份材料应当是什么。'}",
            f"已有材料上下文来源：{attachment.get('title')}",
            "再次强调：只输出 JSON；content_markdown 只包含材料正文本身，不要任何解释性文字。",
        ]
    )


@router.post("/api/materials/ai-expand", response_class=JSONResponse)
async def ai_expand_material_folder(
    payload: MaterialAiExpandRequest,
    user: dict = Depends(get_current_teacher),
):
    with get_db_connection() as conn:
        folder = dict(ensure_teacher_material_owner(conn, int(payload.parent_id), user["id"]))
        if folder["node_type"] != "folder":
            raise HTTPException(400, "AI 续写只能基于文件夹")
        context_rows = _collect_material_context_rows(conn, folder)
        folder_context = {
            "id": int(folder["id"]),
            "name": folder["name"],
            "material_path": folder["material_path"],
            "item_count": max(0, len(context_rows) - 1),
        }

    attachment = await _build_material_context_attachment(folder, context_rows)
    raw_result = await _call_ai_chat(
        _build_ai_material_expand_system_prompt(),
        _build_ai_material_expand_user_prompt(
            prompt=payload.prompt,
            folder_context=folder_context,
            attachment=attachment,
        ),
        capability="thinking",
        response_format="json",
        file_texts=[{"name": attachment.get("title") or folder["name"], "content": attachment.get("content") or ""}],
        task_type="material_ai_generate",
        task_label="materials:ai-expand",
        timeout=300.0,
    )

    fallback_title = f"{folder['name']}-续写材料"
    parse_result = _build_generic_material_parse_result(
        raw_result=raw_result,
        fallback_title=fallback_title,
        attachments=[attachment],
        ai_used=True,
    )
    markdown_content = build_import_readme(
        result=parse_result,
        original_name=f"{parse_result.metadata.get('title') or fallback_title}.md",
    )
    parse_payload_json = json.dumps(_build_material_ai_parse_payload(parse_result), ensure_ascii=False)

    raw_file_name = ""
    if isinstance(raw_result, dict):
        raw_file_name = str(raw_result.get("file_name") or raw_result.get("filename") or "").strip()
    file_stem = _safe_generated_material_base_name(
        raw_file_name.rsplit(".", 1)[0] if raw_file_name else "",
        fallback=str(parse_result.metadata.get("title") or fallback_title),
    )
    material = await _create_generated_markdown_material(
        user=user,
        parent_id=int(payload.parent_id),
        title=file_stem,
        markdown_content=markdown_content,
        parse_payload_json=parse_payload_json,
        name_prefix="",
    )
    return {
        "status": "success",
        "message": f"AI 已续写生成《{material.get('name')}》",
        "material": material,
        "viewer_url": f"/materials/view/{material['id']}",
    }


__all__ = [name for name in globals() if not name.startswith("__")]
