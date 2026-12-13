from .common import *
from .generation_helpers import *
from .ai_import_helpers import *
from .final_material_helpers import *
from .rewrite_helpers import *
from fastapi import Response
from ...services.html_package_service import apply_package_session_bindings, parse_html_package
from ...config import TEXTBOOK_ATTACHMENT_DIR, TEXTBOOK_ATTACHMENT_LEGACY_DIRS
from ...services.base_resource_modes_service import ensure_teacher_can_view_textbook_attributes
from ...services.document_render_service import DocumentRenderError, document_render_service
from ...services.material_preview_service import supports_document_preview
from ...services.material_render_service import resolve_render_targets
from ...services.material_publication_service import (
    get_classroom_publication_nodes,
    get_classroom_publication_context,
    get_restricted_material_paths,
    is_restricted_material,
    mark_legacy_binding_publications,
)
from ...services.materials_service import is_bindable_learning_material
from ...storage_paths import resolve_migrated_file_path
from ...services.session_material_generation_jobs import create_scheduled_generation_task
from ...db.schema_session_learning_materials import ensure_session_learning_materials_schema
from ...services.session_learning_materials_service import (
    AI_BLURB_GENERATE_LIMIT,
    add_material as add_session_learning_material,
    build_material_entries,
    generate_material_blurb,
    remove_material as remove_session_learning_material,
    set_blurb as set_session_learning_material_blurb,
)


router = APIRouter()


class ClassroomLearningMaterialBindRequest(BaseModel):
    session_id: int = 0
    material_id: int


def _material_entry_type_label(entry: dict) -> str:
    if entry.get("is_renderable") and entry.get("render_kind") == "html":
        return "网页(HTML)"
    if entry.get("preview_type") == "markdown":
        return "Markdown"
    if entry.get("node_type") == "folder":
        return "文件夹"
    return str(entry.get("preview_type") or "文档")


def _build_session_material_patch(conn, class_offering_id: int, session_id: int, teacher_id: int) -> dict:
    """构造与旧 PUT 接口一致的补丁，供前端 applySessionPatch / applyHomeMaterialPatch 复用。"""
    normalized_session_id = int(session_id or 0)
    if normalized_session_id > 0:
        session_row = conn.execute(
            """
            SELECT id, class_offering_id, course_lesson_id, order_index, title, content,
                   section_count, slot_section_count, session_date, weekday, week_index, learning_material_id
            FROM class_offering_sessions
            WHERE id = ? AND class_offering_id = ?
            LIMIT 1
            """,
            (normalized_session_id, class_offering_id),
        ).fetchone()
        if not session_row:
            raise HTTPException(404, "课次不存在")
        session_item = attach_learning_material_briefs(
            conn,
            [dict(session_row)],
            teacher_id=teacher_id,
            markdown_only=True,
        )[0]
        return {"session": session_item}

    home_payload = attach_home_learning_material_briefs(
        conn,
        [{
            "home_learning_material_id": conn.execute(
                "SELECT home_learning_material_id FROM class_offerings WHERE id = ?",
                (class_offering_id,),
            ).fetchone()["home_learning_material_id"]
        }],
        teacher_id=teacher_id,
        markdown_only=True,
    )[0]
    home_material = home_payload.get("home_learning_material")
    return {
        "home_material": home_material,
        "has_home_material": bool(home_material),
        "home_entry": build_timeline_home_entry(home_material, include_placeholder=True),
    }


@router.get("/api/classrooms/{class_offering_id}/learning-materials", response_class=JSONResponse)
async def list_classroom_learning_materials(
    class_offering_id: int,
    session_id: int = Query(default=0),
    generate_blurbs: bool = Query(default=True),
    user: dict = Depends(get_current_user),
):
    with get_db_connection() as conn:
        ensure_classroom_access(conn, class_offering_id, user)
        offering = conn.execute(
            "SELECT teacher_id FROM class_offerings WHERE id = ? LIMIT 1",
            (class_offering_id,),
        ).fetchone()
        if not offering:
            raise HTTPException(404, "课堂不存在")
        teacher_id = int(offering["teacher_id"])
        if session_id < 0 or (session_id > 0 and not conn.execute(
            "SELECT 1 FROM class_offering_sessions WHERE id = ? AND class_offering_id = ?",
            (session_id, class_offering_id),
        ).fetchone()):
            raise HTTPException(404, "课次不存在或不属于当前课堂")
        entries = build_material_entries(
            conn, class_offering_id, session_id, teacher_id=teacher_id,
            persist_legacy=generate_blurbs, user=user,
        )
        can_manage = user["role"] == "teacher" and (
            int(user["id"]) == teacher_id or is_super_admin_teacher(conn, int(user["id"]))
        )
        from ...services.session_learning_materials_service import material_binding_version
        binding_version = material_binding_version(conn, class_offering_id, session_id) if can_manage else None
        if generate_blurbs:
            conn.commit()

    # 懒生成尚未尝试过的一句话简介（快速版 AI，best-effort）。仅处理 status=='idle'，
    # 失败标记为 'failed' 不再每次重试；前端对 failed 用材料路径降级展示。
    pending = [
        entry for entry in entries
        if not entry.get("ai_blurb") and str(entry.get("ai_blurb_status") or "idle") == "idle"
    ][:AI_BLURB_GENERATE_LIMIT]
    if generate_blurbs and pending:
        generated: list[tuple[dict, str]] = []
        for entry in pending:
            blurb = await generate_material_blurb(
                name=entry["name"],
                type_label=_material_entry_type_label(entry),
                material_path=entry["material_path"],
            )
            generated.append((entry, blurb))
        with get_db_connection() as conn:
            for entry, blurb in generated:
                status = "ready" if blurb else "failed"
                set_session_learning_material_blurb(conn, entry["row_id"], blurb, status=status)
                entry["ai_blurb"] = blurb
                entry["ai_blurb_status"] = status
            conn.commit()

    for entry in entries:
        entry["type_label"] = _material_entry_type_label(entry)

    return {"status": "success", "materials": entries, "can_manage": can_manage, "binding_version": binding_version}


@router.post("/api/classrooms/{class_offering_id}/learning-materials", response_class=JSONResponse)
async def add_classroom_learning_material(
    class_offering_id: int,
    payload: ClassroomLearningMaterialBindRequest,
    user: dict = Depends(get_current_teacher),
):
    with get_db_connection() as conn:
        add_session_learning_material(
            conn,
            class_offering_id=class_offering_id,
            session_id=int(payload.session_id or 0),
            material_id=int(payload.material_id),
            teacher_id=int(user["id"]),
        )
        patch = _build_session_material_patch(conn, class_offering_id, int(payload.session_id or 0), int(user["id"]))
        conn.commit()
    return {"status": "success", "message": "材料已添加到列表", **patch}


@router.delete("/api/classrooms/{class_offering_id}/learning-materials", response_class=JSONResponse)
async def remove_classroom_learning_material(
    class_offering_id: int,
    payload: ClassroomLearningMaterialBindRequest,
    user: dict = Depends(get_current_teacher),
):
    with get_db_connection() as conn:
        remove_session_learning_material(
            conn,
            class_offering_id=class_offering_id,
            session_id=int(payload.session_id or 0),
            material_id=int(payload.material_id),
            teacher_id=int(user["id"]),
        )
        patch = _build_session_material_patch(conn, class_offering_id, int(payload.session_id or 0), int(user["id"]))
        conn.commit()
    return {"status": "success", "message": "已解绑该材料", **patch}


class MaterialLearningBindingTarget(BaseModel):
    class_offering_id: int
    session_id: int = 0


class MaterialLearningBindingsUpdateRequest(BaseModel):
    targets: list[MaterialLearningBindingTarget] = []


def _load_material_learning_binding_context(conn, material_id: int, teacher_id: int) -> dict:
    """教师全部课堂 + 课次 + 该材料当前绑定到的目标（session_id=0 表示首页）。

    `class_offering_learning_materials` 是懒建的 runtime 表（只在
    session_learning_materials_service 的公开函数里 ensure）。本函数直接查它，
    在**从未走过那些服务函数的全新环境**里会 `no such table` 报 500，所以这里
    先 ensure 一次（幂等，命中模块级 _SCHEMA_READY 后近乎零开销）。
    """
    ensure_session_learning_materials_schema(conn)
    offering_rows = conn.execute(
        """
        SELECT o.id, o.semester, c.name AS class_name, co.name AS course_name
        FROM class_offerings o
        JOIN classes c ON c.id = o.class_id
        JOIN courses co ON co.id = o.course_id
        WHERE o.teacher_id = ?
        ORDER BY co.name, c.name
        """,
        (teacher_id,),
    ).fetchall()
    offerings = [dict(row) for row in offering_rows]
    offering_ids = [int(row["id"]) for row in offerings]

    sessions_by_offering: dict[int, list[dict]] = {oid: [] for oid in offering_ids}
    if offering_ids:
        placeholders = ",".join("?" for _ in offering_ids)
        session_rows = conn.execute(
            f"""
            SELECT id, class_offering_id, order_index, title
            FROM class_offering_sessions
            WHERE class_offering_id IN ({placeholders})
            ORDER BY class_offering_id, order_index
            """,
            offering_ids,
        ).fetchall()
        for row in session_rows:
            sessions_by_offering[int(row["class_offering_id"])].append(
                {
                    "id": int(row["id"]),
                    "order_index": int(row["order_index"] or 0),
                    "title": str(row["title"] or ""),
                }
            )

    bound_rows = conn.execute(
        """
        SELECT lm.class_offering_id, lm.session_id
        FROM class_offering_learning_materials lm
        JOIN class_offerings o ON o.id = lm.class_offering_id
        WHERE lm.material_id = ? AND o.teacher_id = ?
        """,
        (material_id, teacher_id),
    ).fetchall()
    bound = {(int(row["class_offering_id"]), int(row["session_id"] or 0)) for row in bound_rows}
    # 旧单列镜像也算已绑定（列表表可能尚未回填）
    legacy_home = conn.execute(
        "SELECT id FROM class_offerings WHERE teacher_id = ? AND home_learning_material_id = ?",
        (teacher_id, material_id),
    ).fetchall()
    for row in legacy_home:
        bound.add((int(row["id"]), 0))
    legacy_sessions = conn.execute(
        """
        SELECT s.id, s.class_offering_id
        FROM class_offering_sessions s
        JOIN class_offerings o ON o.id = s.class_offering_id
        WHERE o.teacher_id = ? AND s.learning_material_id = ?
        """,
        (teacher_id, material_id),
    ).fetchall()
    for row in legacy_sessions:
        bound.add((int(row["class_offering_id"]), int(row["id"])))

    for offering in offerings:
        oid = int(offering["id"])
        offering["sessions"] = sessions_by_offering.get(oid, [])
        offering["home_bound"] = (oid, 0) in bound
        offering["bound_session_ids"] = sorted(
            session_id for (offering_id, session_id) in bound if offering_id == oid and session_id > 0
        )
    return {"offerings": offerings, "bound_targets": sorted(bound)}


@router.get("/api/materials/{material_id}/learning-bindings", response_class=JSONResponse)
async def get_material_learning_bindings(
    material_id: int,
    user: dict = Depends(get_current_teacher),
):
    with get_db_connection() as conn:
        material = ensure_teacher_material_owner(conn, material_id, user["id"])
        bindable = is_bindable_learning_material(conn, material)
        context = _load_material_learning_binding_context(conn, material_id, int(user["id"]))
    return {
        "status": "success",
        "material": {"id": int(material["id"]), "name": material["name"]},
        "bindable": bindable,
        "offerings": context["offerings"],
    }


@router.put("/api/materials/{material_id}/learning-bindings", response_class=JSONResponse)
async def update_material_learning_bindings(
    material_id: int,
    payload: MaterialLearningBindingsUpdateRequest,
    user: dict = Depends(get_current_teacher),
):
    with get_db_connection() as conn:
        ensure_teacher_learning_material_owner(conn, material_id, user["id"])
        context = _load_material_learning_binding_context(conn, material_id, int(user["id"]))
        allowed_offering_ids = {int(item["id"]) for item in context["offerings"]}
        allowed_session_ids = {
            (int(item["id"]), int(session["id"]))
            for item in context["offerings"]
            for session in item["sessions"]
        }

        desired: set[tuple[int, int]] = set()
        for target in payload.targets:
            offering_id = int(target.class_offering_id)
            session_id = int(target.session_id or 0)
            if offering_id not in allowed_offering_ids:
                raise HTTPException(403, "包含无权绑定的课堂")
            if session_id > 0 and (offering_id, session_id) not in allowed_session_ids:
                raise HTTPException(400, "包含不存在的课次")
            desired.add((offering_id, session_id))

        current = set(context["bound_targets"])
        to_add = sorted(desired - current)
        to_remove = sorted(current - desired)

        for offering_id, session_id in to_add:
            add_session_learning_material(
                conn,
                class_offering_id=offering_id,
                session_id=session_id,
                material_id=material_id,
                teacher_id=int(user["id"]),
            )
        for offering_id, session_id in to_remove:
            remove_session_learning_material(
                conn,
                class_offering_id=offering_id,
                session_id=session_id,
                material_id=material_id,
                teacher_id=int(user["id"]),
            )
        refreshed = _load_material_learning_binding_context(conn, material_id, int(user["id"]))
        conn.commit()

    message_parts = []
    if to_add:
        message_parts.append(f"新增绑定 {len(to_add)} 处")
    if to_remove:
        message_parts.append(f"解绑 {len(to_remove)} 处")
    message = "，".join(message_parts) if message_parts else "绑定没有变化"
    return {
        "status": "success",
        "message": message,
        "added_count": len(to_add),
        "removed_count": len(to_remove),
        "offerings": refreshed["offerings"],
    }


@router.post("/api/materials/{material_id}/ai-assign-sessions", response_class=JSONResponse)
async def ai_assign_material_to_sessions(
    material_id: int,
    payload: MaterialAssignRequest,
    user: dict = Depends(get_current_teacher),
):
    """AI 分析文档结构并自动将文档文件绑定到对应课堂的课次（session）上。"""
    desired_ids = [int(item) for item in payload.class_offering_ids if item]
    if not desired_ids:
        raise HTTPException(400, "请至少选择一个课堂")

    with get_db_connection() as conn:
        material = ensure_teacher_material_owner(conn, material_id, user["id"])

        # HTML 包不需要 AI 猜测：main.html → 首页，lesson_N 入口 → 第 N 次课。
        package = parse_html_package(conn, material)
        if package:
            offering_rows = conn.execute(
                "SELECT id FROM class_offerings WHERE teacher_id = ?",
                (user["id"],),
            ).fetchall()
            allowed_ids = {int(row["id"]) for row in offering_rows}
            invalid_ids = set(desired_ids) - allowed_ids
            if invalid_ids:
                raise HTTPException(403, "包含无权分配的课堂")
            result = apply_package_session_bindings(
                conn,
                package=package,
                offering_ids=desired_ids,
                teacher_id=int(user["id"]),
            )
            conn.commit()
            return result

        # 获取该材料下的所有文件（含子目录递归）
        subtree_rows = _collect_subtree_rows(conn, material, include_internal=False)
        file_rows = [
            dict(row) for row in subtree_rows
            if row["node_type"] == "file"
            and row["preview_type"] == "markdown"
            and not is_git_internal_material_path(row["material_path"])
        ]
        if not file_rows:
            raise HTTPException(400, "当前材料下没有可分配的 Markdown 文档")
        fallback_home_row = _infer_home_material_row(file_rows, material["material_path"])

        # 收集所有选中课堂的课次信息
        offering_rows = conn.execute(
            "SELECT id FROM class_offerings WHERE teacher_id = ?",
            (user["id"],),
        ).fetchall()
        allowed_ids = {int(row["id"]) for row in offering_rows}
        invalid_ids = set(desired_ids) - allowed_ids
        if invalid_ids:
            raise HTTPException(403, "包含无权分配的课堂")

        home_materials = {int(row["id"]): row["home_learning_material_id"] for row in conn.execute(
            "SELECT id,home_learning_material_id FROM class_offerings WHERE teacher_id=?", (user["id"],)).fetchall()}
        all_sessions_by_offering: dict[int, list[dict]] = {}
        for offering_id in desired_ids:
            sessions = conn.execute(
                """
                SELECT s.id, s.order_index, s.title, s.content, s.learning_material_id
                FROM class_offering_sessions s
                WHERE s.class_offering_id = ?
                ORDER BY s.order_index
                """,
                (offering_id,),
            ).fetchall()
            all_sessions_by_offering[offering_id] = [dict(s) for s in sessions]

    # 构建发送给 AI 的内容
    file_list_text = "\n".join(
        f"  - ID={row['id']}, path=\"{row['material_path']}\""
        for row in file_rows
    )

    sessions_context_parts: list[str] = []
    for offering_id in desired_ids:
        sessions = all_sessions_by_offering.get(offering_id, [])
        if not sessions:
            continue
        sessions_text = "\n".join(
            f"    - order_index={s['order_index']}, session_id={s['id']}, title=\"{s['title']}\""
            for s in sessions
        )
        sessions_context_parts.append(
            f"  课堂 ID={offering_id}（共 {len(sessions)} 次课）:\n{sessions_text}"
        )
    sessions_context_text = "\n".join(sessions_context_parts)

    if not sessions_context_text:
        raise HTTPException(400, "所选课堂暂无课次安排，请先配置课堂的课次拆分")

    system_prompt = (
        "你是一名教学材料匹配助手。你的任务是根据文档文件的完整路径和课堂课次的标题、顺序，"
        "将文档文件智能匹配到课程首页或对应的课次上。\n\n"
        "匹配规则：\n"
        "1. 先识别课程首页文档。根目录或课程目录下的 README.md、index.md、home.md、首页.md、目录.md、课程简介.md、overview.md 通常是首页；首页用于目录、课程简介和后续文档跳转，不绑定到第1次课。\n"
        "2. 再匹配课次文档。优先按路径中的序号（如 lesson01、L1、第1课、01 等）与课次的 order_index 对应。\n"
        "3. 如果 README.md、index.md 位于某个 lesson01/L1/第1课 目录内，它才属于该课次；如果位于根目录或课程总目录，它属于首页。\n"
        "4. 文档数量与课次数可能不完全对应，多余的说明文档不强行分配。\n"
        "5. 必须使用文档的完整路径进行识别和匹配。\n"
        "6. 每个课堂最多一个首页文档；每个课次只能匹配一个课次文档。\n\n"
        "输出格式：严格的 JSON 对象，包含 \"assignments\" 数组，每个元素包含：\n"
        "  - class_offering_id: 课堂 ID\n"
        "  - session_id: 课次 ID\n"
        "  - material_id: 文档文件 ID\n"
        "  - material_path: 文档完整路径\n"
        "  - confidence: 匹配置信度（high/medium/low）\n\n"
        "如识别到首页，还必须包含 \"home_assignments\" 数组，每个元素包含：\n"
        "  - class_offering_id: 课堂 ID\n"
        "  - material_id: 首页文档文件 ID\n"
        "  - material_path: 首页文档完整路径\n"
        "  - confidence: 匹配置信度（high/medium/low）\n\n"
        "只输出 JSON，不要输出任何其他解释文字或 Markdown 代码块。"
    )

    user_message = (
        f"请将以下文档文件匹配到对应课堂的课次上。\n\n"
        f"【文档文件列表】\n{file_list_text}\n\n"
        f"【课堂课次列表】\n{sessions_context_text}\n\n"
        f"请返回匹配结果 JSON。"
    )

    response_text = await _call_ai_chat(system_prompt, user_message, capability="thinking")
    parsed_result = _parse_ai_json(response_text)

    assignments_raw = parsed_result.get("assignments", [])
    if not isinstance(assignments_raw, list):
        raise HTTPException(500, "AI 未返回有效的匹配结果，请重试或手动分配")

    # 构建校验映射
    file_id_map = {int(row["id"]): row for row in file_rows}
    home_assignments_by_offering = _collect_ai_home_assignments(
        parsed_result,
        desired_offering_ids=desired_ids,
        file_id_map=file_id_map,
        fallback_home_row=fallback_home_row,
    )
    session_id_map: dict[int, dict] = {}
    for offering_id, sessions in all_sessions_by_offering.items():
        for s in sessions:
            session_id_map[int(s["id"])] = {**s, "class_offering_id": offering_id}

    # 过滤有效匹配并执行绑定
    valid_assignments: list[dict] = []
    valid_home_assignments: list[dict] = []
    bound_material_keys: set[tuple[int, int]] = set()
    bound_session_ids: set[int] = set()
    now = datetime.now().isoformat()

    with get_db_connection() as conn:
        from ...services.session_learning_materials_service import lock_unchanged_material_targets
        lock_unchanged_material_targets(conn, int(user["id"]), all_sessions_by_offering, home_materials=home_materials)
        for offering_id in sorted(all_sessions_by_offering):
            mark_legacy_binding_publications(conn, offering_id)
        for offering_id, home_item in home_assignments_by_offering.items():
            mat_id = int(home_item.get("material_id") or 0)
            if offering_id not in allowed_ids or mat_id not in file_id_map:
                continue
            conn.execute(
                """
                UPDATE class_offerings
                SET home_learning_material_id = ?
                WHERE id = ? AND teacher_id = ?
                """,
                (mat_id, offering_id, user["id"]),
            )
            sync_classroom_learning_material_assignments(
                conn,
                class_offering_id=offering_id,
                teacher_id=int(user["id"]),
                material_ids=[mat_id],
            )
            bound_material_keys.add((offering_id, mat_id))
            valid_home_assignments.append({
                "target_type": "home",
                "class_offering_id": offering_id,
                "session_id": None,
                "session_title": "目录与简介",
                "order_index": 0,
                "material_id": mat_id,
                "material_path": file_id_map[mat_id]["material_path"],
                "confidence": home_item.get("confidence", "medium"),
                "source": home_item.get("source", "ai"),
            })

        for item in assignments_raw:
            target_type = str(item.get("target_type") or item.get("target") or "").strip().lower()
            if target_type in {"home", "homepage", "index", "intro", "introduction"}:
                continue
            offering_id = int(item.get("class_offering_id") or 0)
            session_id = int(item.get("session_id") or 0)
            mat_id = int(item.get("material_id") or 0)

            if offering_id not in allowed_ids:
                continue
            if session_id not in session_id_map:
                continue
            if mat_id not in file_id_map:
                continue
            session_info = session_id_map[session_id]
            if int(session_info["class_offering_id"]) != offering_id:
                continue
            if session_id in bound_session_ids:
                continue
            if (offering_id, mat_id) in bound_material_keys:
                continue

            bound_session_ids.add(session_id)
            bound_material_keys.add((offering_id, mat_id))


            # 绑定 learning_material_id 到 session
            conn.execute(
                """
                UPDATE class_offering_sessions
                SET learning_material_id = ?,
                    updated_at = ?
                WHERE id = ? AND class_offering_id = ?
                """,
                (mat_id, now, session_id, offering_id),
            )

            # 同步课堂材料访问权限
            sync_classroom_learning_material_assignments(
                conn,
                class_offering_id=offering_id,
                teacher_id=int(user["id"]),
                material_ids=[mat_id],
            )

            valid_assignments.append({
                "target_type": "lesson",
                "class_offering_id": offering_id,
                "session_id": session_id,
                "session_title": session_info.get("title", ""),
                "order_index": session_info.get("order_index", 0),
                "material_id": mat_id,
                "material_path": file_id_map[mat_id]["material_path"],
                "confidence": item.get("confidence", "medium"),
            })

        conn.commit()

    return {
        "status": "success",
        "message": (
            f"AI 已完成匹配，成功绑定 {len(valid_assignments)} 个课次文档"
            + (f"，并识别 {len(valid_home_assignments)} 个首页文档" if valid_home_assignments else "")
        ),
        "total_assignments": len(valid_assignments),
        "total_home_assignments": len(valid_home_assignments),
        "assignments": valid_home_assignments + valid_assignments,
        "lesson_assignments": valid_assignments,
        "home_assignments": valid_home_assignments,
    }


@router.put("/api/classrooms/{class_offering_id}/learning-home-material", response_class=JSONResponse)
async def update_classroom_home_learning_material(
    class_offering_id: int,
    payload: ClassroomHomeLearningMaterialUpdateRequest,
    user: dict = Depends(get_current_teacher),
):
    with get_db_connection() as conn:
        from ...services.session_learning_materials_service import _ensure_offering_owner
        _ensure_offering_owner(conn, class_offering_id, int(user["id"]))
        offering_row = conn.execute(
            """
            SELECT id, teacher_id, home_learning_material_id
            FROM class_offerings
            WHERE id = ? AND teacher_id = ?
            LIMIT 1
            """,
            (class_offering_id, user["id"]),
        ).fetchone()
        if not offering_row:
            raise HTTPException(404, "课堂不存在或无权操作")

        learning_material_id = payload.learning_material_id
        if learning_material_id is not None:
            learning_material_id = int(learning_material_id)
            if learning_material_id <= 0:
                learning_material_id = None
            else:
                ensure_teacher_learning_material_owner(conn, learning_material_id, user["id"])

        from ...services.session_learning_materials_service import unbind_material_in_transaction
        previous_material = int(offering_row["home_learning_material_id"] or 0)
        if previous_material and previous_material != learning_material_id:
            unbind_material_in_transaction(conn, class_offering_id, 0, previous_material, int(user["id"]))
        conn.execute(
            """
            UPDATE class_offerings
            SET home_learning_material_id = ?
            WHERE id = ? AND teacher_id = ?
            """,
            (learning_material_id, class_offering_id, user["id"]),
        )

        if learning_material_id:
            sync_classroom_learning_material_assignments(
                conn,
                class_offering_id=class_offering_id,
                teacher_id=int(user["id"]),
                material_ids=[learning_material_id],
            )

        home_payload = attach_home_learning_material_briefs(
            conn,
            [{"home_learning_material_id": learning_material_id}],
            teacher_id=int(user["id"]),
            markdown_only=True,
        )[0]
        conn.commit()

    home_material = home_payload.get("home_learning_material")
    return {
        "status": "success",
        "message": "课程首页已更新" if home_material else "课程首页已移除",
        "home_material": home_material,
        "has_home_material": bool(home_material),
        "home_entry": build_timeline_home_entry(home_material, include_placeholder=True),
    }


@router.put("/api/classrooms/{class_offering_id}/sessions/{session_id}/learning-material", response_class=JSONResponse)
async def update_classroom_session_learning_material(
    class_offering_id: int,
    session_id: int,
    payload: ClassroomLearningMaterialUpdateRequest,
    user: dict = Depends(get_current_teacher),
):
    with get_db_connection() as conn:
        from ...services.session_learning_materials_service import _ensure_offering_owner
        _ensure_offering_owner(conn, class_offering_id, int(user["id"]))
        session_row = conn.execute(
            """
            SELECT s.id,
                   s.class_offering_id,
                   s.course_lesson_id,
                   s.order_index,
                   s.title,
                   s.content,
                   s.section_count,
                   s.slot_section_count,
                   s.session_date,
                   s.weekday,
                   s.week_index,
                   s.learning_material_id
            FROM class_offering_sessions s
            JOIN class_offerings o ON o.id = s.class_offering_id
            WHERE s.id = ? AND s.class_offering_id = ? AND o.teacher_id = ?
            LIMIT 1
            """,
            (session_id, class_offering_id, user["id"]),
        ).fetchone()
        if not session_row:
            raise HTTPException(404, "课堂节点不存在或无权操作")

        learning_material_id = payload.learning_material_id
        if learning_material_id is not None:
            learning_material_id = int(learning_material_id)
            if learning_material_id <= 0:
                learning_material_id = None
            else:
                ensure_teacher_learning_material_owner(conn, learning_material_id, user["id"])

        from ...services.session_learning_materials_service import unbind_material_in_transaction
        previous_material = int(session_row["learning_material_id"] or 0)
        if previous_material and previous_material != learning_material_id:
            unbind_material_in_transaction(conn, class_offering_id, session_id, previous_material, int(user["id"]))
        conn.execute(
            """
            UPDATE class_offering_sessions
            SET learning_material_id = ?
            WHERE id = ? AND class_offering_id = ?
            """,
            (learning_material_id, session_id, class_offering_id),
        )

        if learning_material_id:
            sync_classroom_learning_material_assignments(
                conn,
                class_offering_id=class_offering_id,
                teacher_id=int(user["id"]),
                material_ids=[learning_material_id],
            )

        updated_row = conn.execute(
            """
            SELECT id,
                   class_offering_id,
                   course_lesson_id,
                   order_index,
                   title,
                   content,
                   section_count,
                   slot_section_count,
                   session_date,
                   weekday,
                   week_index,
                   learning_material_id
            FROM class_offering_sessions
            WHERE id = ? AND class_offering_id = ?
            LIMIT 1
            """,
            (session_id, class_offering_id),
        ).fetchone()
        session_item = attach_learning_material_briefs(
            conn,
            [dict(updated_row)],
            teacher_id=int(user["id"]),
            markdown_only=True,
        )[0]
        conn.commit()

    return {
        "status": "success",
        "message": "课堂材料已更新",
        "session": session_item,
    }


@router.get("/api/classrooms/{class_offering_id}/sessions/{session_id}/ai-material-task", response_class=JSONResponse)
async def get_classroom_session_ai_material_task(
    class_offering_id: int,
    session_id: int,
    user: dict = Depends(get_current_teacher),
    refresh_stale: bool = True,
):
    with get_db_connection() as conn:
        session_item = get_teacher_session_with_material_state(
            conn,
            class_offering_id=class_offering_id,
            session_id=session_id,
            teacher_id=int(user["id"]),
            expire_stale=refresh_stale,
        )
        if not session_item:
            raise HTTPException(404, "Session not found or access denied")
        if refresh_stale:
            conn.commit()

    return {
        "status": "success",
        "task": session_item.get("material_generation_task"),
        "session": session_item,
    }


@router.post("/api/classrooms/{class_offering_id}/sessions/{session_id}/ai-material-task", response_class=JSONResponse)
async def create_classroom_session_ai_material_task(
    class_offering_id: int,
    session_id: int,
    mode: str = Form(default="guided"),
    document_type: str = Form(default=""),
    requirement_text: str = Form(default=""),
    guided_document_type: str = Form(default=""),
    guided_requirement_text: str = Form(default=""),
    auto_document_type: str = Form(default=""),
    auto_requirement_text: str = Form(default=""),
    example_files: list[UploadFile] | None = File(default=None),
    user: dict = Depends(get_current_teacher),
):
    with get_db_connection() as conn:
        session_item = get_teacher_session_with_material_state(
            conn,
            class_offering_id=class_offering_id,
            session_id=session_id,
            teacher_id=int(user["id"]),
        )
        if not session_item:
            raise HTTPException(404, "Session not found or access denied")

        existing_task = session_item.get("material_generation_task")
        if existing_task and existing_task.get("is_active"):
            conn.commit()
            return {
                "status": "accepted",
                "message": "AI assistant is already generating material for this session.",
                "task": existing_task,
                "session": session_item,
            }

        normalized_mode = str(mode or "guided").strip().lower()
        if normalized_mode not in {"guided", "auto"}:
            normalized_mode = "guided"
        requested_document_type = (
            auto_document_type if normalized_mode == "auto" else guided_document_type
        ) or document_type
        requested_requirement_text = (
            auto_requirement_text if normalized_mode == "auto" else guided_requirement_text
        ) or requirement_text
        normalized_document_type = normalize_document_type(
            requested_document_type,
            session_title=session_item.get("title") or "",
            session_content=session_item.get("content") or "",
        )
        normalized_requirement_text = normalize_requirement_text(requested_requirement_text)
        conn.commit()

    example_documents = await extract_example_documents(
        example_files if normalized_mode == "guided" else None,
    )

    with get_db_connection() as conn:
        task = create_scheduled_generation_task(
            conn,
            class_offering_id=class_offering_id,
            session_id=session_id,
            teacher_id=int(user["id"]),
            trigger_mode=normalized_mode,
            document_type=normalized_document_type,
            requirement_text=normalized_requirement_text,
            example_documents=example_documents,
        )
        session_item = get_teacher_session_with_material_state(
            conn,
            class_offering_id=class_offering_id,
            session_id=session_id,
            teacher_id=int(user["id"]),
        )
        conn.commit()

    return {
        "status": "accepted",
        "message": "AI assistant started generating session material.",
        "task": task,
        "session": session_item,
    }


_CLASSROOM_MATERIAL_FIELDS = (
    "id", "parent_id", "name", "node_type", "material_path", "file_size", "file_ext",
    "mime_type", "preview_type", "preview_supported", "is_folder", "is_markdown", "is_text", "is_image",
    "document_kind", "kind_label", "kind_short", "kind_tone", "kind_color", "child_count",
    "document_readme_id", "document_viewer_url", "has_document_view", "is_learning_document_dir",
    "is_renderable", "render_kind", "render_url", "render_shell_url", "shell_url",
    "preview_mode", "preview_url", "preview_frame_url", "preview_media_url", "preview_image_url",
    "download_url", "download_allowed", "download_blocked_reason", "can_manage", "updated_at", "summary", "is_git_repository",
)

_CLASSROOM_DOCUMENT_HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
_TEXTBOOK_INLINE_MIMES = {"application/pdf", "image/jpeg", "image/png", "image/webp", "image/gif", "image/avif"}


def _classroom_material_capabilities(conn, offering, user, *, parent_id=None):
    is_teacher = user["role"] == "teacher"
    is_owner = is_teacher and int(offering["teacher_id"]) == int(user["id"])
    can_manage = is_owner or (is_teacher and is_super_admin_teacher(conn, int(user["id"])))
    return {"can_upload": is_owner and parent_id is None, "can_manage": can_manage}


def _classroom_material_row(conn, class_offering_id, material_id, *, publication_nodes=None, restricted_paths=None):
    row = conn.execute("SELECT * FROM course_materials WHERE id = ?", (material_id,)).fetchone()
    if not row:
        raise HTTPException(404, "材料不存在")
    anchor = get_nearest_assignment_anchor(
        conn, class_offering_id, row, publication_nodes=publication_nodes, restricted_paths=restricted_paths,
    )
    if not anchor:
        raise HTTPException(403, "当前课堂无权访问该材料")
    return row, anchor


def _classroom_preview_context(url, class_offering_id):
    if not url.startswith(("/materials/view/", "/materials/render-view/", "/materials/document-preview/")):
        return url
    separator = "&" if "?" in url else "?"
    return f"{url}{separator}class_offering_id={class_offering_id}&classroom_reader_tab=1&reader_section=materials"


def _serialize_classroom_materials(conn, class_offering_id, rows, user, *, publication_nodes, restricted_paths):
    items = [serialize_material_row(row) for row in rows]
    folder_ids = [int(item["id"]) for item in items if item["node_type"] == "folder"]
    child_counts = {}
    if folder_ids:
        placeholders = ",".join("?" for _ in folder_ids)
        child_rows = conn.execute(
            f"""SELECT parent_id, root_id, material_path FROM course_materials
                WHERE parent_id IN ({placeholders}) AND LOWER(name) != '.git'""",
            folder_ids,
        ).fetchall()
        for child in child_rows:
            if _visible_classroom_material_path(child, restricted_paths):
                parent_id = int(child["parent_id"])
                child_counts[parent_id] = child_counts.get(parent_id, 0) + 1

    items = attach_learning_document_metadata(conn, items)
    targets = resolve_render_targets(conn, items)
    referenced_ids = set()
    for item in items:
        item_id = int(item["id"])
        target = targets[item_id]
        if target:
            referenced_ids.update((int(target["node_id"]), int(target["entry_id"])))
        if item.get("document_readme_id"):
            referenced_ids.add(int(item["document_readme_id"]))

    allowed_references = set()
    if referenced_ids:
        placeholders = ",".join("?" for _ in referenced_ids)
        for row in conn.execute(
            f"SELECT id, root_id, material_path, node_type FROM course_materials WHERE id IN ({placeholders})",
            tuple(sorted(referenced_ids)),
        ).fetchall():
            if get_nearest_assignment_anchor(
                conn, class_offering_id, row, publication_nodes=publication_nodes, restricted_paths=restricted_paths,
            ):
                allowed_references.add(int(row["id"]))

    is_teacher = user["role"] == "teacher"
    is_admin = is_teacher and is_super_admin_teacher(conn, int(user["id"]))
    for item in items:
        item_id = int(item["id"])
        target = targets[item_id]
        if target and {int(target["node_id"]), int(target["entry_id"])} <= allowed_references:
            item.update(is_renderable=True, render_kind=target["kind"], render_url=target["render_url"],
                        render_shell_url=target["shell_url"], shell_url=target["shell_url"])
        else:
            item.update(is_renderable=False, render_kind="", render_url="", render_shell_url="", shell_url="")
        if item.get("document_readme_id") not in allowed_references:
            item.update(document_readme_id=None, has_document_view=False, is_learning_document_dir=False)
        _decorate_learning_document_item(item)
        _decorate_material_download_policy(item)
        item["child_count"] = child_counts.get(item_id, 0)
        item["can_manage"] = is_teacher and (int(item["teacher_id"]) == int(user["id"]) or is_admin)
        item["download_url"] = (
            f"/materials/download/{item_id}"
            if item["node_type"] == "file" and item.get("download_allowed") else ""
        )
    attach_material_preview_metadata(attach_material_document_kinds(items))
    for item in items:
        for field in ("preview_url", "document_viewer_url", "render_shell_url", "shell_url"):
            item[field] = _classroom_preview_context(item[field], class_offering_id)
    return [{key: item[key] for key in _CLASSROOM_MATERIAL_FIELDS if key in item} for item in items]


def _visible_classroom_material_path(row, restricted_paths):
    return not is_git_internal_material_path(row["material_path"]) and not is_restricted_material(row, restricted_paths)


def _classroom_textbook(conn, offering):
    textbook_id = dict(offering).get("textbook_id")
    if not textbook_id:
        return None
    try:
        textbook = ensure_teacher_can_view_textbook_attributes(conn, int(textbook_id), int(offering["teacher_id"]))
    except HTTPException as exc:
        if exc.status_code not in (403, 404):
            raise
        return None
    return None if dict(textbook).get("deleted_at") else textbook


def _classroom_textbook_payload(textbook, class_offering_id):
    if textbook is None:
        return None
    textbook = dict(textbook)
    textbook_id = int(textbook["id"])
    title = str(textbook["title"])
    try:
        authors = json.loads(textbook.get("authors_json") or "[]")
    except (ValueError, TypeError):
        authors = []
    authors = [author for author in authors if isinstance(author, str)] if isinstance(authors, list) else []
    filename = str(textbook.get("attachment_name") or "")
    mimetype = str(textbook.get("attachment_mime_type") or "").strip().lower()
    can_preview = mimetype in _TEXTBOOK_INLINE_MIMES or supports_document_preview({"node_type": "file", "name": filename})
    base_url = f"/api/classrooms/{class_offering_id}/textbook/{textbook_id}/attachment"
    attachment = apply_download_policy({"file_size": textbook.get("attachment_size") or 0}, resource_label="教材附件")
    has_attachment = bool(textbook.get("attachment_path")) and attachment["download_allowed"]
    return {
        "id": textbook_id,
        "name": title,
        "title": title,
        "author": "、".join(authors),
        "authors": authors,
        "publisher": str(textbook.get("publisher") or ""),
        "publication_date": str(textbook.get("publication_date") or ""),
        "attachment_name": filename,
        "preview_url": f"{base_url}?preview=true" if has_attachment and can_preview else "",
        "download_url": base_url if has_attachment else "",
    }


@router.get(
    "/api/classrooms/{class_offering_id}/materials",
    response_class=JSONResponse,
    response_model=ClassroomMaterialsResponse,
    response_model_exclude_unset=True,
)
def get_classroom_materials(
    class_offering_id: int,
    parent_id: int | None = Query(default=None),
    user: dict = Depends(get_current_user),
    response: Response = None,
):
    if response is not None:
        response.headers.update(_CLASSROOM_DOCUMENT_HEADERS)
    with get_db_connection() as conn:
        offering = ensure_classroom_access(conn, class_offering_id, user)
        publication_nodes, restricted_paths = get_classroom_publication_context(conn, class_offering_id)
        capabilities = _classroom_material_capabilities(conn, offering, user, parent_id=parent_id)
        if parent_id is None:
            rows = get_effective_assignment_nodes(conn, class_offering_id, publication_nodes=publication_nodes)
            current_folder = None
            breadcrumbs = []
        else:
            folder, anchor = _classroom_material_row(
                conn, class_offering_id, parent_id, publication_nodes=publication_nodes, restricted_paths=restricted_paths,
            )
            if folder["node_type"] != "folder":
                raise HTTPException(400, "只能打开文件夹")
            children = conn.execute(
                """SELECT * FROM course_materials WHERE parent_id = ?
                   ORDER BY CASE WHEN node_type = 'folder' THEN 0 ELSE 1 END, name COLLATE NOCASE""",
                (parent_id,),
            ).fetchall()
            rows = [
                row for row in children if int(row["root_id"]) == int(anchor["root_id"])
                and is_descendant_path(row["material_path"], anchor["material_path"])
                and _visible_classroom_material_path(row, restricted_paths)
            ]
            trail_root = next(
                row for row in publication_nodes if row["root_id"] == anchor["root_id"]
                and is_descendant_path(folder["material_path"], row["material_path"])
            )
            breadcrumbs = _slice_breadcrumbs_from_anchor(get_material_breadcrumbs(conn, parent_id), trail_root["id"])
        items = _serialize_classroom_materials(
            conn, class_offering_id, [folder, *rows] if parent_id is not None else rows, user,
            publication_nodes=publication_nodes, restricted_paths=restricted_paths,
        )
        if parent_id is not None:
            current_folder = items.pop(0)
            capabilities["can_upload"] = (int(offering["teacher_id"]) == int(user["id"])
                                          and current_folder["can_manage"] and int(folder["teacher_id"]) == int(user["id"]))
        return {
            "status": "success",
            "current_folder": current_folder,
            "breadcrumbs": breadcrumbs,
            "items": items,
            "capabilities": capabilities,
            "textbook": _classroom_textbook_payload(_classroom_textbook(conn, offering), class_offering_id)
            if parent_id is None else None,
        }


@router.get("/api/classrooms/{class_offering_id}/materials/{material_id}", response_class=JSONResponse)
def get_classroom_material_detail(
    class_offering_id: int, material_id: int, user: dict = Depends(get_current_user), response: Response = None,
):
    if response is not None:
        response.headers.update(_CLASSROOM_DOCUMENT_HEADERS)
    with get_db_connection() as conn:
        offering = ensure_classroom_access(conn, class_offering_id, user)
        nodes, restricted_paths = get_classroom_publication_context(conn, class_offering_id)
        row, _ = _classroom_material_row(
            conn, class_offering_id, material_id, publication_nodes=nodes, restricted_paths=restricted_paths,
        )
        material = _serialize_classroom_materials(
            conn, class_offering_id, [row], user, publication_nodes=nodes,
            restricted_paths=restricted_paths,
        )[0]
        return {
            "status": "success",
            "material": material,
            "capabilities": _classroom_material_capabilities(conn, offering, user, parent_id=material_id),
        }


@router.get("/api/classrooms/{class_offering_id}/textbook/{textbook_id}/attachment")
async def get_classroom_textbook_attachment(
    class_offering_id: int,
    textbook_id: int,
    preview: bool = Query(default=False),
    user: dict = Depends(get_current_user),
):
    with get_db_connection() as conn:
        offering = ensure_classroom_access(conn, class_offering_id, user)
        textbook = _classroom_textbook(conn, offering)
        if textbook is None or int(textbook["id"]) != textbook_id or not textbook["attachment_path"]:
            raise HTTPException(404, "该教材附件已更换或不存在")
        textbook = dict(textbook)

    ensure_download_allowed(textbook.get("attachment_size"), resource_label="教材附件")
    path = resolve_migrated_file_path(
        textbook["attachment_path"],
        active_root=TEXTBOOK_ATTACHMENT_DIR,
        legacy_roots=TEXTBOOK_ATTACHMENT_LEGACY_DIRS,
        markers=("storage/textbook_attachments", "files/textbook_attachments", "textbook_attachments"),
    )
    roots = (TEXTBOOK_ATTACHMENT_DIR, *TEXTBOOK_ATTACHMENT_LEGACY_DIRS)
    if not path or not any(path.resolve().is_relative_to(root.resolve()) for root in roots):
        raise HTTPException(404, "教材附件不存在或已丢失")
    filename = str(textbook["attachment_name"] or path.name)
    mimetype = str(textbook["attachment_mime_type"] or "application/octet-stream").strip().lower()
    if not preview or mimetype in _TEXTBOOK_INLINE_MIMES:
        return FileResponse(
            path, filename=filename, media_type=mimetype, headers=_CLASSROOM_DOCUMENT_HEADERS,
            content_disposition_type="inline" if preview else "attachment",
        )
    if not supports_document_preview({"node_type": "file", "name": filename}):
        raise HTTPException(400, "该教材附件暂不支持预览")
    try:
        content = await asyncio.to_thread(path.read_bytes)
        job = await asyncio.to_thread(document_render_service.render_artifact, content, filename=filename, media_type=mimetype)
    except (RuntimeError, DocumentRenderError, OSError) as exc:
        return HTMLResponse(
            document_render_service.render_error_html(title=filename, message=str(exc)),
            status_code=503, headers=_CLASSROOM_DOCUMENT_HEADERS,
        )
    return HTMLResponse(
        document_render_service.render_preview_html(
            job, title=filename, user=user, eyebrow="课程教材 · 文档预览", download_label="下载原文件",
            classroom_textbook=(class_offering_id, textbook_id),
        ),
        headers=_CLASSROOM_DOCUMENT_HEADERS,
    )
