"""Private-message reporting workflow: inspect context, bundle evidence, notify superadmin & teachers once."""
from __future__ import annotations

import asyncio
from datetime import datetime
import io
import json
from typing import Any, Optional
from urllib.parse import quote

from starlette.datastructures import UploadFile as StarletteUploadFile

from ..database import get_db_connection
from ..db.connection import execute_insert_returning_id
from .file_service import bind_global_file_references, store_file_object_globally
from .message_center_service import (
    AI_ASSISTANT_ROLE,
    MESSAGE_CATEGORY_APP_FEEDBACK,
    _build_notification_payload,
    _ensure_user_identity,
    _insert_notification_if_allowed,
    _is_blocked,
    _load_private_message_attachments,
    _resolve_contact,
    _safe_int,
    _serialize_private_message,
    _truncate_text,
    build_actor_display_name,
    build_conversation_key,
    ensure_private_message_attachment_schema,
    list_super_admin_teachers,
)

REPORT_MAX_EXTRA_FILES = 8
REPORT_MAX_EXTRA_FILE_BYTES = 50 * 1024 * 1024
REPORT_MAX_DESCRIPTION_LENGTH = 4000
REPORT_MAX_SELECTED_MESSAGES = 50
REPORT_MAX_SELECTED_ATTACHMENTS = 20
REPORT_MAX_FILENAME_LENGTH = 240

REPORT_REASON_OPTIONS: tuple[dict[str, str], ...] = (
    {"value": "harassment", "label": "骚扰或辱骂"},
    {"value": "spam", "label": "垃圾广告 / 刷屏"},
    {"value": "inappropriate", "label": "不当内容 / 违规材料"},
    {"value": "impersonation", "label": "冒充身份 / 欺诈"},
    {"value": "academic", "label": "违规作弊 / 异常交易"},
    {"value": "other", "label": "其他问题"},
)
REPORT_REASON_MAP = {item["value"]: item["label"] for item in REPORT_REASON_OPTIONS}


def _now_iso() -> str:
    return datetime.now().isoformat()


def _normalize_filename(filename: str | None, fallback: str = "evidence-file") -> str:
    cleaned = str(filename or "").strip().replace("\\", "/").rsplit("/", 1)[-1]
    if not cleaned:
        return fallback
    return cleaned[:REPORT_MAX_FILENAME_LENGTH]


def _format_size(size: int) -> str:
    value = max(0, int(size or 0))
    if value < 1024:
        return f"{value} B"
    if value < 1024 * 1024:
        return f"{value / 1024:.1f}".rstrip("0").rstrip(".") + " KB"
    return f"{value / (1024 * 1024):.1f}".rstrip("0").rstrip(".") + " MB"


def _load_reported_user_status(conn, contact: dict[str, Any], current_identity: str) -> dict[str, Any]:
    role = str(contact.get("role") or "").strip().lower()
    user_pk = _safe_int(contact.get("user_pk"))
    class_name = ""
    student_id_number = ""
    course_name = ""
    account_status_label = "正常"
    avatar_url = ""

    if role == "student" and user_pk is not None:
        row = conn.execute(
            """
            SELECT s.id, s.name, s.student_id_number,
                   COALESCE(s.enrollment_status, 'active') AS enrollment_status,
                   c.name AS class_name
            FROM students s
            LEFT JOIN classes c ON c.id = s.class_id
            WHERE s.id = ?
            LIMIT 1
            """,
            (user_pk,),
        ).fetchone()
        if row:
            class_name = str(row["class_name"] or "")
            student_id_number = str(row["student_id_number"] or "")
            status_val = str(row["enrollment_status"] or "active")
            status_labels = {
                "active": "在读正常",
                "wanderer": "散修账号",
                "inactive": "已停用",
                "graduated": "已毕业",
            }
            account_status_label = status_labels.get(status_val, status_val)
        avatar_url = f"/api/profile/avatar?role=student&user_id={user_pk}"
    elif role == "teacher" and user_pk is not None:
        row = conn.execute(
            """
            SELECT id, name, COALESCE(is_active, 1) AS is_active,
                   COALESCE(is_super_admin, 0) AS is_super_admin
            FROM teachers
            WHERE id = ?
            LIMIT 1
            """,
            (user_pk,),
        ).fetchone()
        if row:
            if not int(row["is_active"] or 0):
                account_status_label = "已停用"
            elif int(row["is_super_admin"] or 0):
                account_status_label = "在职教师（管理员）"
            else:
                account_status_label = "在职教师"
        avatar_url = f"/api/profile/avatar?role=teacher&user_id={user_pk}"

    scope = _safe_int(contact.get("class_offering_id"))
    if scope is not None:
        offering = conn.execute(
            """
            SELECT c.name AS course_name, cl.name AS class_name
            FROM class_offerings o
            JOIN courses c ON c.id = o.course_id
            JOIN classes cl ON cl.id = o.class_id
            WHERE o.id = ?
            LIMIT 1
            """,
            (scope,),
        ).fetchone()
        if offering:
            course_name = str(offering["course_name"] or "")
            if not class_name:
                class_name = str(offering["class_name"] or "")

    return {
        "identity": str(contact["identity"]),
        "role": role,
        "role_label": "学生" if role == "student" else ("教师" if role == "teacher" else role),
        "user_pk": user_pk,
        "display_name": str(contact.get("display_name") or "联系人"),
        "subtitle": str(contact.get("subtitle") or ""),
        "class_name": class_name,
        "course_name": course_name,
        "student_id_number": student_id_number,
        "account_status_label": account_status_label,
        "avatar_url": avatar_url,
        "is_blocked": _is_blocked(conn, current_identity, str(contact["identity"])),
        "is_blocked_by_contact": _is_blocked(conn, str(contact["identity"]), current_identity),
    }


def _query_student_class_teachers(conn, student_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT DISTINCT t.id, t.name, COALESCE(t.is_super_admin, 0) AS is_super_admin
        FROM teachers t
        WHERE COALESCE(t.is_active, 1) = 1
          AND (
              t.id IN (
                  SELECT o.teacher_id
                  FROM students s
                  JOIN class_offerings o ON (
                      o.class_id = s.class_id
                      OR EXISTS (
                          SELECT 1 FROM class_offering_class_links cocl
                          WHERE cocl.offering_id = o.id AND cocl.class_id = s.class_id
                      )
                  )
                  WHERE s.id = ?
              )
              OR t.id IN (
                  SELECT c.created_by_teacher_id
                  FROM students s
                  JOIN classes c ON c.id = s.class_id
                  WHERE s.id = ? AND c.created_by_teacher_id IS NOT NULL
              )
          )
        ORDER BY t.id ASC
        """,
        (int(student_id), int(student_id)),
    ).fetchall()
    return [
        {
            "id": int(row["id"]),
            "name": str(row["name"] or ""),
            "is_super_admin": bool(int(row["is_super_admin"] or 0)),
        }
        for row in rows
    ]


def resolve_private_report_recipients(
    conn,
    *,
    reporter: dict,
    reported_contact: dict[str, Any],
    class_offering_id: Optional[int],
) -> list[dict[str, Any]]:
    """Resolve superadmins + relevant teachers, deduplicating by teacher.id so same person gets one delivery."""
    by_id: dict[int, dict[str, Any]] = {}

    def register(teacher_id: int, name: str, *, is_super_admin: bool, role_tag: str) -> None:
        entry = by_id.get(teacher_id)
        if entry is None:
            entry = {
                "id": teacher_id,
                "name": name,
                "display_name": build_actor_display_name(name, "teacher"),
                "is_super_admin": bool(is_super_admin),
                "roles": [],
            }
            by_id[teacher_id] = entry
        if is_super_admin:
            entry["is_super_admin"] = True
        if name and not entry["name"]:
            entry["name"] = name
            entry["display_name"] = build_actor_display_name(name, "teacher")
        if role_tag not in entry["roles"]:
            entry["roles"].append(role_tag)

    # 1. All active super admins
    for admin in list_super_admin_teachers(conn):
        register(int(admin["id"]), str(admin.get("name") or ""), is_super_admin=True, role_tag="super_admin")

    # 2. Relevant classroom / class teachers
    normalized_scope = _safe_int(class_offering_id)
    if normalized_scope is not None:
        offering_teacher = conn.execute(
            """
            SELECT t.id, t.name, COALESCE(t.is_super_admin, 0) AS is_super_admin
            FROM class_offerings o
            JOIN teachers t ON t.id = o.teacher_id
            WHERE o.id = ?
              AND COALESCE(t.is_active, 1) = 1
            LIMIT 1
            """,
            (normalized_scope,),
        ).fetchone()
        if offering_teacher:
            register(
                int(offering_teacher["id"]),
                str(offering_teacher["name"] or ""),
                is_super_admin=bool(int(offering_teacher["is_super_admin"] or 0)),
                role_tag="teacher",
            )

    reported_role = str(reported_contact.get("role") or "").strip().lower()
    reported_pk = _safe_int(reported_contact.get("user_pk"))
    if reported_role == "student" and reported_pk is not None:
        for teacher in _query_student_class_teachers(conn, reported_pk):
            register(teacher["id"], teacher["name"], is_super_admin=teacher["is_super_admin"], role_tag="teacher")

    reporter_pk, reporter_role, _ = _ensure_user_identity(reporter)
    if reporter_role == "student":
        for teacher in _query_student_class_teachers(conn, reporter_pk):
            register(teacher["id"], teacher["name"], is_super_admin=teacher["is_super_admin"], role_tag="teacher")
    elif reporter_role == "teacher" and normalized_scope is None:
        # When a teacher reports a student without scope, ensure the reporter teacher's own superadmins still get notified,
        # and avoid redundantly notifying the reporter about their own report unless they are the only recipient.
        pass

    # Exclude the reported teacher themselves when there is at least one other recipient.
    if reported_role == "teacher" and reported_pk is not None and len(by_id) > 1 and reported_pk in by_id:
        by_id.pop(reported_pk, None)

    # Also avoid sending a redundant "someone submitted a report" inbox alert to the reporter teacher
    # if other superadmin/teacher recipients exist (reporter can always see their own report in feedback list).
    if reporter_role == "teacher" and len(by_id) > 1 and reporter_pk in by_id:
        by_id.pop(reporter_pk, None)

    recipients: list[dict[str, Any]] = []
    for item in sorted(by_id.values(), key=lambda entry: (0 if entry["is_super_admin"] else 1, entry["id"])):
        has_admin = "super_admin" in item["roles"]
        has_teacher = "teacher" in item["roles"]
        if has_admin and has_teacher:
            role_label = "超管 / 任课教师"
        elif has_admin:
            role_label = "超管"
        else:
            role_label = "任课教师"
        recipients.append({**item, "role_label": role_label})
    return recipients


def get_private_message_report_context(
    conn,
    user: dict,
    *,
    contact_identity: str,
    class_offering_id: Optional[int] = None,
    limit: int = 80,
) -> dict[str, Any]:
    _, _, current_identity = _ensure_user_identity(user)
    contact = _resolve_contact(
        conn,
        user=user,
        contact_identity=contact_identity,
        class_offering_id=class_offering_id,
    )
    if not contact:
        raise ValueError("未找到该联系人")
    if contact["identity"] == current_identity:
        raise ValueError("不能举报自己")
    if str(contact.get("role") or "") == AI_ASSISTANT_ROLE:
        raise ValueError("AI 助教不支持举报，如有问题请使用问题反馈")

    ensure_private_message_attachment_schema(conn)
    normalized_scope = _safe_int(contact.get("class_offering_id"))
    if normalized_scope is None:
        normalized_scope = _safe_int(class_offering_id)
    conversation_key = build_conversation_key(current_identity, contact["identity"], normalized_scope)

    total_row = conn.execute(
        "SELECT COUNT(*) AS cnt FROM private_messages WHERE conversation_key = ?",
        (conversation_key,),
    ).fetchone()
    total_message_count = int(total_row["cnt"] or 0) if total_row else 0

    rows = conn.execute(
        """
        SELECT *
        FROM (
            SELECT *
            FROM private_messages
            WHERE conversation_key = ?
            ORDER BY created_at DESC, id DESC
            LIMIT ?
        ) recent
        ORDER BY created_at ASC, id ASC
        """,
        (conversation_key, max(1, min(int(limit), 150))),
    ).fetchall()
    attachments_by_message = _load_private_message_attachments(conn, [int(row["id"]) for row in rows])
    serialized_messages = [
        _serialize_private_message(
            row,
            current_identity=current_identity,
            blocked_identities=set(),
            attachments_by_message=attachments_by_message,
        )
        for row in rows
    ]

    flat_attachments: list[dict[str, Any]] = []
    for msg in serialized_messages:
        for att in msg.get("attachments") or []:
            flat_attachments.append({
                **att,
                "message_id": msg["id"],
                "sender_display_name": msg["sender_display_name"],
                "created_at": msg["created_at"],
            })

    reported_status = _load_reported_user_status(conn, contact, current_identity)
    reported_status["total_message_count"] = total_message_count
    reported_status["recent_message_count"] = len(serialized_messages)
    reported_status["class_offering_id"] = normalized_scope

    recipients = resolve_private_report_recipients(
        conn,
        reporter=user,
        reported_contact=contact,
        class_offering_id=normalized_scope,
    )

    return {
        "reported_user": reported_status,
        "conversation_key": conversation_key,
        "class_offering_id": normalized_scope,
        "messages": serialized_messages,
        "attachments": flat_attachments,
        "recipients": recipients,
        "reason_options": list(REPORT_REASON_OPTIONS),
        "limits": {
            "max_extra_files": REPORT_MAX_EXTRA_FILES,
            "max_extra_file_bytes": REPORT_MAX_EXTRA_FILE_BYTES,
            "max_description_length": REPORT_MAX_DESCRIPTION_LENGTH,
            "max_selected_messages": REPORT_MAX_SELECTED_MESSAGES,
            "max_selected_attachments": REPORT_MAX_SELECTED_ATTACHMENTS,
        },
    }


def _parse_id_list(raw_value: Any, *, max_count: int) -> list[int]:
    if raw_value is None or raw_value == "":
        return []
    parsed: Any = raw_value
    if isinstance(raw_value, str):
        stripped = raw_value.strip()
        if not stripped:
            return []
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            parsed = [part.strip() for part in stripped.split(",") if part.strip()]
    if not isinstance(parsed, (list, tuple)):
        return []
    seen: set[int] = set()
    ids: list[int] = []
    for item in parsed:
        val = _safe_int(item)
        if val is not None and val > 0 and val not in seen:
            seen.add(val)
            ids.append(val)
            if len(ids) >= max_count:
                break
    return ids


async def _prepare_extra_files(files: list[StarletteUploadFile]) -> list[dict[str, Any]]:
    if len(files) > REPORT_MAX_EXTRA_FILES:
        raise ValueError(f"补充材料最多上传 {REPORT_MAX_EXTRA_FILES} 个文件")
    prepared: list[dict[str, Any]] = []
    for upload in files:
        filename = _normalize_filename(upload.filename)
        content = await upload.read(REPORT_MAX_EXTRA_FILE_BYTES + 1)
        if not content:
            raise ValueError(f"文件「{filename}」内容为空")
        if len(content) > REPORT_MAX_EXTRA_FILE_BYTES:
            raise ValueError(f"文件「{filename}」超过 50MB 限制")
        stored = await asyncio.to_thread(store_file_object_globally, io.BytesIO(content))
        file_hash = str(stored["hash"])
        mime_type = (upload.content_type or "application/octet-stream").split(";", 1)[0].strip().lower() or "application/octet-stream"
        prepared.append({
            "file_hash": file_hash,
            "original_filename": filename,
            "file_size": len(content),
            "mime_type": mime_type,
        })
    return prepared


def _commit_private_message_report_sync(
    user: dict,
    *,
    contact_identity: str,
    class_offering_id: Optional[int],
    reason_category: str,
    description: str,
    selected_message_ids: list[int],
    selected_attachment_ids: list[int],
    prepared_extra_files: list[dict[str, Any]],
) -> dict[str, Any]:
    reporter_pk, reporter_role, current_identity = _ensure_user_identity(user)
    normalized_reason = str(reason_category or "other").strip().lower()
    if normalized_reason not in REPORT_REASON_MAP:
        normalized_reason = "other"
    reason_label = REPORT_REASON_MAP[normalized_reason]
    cleaned_description = str(description or "").strip()
    if len(cleaned_description) > REPORT_MAX_DESCRIPTION_LENGTH:
        raise ValueError(f"补充说明不能超过 {REPORT_MAX_DESCRIPTION_LENGTH} 字")

    with get_db_connection() as conn:
        contact = _resolve_contact(
            conn,
            user=user,
            contact_identity=contact_identity,
            class_offering_id=class_offering_id,
        )
        if not contact:
            raise ValueError("未找到该联系人")
        if contact["identity"] == current_identity:
            raise ValueError("不能举报自己")
        if str(contact.get("role") or "") == AI_ASSISTANT_ROLE:
            raise ValueError("AI 助教不支持举报")

        ensure_private_message_attachment_schema(conn)
        normalized_scope = _safe_int(contact.get("class_offering_id"))
        if normalized_scope is None:
            normalized_scope = _safe_int(class_offering_id)
        conversation_key = build_conversation_key(current_identity, contact["identity"], normalized_scope)

        # Verify selected messages belong strictly to this conversation.
        selected_messages: list[Any] = []
        if selected_message_ids:
            placeholders = ",".join("?" for _ in selected_message_ids)
            selected_messages = conn.execute(
                f"""
                SELECT *
                FROM private_messages
                WHERE conversation_key = ?
                  AND id IN ({placeholders})
                ORDER BY created_at ASC, id ASC
                """,
                (conversation_key, *selected_message_ids),
            ).fetchall()

        # Verify selected attachments belong strictly to messages in this conversation.
        selected_attachments: list[Any] = []
        if selected_attachment_ids:
            placeholders = ",".join("?" for _ in selected_attachment_ids)
            selected_attachments = conn.execute(
                f"""
                SELECT pma.id, pma.message_id, pma.file_hash, pma.original_filename,
                       pma.file_size, pma.mime_type
                FROM private_message_attachments pma
                JOIN private_messages pm ON pm.id = pma.message_id
                WHERE pm.conversation_key = ?
                  AND pma.id IN ({placeholders})
                ORDER BY pma.id ASC
                """,
                (conversation_key, *selected_attachment_ids),
            ).fetchall()

        if not cleaned_description and not selected_messages and not selected_attachments and not prepared_extra_files:
            raise ValueError("请至少填写补充说明、勾选相关对话或上传证据材料")

        reported_status = _load_reported_user_status(conn, contact, current_identity)
        recipients = resolve_private_report_recipients(
            conn,
            reporter=user,
            reported_contact=contact,
            class_offering_id=normalized_scope,
        )
        if not recipients:
            raise ValueError("当前暂无可接收举报的管理员或教师")

        # Build structured, readable evidence report description.
        lines: list[str] = [
            "【被举报人信息】",
            f"- 姓名：{reported_status['display_name']}（{reported_status['role_label']}）",
        ]
        if reported_status["class_name"]:
            lines.append(f"- 班级：{reported_status['class_name']}")
        if reported_status["course_name"]:
            lines.append(f"- 课程：{reported_status['course_name']}")
        if reported_status["student_id_number"]:
            lines.append(f"- 学号：{reported_status['student_id_number']}")
        lines.append(f"- 账号状态：{reported_status['account_status_label']}")
        lines.append(f"- 拉黑状态：{'已拉黑对方' if reported_status['is_blocked'] else '未拉黑'}")
        lines.append(f"- 举报类型：{reason_label}")

        if cleaned_description:
            lines.extend(["", "【补充说明】", cleaned_description])

        if selected_messages:
            msg_att_map = _load_private_message_attachments(conn, [int(row["id"]) for row in selected_messages])
            lines.extend(["", f"【附带私信记录（{len(selected_messages)} 条）】"])
            for row in selected_messages:
                ts = str(row["created_at"] or "")[:19].replace("T", " ")
                sender = str(row["sender_display_name"] or row["sender_identity"] or "")
                body = str(row["content"] or "").strip()
                atts = msg_att_map.get(int(row["id"]), [])
                att_note = f" [附件: {', '.join(a['name'] for a in atts)}]" if atts else ""
                lines.append(f"[{ts}] {sender}：{body or '(仅附件)'}{att_note}")

        evidence_files: list[dict[str, Any]] = []
        seen_hashes: set[str] = set()
        for row in selected_attachments:
            fh = str(row["file_hash"] or "").strip()
            if not fh or fh in seen_hashes:
                continue
            seen_hashes.add(fh)
            evidence_files.append({
                "file_hash": fh,
                "original_filename": _normalize_filename(row["original_filename"], "chat-attachment"),
                "file_size": int(row["file_size"] or 0),
                "mime_type": str(row["mime_type"] or "application/octet-stream"),
                "source": "会话原附件",
            })
        for item in prepared_extra_files:
            fh = item["file_hash"]
            if fh in seen_hashes:
                continue
            seen_hashes.add(fh)
            evidence_files.append({
                **item,
                "source": "额外补充材料",
            })

        if evidence_files:
            lines.extend(["", f"【附带证据材料（{len(evidence_files)} 个）】"])
            for idx, item in enumerate(evidence_files, 1):
                lines.append(f"{idx}. [{item['source']}] {item['original_filename']}（{_format_size(item['file_size'])}）")

        full_description = "\n".join(lines)[:4950]
        title = _truncate_text(f"私信举报：{reported_status['display_name']}（{reason_label}）", 180)
        page_url = (
            f"/manage/me/private?contact={quote(contact['identity'])}"
            if reporter_role == "teacher"
            else f"/profile?section=private&contact={quote(contact['identity'])}"
        )
        if normalized_scope is not None:
            page_url += f"&scope={normalized_scope}"

        reporter_name = str(user.get("name") or "").strip() or build_actor_display_name("", reporter_role)
        timestamp = _now_iso()

        if evidence_files:
            bind_global_file_references(conn, [item["file_hash"] for item in evidence_files])

        feedback_id = execute_insert_returning_id(
            conn,
            """
            INSERT INTO app_feedback (
                user_id, user_role, user_name, feedback_type, section, title, description, page_url, status, created_at, updated_at
            )
            VALUES (?, ?, ?, 'report', '私信举报', ?, ?, ?, 'pending', ?, ?)
            """,
            (
                str(reporter_pk),
                reporter_role,
                reporter_name,
                title,
                full_description,
                page_url,
                timestamp,
                timestamp,
            ),
        )

        if evidence_files:
            for item in evidence_files:
                conn.execute(
                    """
                    INSERT INTO app_feedback_attachments (
                        feedback_id, file_hash, original_filename, file_size, mime_type, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        feedback_id,
                        item["file_hash"],
                        item["original_filename"],
                        int(item["file_size"]),
                        item["mime_type"],
                        timestamp,
                    ),
                )

        preview_parts = [
            "私信举报",
            f"被举报人：{reported_status['display_name']}",
            reason_label,
        ]
        if selected_messages:
            preview_parts.append(f"{len(selected_messages)} 条对话")
        if evidence_files:
            preview_parts.append(f"{len(evidence_files)} 个材料")
        if cleaned_description:
            preview_parts.append(_truncate_text(cleaned_description, 80))

        notification_count = 0
        for recipient in recipients:
            target = "/manage/system/feedback" if recipient["is_super_admin"] else "/dashboard"
            payload = _build_notification_payload(
                recipient_role="teacher",
                recipient_user_pk=int(recipient["id"]),
                category=MESSAGE_CATEGORY_APP_FEEDBACK,
                severity="important",
                title=f"{reporter_name} 提交了私信举报：{reported_status['display_name']}",
                body_preview=" | ".join(preview_parts),
                actor_role=reporter_role,
                actor_user_pk=reporter_pk,
                actor_display_name=reporter_name,
                link_url=f"{target}?feedback_id={feedback_id}",
                class_offering_id=normalized_scope,
                ref_type=MESSAGE_CATEGORY_APP_FEEDBACK,
                ref_id=str(feedback_id),
                metadata={
                    "feedback_id": int(feedback_id),
                    "feedback_type": "report",
                    "feedback_type_label": "私信举报",
                    "section": "私信举报",
                    "reported_identity": reported_status["identity"],
                    "reported_name": reported_status["display_name"],
                    "reason_category": normalized_reason,
                    "selected_message_count": len(selected_messages),
                    "attachment_count": len(evidence_files),
                },
                created_at=timestamp,
            )
            notification_count += 1 if _insert_notification_if_allowed(conn, payload) else 0

        conn.commit()
        return {
            "status": "success",
            "feedback_id": int(feedback_id),
            "recipient_count": notification_count,
            "recipients": recipients,
            "attachment_count": len(evidence_files),
            "selected_message_count": len(selected_messages),
            "message": f"举报已提交，已通知 {notification_count} 位相关教师/管理员。",
        }


async def submit_private_message_report(
    user: dict,
    *,
    contact_identity: str,
    class_offering_id: Optional[int],
    reason_category: str = "other",
    description: str = "",
    selected_message_ids: Any = None,
    selected_attachment_ids: Any = None,
    extra_files: list[StarletteUploadFile] | None = None,
) -> dict[str, Any]:
    parsed_message_ids = _parse_id_list(selected_message_ids, max_count=REPORT_MAX_SELECTED_MESSAGES)
    parsed_attachment_ids = _parse_id_list(selected_attachment_ids, max_count=REPORT_MAX_SELECTED_ATTACHMENTS)
    prepared_extra_files = await _prepare_extra_files(extra_files or [])
    return await asyncio.to_thread(
        _commit_private_message_report_sync,
        user,
        contact_identity=contact_identity,
        class_offering_id=class_offering_id,
        reason_category=reason_category,
        description=description,
        selected_message_ids=parsed_message_ids,
        selected_attachment_ids=parsed_attachment_ids,
        prepared_extra_files=prepared_extra_files,
    )
