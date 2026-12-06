"""课次/首页**多材料**绑定服务。

把"一个课次/首页 = 一份材料"升级为"= 材料列表"。旧的单列字段继续作为列表
首项（主材料）镜像，兼容时间轴/AI/Git 等旧读取方；本服务读写
``class_offering_learning_materials`` 列表表。

约定 ``session_id = 0`` 表示课程首页/课堂级绑定，``> 0`` 表示具体课次。
"""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
from typing import Any, Iterable

from fastapi import HTTPException

from ..core import ai_client
from ..db.connection import get_configured_db_engine
from ..db.schema_session_learning_materials import ensure_session_learning_materials_schema
from .material_render_service import resolve_render_target
from .material_publication_service import (
    get_classroom_publication_nodes_for_offerings,
    get_restricted_material_paths,
    mark_legacy_binding_publications,
)
from .materials_service import (
    build_learning_material_brief,
    ensure_user_material_access,
    _get_student_offering_ids,
    ensure_teacher_learning_material_owner,
    is_git_internal_material_path,
    sync_classroom_learning_material_assignments,
)

HOME_SESSION_ID = 0
AI_BLURB_MAX_CHARS = 20
AI_BLURB_GENERATE_LIMIT = 8  # 单次请求最多即时生成的简介数量，避免阻塞过久。


def _now() -> str:
    return datetime.now().isoformat()


def _normalize_session_id(session_id: int | None) -> int:
    try:
        value = int(session_id or 0)
    except (TypeError, ValueError):
        return HOME_SESSION_ID
    return value if value > 0 else HOME_SESSION_ID


def _ensure_offering_owner(conn, class_offering_id: int, teacher_id: int):
    row = conn.execute(
        "SELECT * FROM class_offerings WHERE id = ? AND teacher_id = ? LIMIT 1"
        + (" FOR NO KEY UPDATE" if get_configured_db_engine() == "postgres" else ""),
        (class_offering_id, teacher_id),
    ).fetchone()
    if not row:
        raise HTTPException(404, "课堂不存在或无权操作")
    return row


def _primary_material_id(conn, class_offering_id: int, session_id: int) -> int:
    if session_id > 0:
        row = conn.execute(
            "SELECT learning_material_id FROM class_offering_sessions WHERE id = ? AND class_offering_id = ? LIMIT 1",
            (session_id, class_offering_id),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT home_learning_material_id AS learning_material_id FROM class_offerings WHERE id = ? LIMIT 1",
            (class_offering_id,),
        ).fetchone()
    if not row:
        return 0
    try:
        return int(row["learning_material_id"] or 0)
    except (TypeError, ValueError):
        return 0


def _set_primary_material_id(conn, class_offering_id: int, session_id: int, material_id: int | None) -> None:
    value = int(material_id) if material_id else None
    if session_id > 0:
        conn.execute(
            "UPDATE class_offering_sessions SET learning_material_id = ?, updated_at = ? WHERE id = ? AND class_offering_id = ?",
            (value, _now(), session_id, class_offering_id),
        )
    else:
        conn.execute(
            "UPDATE class_offerings SET home_learning_material_id = ? WHERE id = ?",
            (value, class_offering_id),
        )


def _fetch_rows(conn, class_offering_id: int, session_id: int) -> list[dict]:
    rows = conn.execute(
        """
        SELECT lm.id AS row_id, lm.material_id, lm.ai_blurb, lm.ai_blurb_status, lm.sort_order
        FROM class_offering_learning_materials lm
        WHERE lm.class_offering_id = ? AND lm.session_id = ?
        ORDER BY lm.sort_order, lm.id
        """,
        (class_offering_id, session_id),
    ).fetchall()
    return [dict(row) for row in rows]


def has_material_bindings_table(conn) -> bool:
    """Old installations may still only have the legacy primary binding.

    Do not migrate from a read-only page projection or suppress real DB errors.
    """
    if get_configured_db_engine() == "postgres":
        row = conn.execute(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_schema = current_schema() AND table_name = ?",
            ("class_offering_learning_materials",),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
            ("class_offering_learning_materials",),
        ).fetchone()
    return bool(row)


def _ensure_material_bindings(conn) -> None:
    # Existing runtime tables need no CREATE INDEX relation locks. DDL is only
    # needed on a legacy installation; normal startup owns schema creation.
    if not has_material_bindings_table(conn):
        ensure_session_learning_materials_schema(conn)


def _insert_row(conn, class_offering_id: int, session_id: int, material_id: int, teacher_id: int, sort_order: int) -> None:
    now = _now()
    if get_configured_db_engine() == "postgres":
        conn.execute(
            """
            INSERT INTO class_offering_learning_materials
                (class_offering_id, session_id, material_id, sort_order, created_by_teacher_id, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (class_offering_id, session_id, material_id) DO NOTHING
            """,
            (class_offering_id, session_id, material_id, sort_order, teacher_id, now, now),
        )
    else:
        conn.execute(
            """
            INSERT OR IGNORE INTO class_offering_learning_materials
                (class_offering_id, session_id, material_id, sort_order, created_by_teacher_id, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (class_offering_id, session_id, material_id, sort_order, teacher_id, now, now),
        )


def _backfill_primary(conn, class_offering_id: int, session_id: int, teacher_id: int) -> None:
    """确保旧单列的主材料始终出现在列表中（懒迁移）。

    不止"列表为空时补一条"：若旧的 AI/Git 自动绑定在列表生成后改写了单列主材料，
    也要把新的主材料补进列表，避免列表漏显当前生效的绑定。
    """
    primary_id = _primary_material_id(conn, class_offering_id, session_id)
    if primary_id <= 0:
        return
    rows = _fetch_rows(conn, class_offering_id, session_id)
    if any(int(row["material_id"]) == primary_id for row in rows):
        return
    min_order = min((int(row["sort_order"]) for row in rows), default=0)
    _insert_row(conn, class_offering_id, session_id, primary_id, teacher_id, sort_order=min_order - 1)


def _material_row(conn, material_id: int):
    return conn.execute(
        "SELECT * FROM course_materials WHERE id = ? LIMIT 1",
        (material_id,),
    ).fetchone()


def _student_material_read_context(conn, user, materials) -> dict:
    offering_ids = _get_student_offering_ids(conn, int(user["id"]))
    roots = {material["root_id"] for material in materials if material and material["root_id"]}
    restricted_paths = get_restricted_material_paths(conn, roots)
    return {
        "student_offering_ids": offering_ids,
        "student_publications": get_classroom_publication_nodes_for_offerings(
            conn, offering_ids, root_ids=roots, restricted_paths=restricted_paths,
        ),
        "restricted_paths": restricted_paths,
    }


def _can_read_material_preview(conn, material, render_target, user, access_cache, access_context) -> bool:
    source_id = int(material["id"])
    target = render_target or {}
    required_ids = dict.fromkeys([source_id, int(target.get("node_id") or 0), int(target.get("entry_id") or 0)])
    for required_id in required_ids:
        if not required_id:
            continue
        if required_id not in access_cache:
            try:
                ensure_user_material_access(
                    conn, required_id, user,
                    material_row=material if required_id == source_id else None,
                    **access_context,
                )
            except HTTPException as exc:
                if exc.status_code not in (403, 404):
                    raise
                access_cache[required_id] = False
            else:
                access_cache[required_id] = True
        if not access_cache[required_id]:
            return False
    return True


def build_material_entries(
    conn, class_offering_id: int, session_id: int, *, teacher_id: int, persist_legacy: bool = True, user: dict | None = None,
) -> list[dict]:
    """返回该课次/首页绑定的材料列表（含渲染入口与已存简介）。"""
    session_id = _normalize_session_id(session_id)
    if persist_legacy:
        _ensure_material_bindings(conn)
        _backfill_primary(conn, class_offering_id, session_id, teacher_id)

    rows = _fetch_rows(conn, class_offering_id, session_id) if (
        persist_legacy or has_material_bindings_table(conn)
    ) else []
    if not persist_legacy:
        # The workspace preview must not write or invoke AI merely by opening a
        # lesson. Merge the legacy primary binding in memory until a management
        # action materialises it through the existing compatibility path.
        primary_id = _primary_material_id(conn, class_offering_id, session_id)
        if primary_id > 0 and not any(int(row['material_id']) == primary_id for row in rows):
            rows.insert(0, {
                'row_id': 0, 'material_id': primary_id,
                'ai_blurb': '', 'ai_blurb_status': 'idle', 'sort_order': -1,
            })

    # Use exactly the reader's authorization, with membership loaded once for
    # this complete collection. Binding or an open_url alone grants no access.
    materials = {int(row["material_id"]): _material_row(conn, int(row["material_id"])) for row in rows}
    access_context = _student_material_read_context(conn, user, materials.values()) if user and user.get("role") == "student" else {}
    access_cache: dict[int, bool] = {}
    entries: list[dict] = []
    for row in rows:
        material = materials[int(row["material_id"])]
        if not material:
            continue
        if is_git_internal_material_path(material["material_path"]):
            continue
        render_target = resolve_render_target(conn, material)
        if user and not _can_read_material_preview(conn, material, render_target, user, access_cache, access_context):
            continue
        brief = build_learning_material_brief(material, render_target=render_target)
        entries.append(
            {
                "row_id": int(row["row_id"]),
                "material_id": int(brief["id"]),
                "id": int(brief["id"]),
                "name": brief["name"],
                "material_path": brief["material_path"],
                "preview_type": brief["preview_type"],
                "node_type": brief["node_type"],
                "open_url": brief["viewer_url"],
                "viewer_url": brief["viewer_url"],
                "render_url": brief["render_url"],
                "render_kind": brief["render_kind"],
                "is_renderable": brief["is_renderable"],
                "ai_blurb": str(row["ai_blurb"] or "").strip(),
                "ai_blurb_status": str(row["ai_blurb_status"] or "idle"),
            }
        )
    return entries


def bind_material_in_transaction(
    conn, class_offering_id: int, session_id: int, material_id: int, teacher_id: int, *, make_primary: bool = False,
) -> dict:
    """Bind through normal access policy; caller commits the material and its reference together."""
    _ensure_material_bindings(conn)
    _ensure_offering_owner(conn, class_offering_id, teacher_id)
    session_id = _normalize_session_id(session_id)
    if session_id > 0:
        owned = conn.execute(
            "SELECT id FROM class_offering_sessions WHERE id = ? AND class_offering_id = ? LIMIT 1"
            + (" FOR UPDATE" if get_configured_db_engine() == "postgres" else ""),
            (session_id, class_offering_id),
        ).fetchone()
        if not owned:
            raise HTTPException(404, "课次不存在或无权操作")

    # 校验可绑定（Markdown 文档 / 可渲染 HTML）。
    ensure_teacher_learning_material_owner(conn, material_id, teacher_id)

    _backfill_primary(conn, class_offering_id, session_id, teacher_id)
    existing = _fetch_rows(conn, class_offering_id, session_id)
    if any(int(row["material_id"]) == int(material_id) for row in existing):
        raise HTTPException(409, "该材料已绑定到此处")

    next_order = ((min((int(row["sort_order"]) for row in existing), default=0) - 1) if make_primary
                  else (max((int(row["sort_order"]) for row in existing), default=-1) + 1))
    _insert_row(conn, class_offering_id, session_id, int(material_id), teacher_id, sort_order=next_order)

    # 同步课堂访问权限，并在主材料为空时镜像为主材料。
    sync_classroom_learning_material_assignments(
        conn,
        class_offering_id=class_offering_id,
        teacher_id=teacher_id,
        material_ids=[int(material_id)],
    )
    if make_primary or _primary_material_id(conn, class_offering_id, session_id) <= 0:
        _set_primary_material_id(conn, class_offering_id, session_id, int(material_id))

    return {"added": True, "material_id": int(material_id), "session_id": session_id}


def add_material(conn, class_offering_id: int, session_id: int, material_id: int, teacher_id: int) -> dict:
    result = bind_material_in_transaction(conn, class_offering_id, session_id, material_id, teacher_id)
    conn.commit()
    return result


def unbind_material_in_transaction(conn, class_offering_id: int, session_id: int, material_id: int, teacher_id: int) -> dict:
    _ensure_material_bindings(conn)
    _ensure_offering_owner(conn, class_offering_id, teacher_id)
    session_id = _normalize_session_id(session_id)
    if session_id > 0 and not conn.execute(
        "SELECT id FROM class_offering_sessions WHERE id=? AND class_offering_id=?"
        + (" FOR UPDATE" if get_configured_db_engine() == "postgres" else ""),
        (session_id, class_offering_id),
    ).fetchone():
        raise HTTPException(404, "课次不存在或无权操作")
    _backfill_primary(conn, class_offering_id, session_id, teacher_id)
    mark_legacy_binding_publications(conn, class_offering_id)

    from .git_learning_bindings_service import suppress_git_binding
    suppress_git_binding(conn, class_offering_id, session_id, int(material_id))

    conn.execute(
        "DELETE FROM class_offering_learning_materials WHERE class_offering_id = ? AND session_id = ? AND material_id = ?",
        (class_offering_id, session_id, int(material_id)),
    )

    # 主材料被解绑时，把列表首项提升为新的主材料（或清空）。
    if _primary_material_id(conn, class_offering_id, session_id) == int(material_id):
        remaining = _fetch_rows(conn, class_offering_id, session_id)
        new_primary = int(remaining[0]["material_id"]) if remaining else None
        _set_primary_material_id(conn, class_offering_id, session_id, new_primary)

    return {"removed": True, "material_id": int(material_id), "session_id": session_id}

def remove_material(conn, class_offering_id: int, session_id: int, material_id: int, teacher_id: int) -> dict:
    result = unbind_material_in_transaction(conn, class_offering_id, session_id, material_id, teacher_id)
    conn.commit()
    return result


def material_binding_version(conn, class_offering_id: int, session_id: int) -> str:
    """Pure revision of the full binding set, independent of blurbs and projections."""
    rows = _fetch_rows(conn, class_offering_id, session_id) if has_material_bindings_table(conn) else []
    payload = {"primary": _primary_material_id(conn, class_offering_id, session_id),
               "rows": [(int(row["material_id"]), int(row["sort_order"])) for row in rows]}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def lock_unchanged_material_targets(conn, teacher_id: int, snapshots: dict[int, list[dict]], *, home_materials=None) -> None:
    """An AI result must not overwrite a timetable/manual edit made while waiting."""
    if not snapshots:
        return
    from .offering_plan_edit_service import lock_plan_row
    ids = sorted(snapshots)
    rows = conn.execute("SELECT id,course_id FROM class_offerings WHERE teacher_id=? AND id IN ("
                        + ",".join("?" for _ in ids) + ")", (teacher_id, *ids)).fetchall()
    if {int(row["id"]) for row in rows} != set(ids):
        raise HTTPException(403, "课堂权限已变化，请刷新后重试。")
    for course_id in sorted({int(row["course_id"]) for row in rows if row["course_id"]}):
        lock_plan_row(conn, "courses", course_id)
    for oid in ids:
        _ensure_offering_owner(conn, oid, teacher_id)
        if home_materials is not None and _primary_material_id(conn, oid, 0) != int(home_materials.get(oid) or 0):
            raise HTTPException(409, "识别期间课程首页已变化，请刷新后重新匹配。")
        current = conn.execute("SELECT id,order_index,learning_material_id FROM class_offering_sessions WHERE class_offering_id=?", (oid,)).fetchall()
        def revision(items):
            return sorted((int(item["id"]), int(item["order_index"] or 0), int(item["learning_material_id"] or 0)) for item in items)
        if revision(current) != revision(snapshots[oid]):
            raise HTTPException(409, "识别期间课次顺序或学习材料已变化，请刷新后重新匹配。")


def rebind_offering_materials_for_resequence(conn, offering_id: int, assignments: list[dict], *, stamp=None,
                                            include_archived=False) -> dict:
    """Move complete learning bundles by teaching ordinal, never session identities.

    Cancelled/undated sessions retain their bundles. Compressing the old active
    sequence makes the permutation lossless even when cancelled ordinals left gaps.
    The caller holds the offering lock and commits this with its new numbering.
    """
    active = [row for row in assignments if include_archived or row.get("active", True)]
    old = sorted(active, key=lambda row: (int(row["old_order_index"]), int(row["session_id"])))
    new = sorted(active, key=lambda row: (int(row["order_index"]), int(row["session_id"])))
    moves = {int(source["session_id"]): int(target["session_id"])
             for source, target in zip(old, new) if source["session_id"] != target["session_id"]}
    if not moves:
        return {"moved_count": 0}
    # Some timetable-only import fixtures predate learning columns. Real schema
    # always has them; query table metadata without hiding operational errors.
    from .git_learning_bindings_service import table_exists
    columns = (conn.execute("SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name=?",
                            ("class_offering_sessions",)).fetchall() if get_configured_db_engine() == "postgres"
               else conn.execute("PRAGMA table_info(class_offering_sessions)").fetchall())
    names = {row["column_name"] if get_configured_db_engine() == "postgres" else row["name"] for row in columns}
    if "learning_material_id" not in names:
        return {"moved_count": 0}
    primaries = {int(row["id"]): row["learning_material_id"] for row in conn.execute(
        "SELECT id, learning_material_id FROM class_offering_sessions WHERE class_offering_id=?", (offering_id,)).fetchall()}
    list_exists = has_material_bindings_table(conn)
    rules_exist = table_exists(conn, "class_offering_git_learning_bindings")
    # Two passes avoid UNIQUE(offering,session,material) collisions in cycles and
    # keep row IDs, blurbs, manual additions and ordering exactly intact.
    for source in moves:
        if list_exists:
            conn.execute("UPDATE class_offering_learning_materials SET session_id=? WHERE class_offering_id=? AND session_id=?",
                         (-source, offering_id, source))
        if rules_exist:
            conn.execute("UPDATE class_offering_git_learning_bindings SET session_id=? WHERE class_offering_id=? AND session_id=?",
                         (-source, offering_id, source))
    for source, target in moves.items():
        if list_exists:
            conn.execute("UPDATE class_offering_learning_materials SET session_id=? WHERE class_offering_id=? AND session_id=?",
                         (target, offering_id, -source))
        if rules_exist:
            conn.execute("UPDATE class_offering_git_learning_bindings SET session_id=? WHERE class_offering_id=? AND session_id=?",
                         (target, offering_id, -source))
        conn.execute("UPDATE class_offering_sessions SET learning_material_id=? WHERE class_offering_id=? AND id=?",
                     (primaries.get(source), offering_id, target))
    return {"moved_count": len(moves)}



def set_blurb(conn, row_id: int, blurb: str, status: str = "ready") -> None:
    conn.execute(
        "UPDATE class_offering_learning_materials SET ai_blurb = ?, ai_blurb_status = ?, updated_at = ? WHERE id = ?",
        (str(blurb or "")[:AI_BLURB_MAX_CHARS], status, _now(), int(row_id)),
    )


def attach_learning_material_counts(
    conn, class_offering_id: int, session_items: list[dict], offering_data: dict, *, user=None,
) -> set[int] | None:
    """Attach lesson and home counts, and return readable primary IDs for student timelines."""
    rows = conn.execute(
        "SELECT session_id, material_id FROM class_offering_learning_materials WHERE class_offering_id = ?",
        (class_offering_id,),
    ).fetchall() if has_material_bindings_table(conn) else []
    grouped: dict[int, set[int]] = {}
    for row in rows:
        grouped.setdefault(int(row["session_id"]), set()).add(int(row["material_id"]))

    targets = [
        (int(session.get("id") or 0), session, "learning_material_id", "learning_material_count")
        for session in session_items
    ]
    targets.append((HOME_SESSION_ID, offering_data, "home_learning_material_id", "home_learning_material_count"))
    for session_id, item, material_key, _ in targets:
        try:
            primary = int(item.get(material_key) or 0)
        except (TypeError, ValueError):
            primary = 0
        if primary:
            grouped.setdefault(session_id, set()).add(primary)

    allowed = None
    if user and user.get("role") == "student":
        allowed = set()
        material_ids = sorted({
            material_id for session_id, *_ in targets for material_id in grouped.get(session_id, ())
        })
        if material_ids:
            placeholders = ",".join("?" for _ in material_ids)
            materials = conn.execute(
                f"SELECT * FROM course_materials WHERE id IN ({placeholders})", material_ids,
            ).fetchall()
            access_context = _student_material_read_context(conn, user, materials)
            access_cache: dict[int, bool] = {}
            for material in materials:
                if not is_git_internal_material_path(material["material_path"]) and _can_read_material_preview(
                    conn, material, resolve_render_target(conn, material), user, access_cache, access_context,
                ):
                    allowed.add(int(material["id"]))
    for session_id, item, _, count_key in targets:
        material_ids = grouped.get(session_id, set())
        item[count_key] = len(material_ids if allowed is None else material_ids & allowed)
    return allowed


def _clean_blurb(text: str) -> str:
    cleaned = str(text or "").strip()
    # 去掉引号/书名号/常见结尾标点，压成一行。
    cleaned = cleaned.replace("\n", " ").replace("\r", " ").strip()
    for ch in ("“", "”", "\"", "'", "「", "」", "《", "》"):
        cleaned = cleaned.replace(ch, "")
    cleaned = cleaned.strip().rstrip("。.!！；;，,")
    return cleaned[:AI_BLURB_MAX_CHARS].strip()


async def generate_material_blurb(*, name: str, type_label: str, material_path: str) -> str:
    """调用快速版 AI 生成一句话介绍（≤20 字）。失败返回空串（调用方降级）。"""
    system_prompt = (
        "你是课程材料速记助手。请为一份课堂学习材料写一句不超过20个汉字的中文简介，"
        "概括它的内容或用途。只输出这一句话，不要引号、不要书名号、不要结尾标点。"
    )
    user_message = (
        f"材料名称：{name}\n"
        f"材料类型：{type_label or '文档'}\n"
        f"材料路径：{material_path or ''}\n"
        "请用一句不超过20字的话介绍它。"
    )
    payload = {
        "system_prompt": system_prompt,
        "messages": [],
        "new_message": user_message,
        "model_capability": "standard",
        "task_type": "fast_text_response",
        "web_search_enabled": False,
        "response_format": "text",
        "task_priority": "default",
        "task_label": "session-material:blurb",
    }
    try:
        response = await ai_client.post("/api/ai/chat", json=payload, timeout=20.0)
        response.raise_for_status()
        data = response.json()
        return _clean_blurb(str(data.get("response_text") or ""))
    except Exception:
        return ""
