import asyncio
import json
import math
import uuid
import hashlib
import shutil
import aiofiles
from datetime import datetime
from urllib.parse import quote, urlsplit

# 导入聊天管理器和 json
from fastapi import WebSocket, status, WebSocketDisconnect, UploadFile, File, Form, APIRouter, HTTPException, Depends, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

from ..config import UPLOAD_CHUNK_SIZE_BYTES, CHUNKED_UPLOADS_DIR
from ..dependencies import verify_token, get_current_user, get_current_teacher, normalize_ip
# 导入聊天管理器
from ..services.offering_membership_service import student_belongs_to_offering
from ..services.chat_handler import (
    load_older_history_payload,
    manager,
    row_to_chat_message,
    save_chat_message,
)

from typing import Optional
from pathlib import Path

from ..database import get_db_connection
from ..db.connection import execute_insert_returning_id
from ..time_utils import local_now
from ..services.discussion_ai_service import (
    DISCUSSION_AI_ASSISTANT_NAME,
    DISCUSSION_REPLY_FALLBACK,
    DISCUSSION_AI_USER_ID,
    contains_discussion_ai_mention,
    record_alias_switch_activity,
    record_message_activity,
    stream_discussion_ai_reply,
)
from ..services.discussion_mood_service import (
    get_discussion_mood_payload,
    schedule_discussion_mood_refresh_soon,
)
from ..services.discussion_attachment_service import (
    DISCUSSION_ATTACHMENT_MAX_BYTES,
    MAX_DISCUSSION_ATTACHMENTS_PER_MESSAGE,
    create_discussion_attachment,
    ensure_discussion_attachment_file_payload,
    resolve_discussion_attachment_payloads,
)
from ..services.emoji_service import increment_emoji_usage, resolve_custom_emoji_payloads
from ..services.file_service import (
    bind_global_file_references,
    count_global_file_references,
    delete_global_file,
    global_file_write_path,
    get_file_lock,
    resolve_global_file_path,
    save_file_globally,
    stream_file,
)
from ..services.download_policy import apply_download_policy, ensure_download_allowed
from ..services.resource_access_service import (
    build_course_file_scope,
    can_manage_scoped_resource,
    can_read_scoped_resource,
    ensure_classroom_access as ensure_scoped_classroom_access,
    ensure_scoped_resource_access,
    is_super_admin_teacher,
)
from ..services.message_center_service import create_discussion_mention_notifications
from ..services.runtime_metrics_service import (
    record_websocket_connect,
    record_websocket_disconnect,
    record_websocket_error,
    record_websocket_received,
    record_websocket_sent,
)
from ..services.submission_preview_service import (
    build_submission_file_preview_payload,
    ensure_submission_file_access,
    serialize_submission_file_row,
    _resolve_file_path,
)
from ..services.submission_file_safety import (
    submission_download_media_type,
    submission_inline_response_params,
    untrusted_file_headers,
)
from ..services.submission_image_variants import (
    VARIANT_MIME_TYPE as IMAGE_VARIANT_MIME_TYPE,
    VARIANT_MIME_TYPES as IMAGE_VARIANT_MIME_TYPES,
    negotiate_variant_format,
    normalize_variant as normalize_image_variant,
    resolve_submission_image_variant,
)
from ..services.rate_limit_service import (
    RateLimitExceededError,
    build_rate_limit_window_start,
    calculate_retry_after_seconds,
)

# --- 新增：专门针对 Windows 系统的并发保护限流器 ---
# 允许同时最多 80 个物理读取流，既能打满内网千兆带宽，又能完美避开 Windows 文件句柄上限崩溃
windows_io_semaphore = asyncio.Semaphore(80)
DISCUSSION_MESSAGE_RATE_LIMIT = 10
DISCUSSION_MESSAGE_RATE_WINDOW_SECONDS = 60


def _ensure_classroom_access_for_user(conn, class_offering_id: int, user: Optional[dict]):
    return ensure_scoped_classroom_access(conn, class_offering_id, user)


def _load_discussion_mood_for_user(class_offering_id: int, user: dict) -> dict:
    with get_db_connection() as conn:
        _ensure_classroom_access_for_user(conn, class_offering_id, user)
        return get_discussion_mood_payload(conn, class_offering_id)


def _ensure_course_file_access(conn, file_row, user: Optional[dict]):
    ensure_scoped_resource_access(conn, file_row, user)


def _ensure_course_file_manage(conn, file_row, user: Optional[dict]):
    ensure_scoped_resource_access(conn, file_row, user, manage=True)


def _normalize_shared_file_description(raw_description: object) -> str:
    description = str(raw_description or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    return description[:5000]


def _normalize_shared_file_original_link(raw_link: object) -> str:
    normalized = str(raw_link or "").strip()
    if not normalized:
        return ""
    if len(normalized) > 2048:
        raise HTTPException(status_code=400, detail="原始链接长度不能超过 2048 个字符")

    parsed = urlsplit(normalized)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise HTTPException(status_code=400, detail="原始链接仅支持 http 或 https 地址")

    return normalized


def _update_course_file_metadata(
    conn,
    *,
    file_id: int,
    user: dict,
    description: str | None = None,
    original_link: str | None = None,
):
    file_row = conn.execute(
        """
        SELECT cf.*, c.created_by_teacher_id
        FROM course_files cf
        JOIN courses c ON cf.course_id = c.id
        WHERE cf.id = ?
        """,
        (file_id,),
    ).fetchone()
    if not file_row:
        raise HTTPException(status_code=404, detail="文件不存在或无操作权限")

    _ensure_course_file_manage(conn, file_row, user)

    normalized_description = (
        _normalize_shared_file_description(description)
        if description is not None
        else str(file_row["description"] or "")
    )
    normalized_original_link = (
        _normalize_shared_file_original_link(original_link)
        if original_link is not None
        else str(file_row["original_link"] or "")
    )

    conn.execute(
        "UPDATE course_files SET description = ?, original_link = ? WHERE id = ?",
        (normalized_description, normalized_original_link, file_id),
    )
    return {
        "id": int(file_row["id"]),
        "course_id": int(file_row["course_id"]),
        "file_name": str(file_row["file_name"] or ""),
        "description": normalized_description,
        "original_link": normalized_original_link,
    }


def _build_discussion_quote_payload(message_payload: dict | None) -> Optional[dict]:
    if not isinstance(message_payload, dict):
        return None

    quote_payload = {
        "id": message_payload.get("id"),
        "user_id": message_payload.get("user_id"),
        "sender": message_payload.get("sender") or "课堂成员",
        "role": message_payload.get("role") or "student",
        "message": message_payload.get("message") or "",
        "timestamp": message_payload.get("timestamp") or "",
        "logged_at": message_payload.get("logged_at"),
        "message_type": message_payload.get("message_type") or "text",
    }
    if message_payload.get("custom_emojis"):
        quote_payload["custom_emojis"] = message_payload.get("custom_emojis")
    if message_payload.get("attachments"):
        quote_payload["attachments"] = message_payload.get("attachments")
    return quote_payload


def _load_discussion_quote_payload(conn, class_offering_id: int, quote_message_id: object) -> Optional[dict]:
    try:
        normalized_id = int(quote_message_id)
    except (TypeError, ValueError):
        return None
    if normalized_id <= 0:
        return None

    row = conn.execute(
        """
        SELECT
            id,
            class_offering_id,
            user_id,
            user_name,
            user_role,
            message,
            timestamp,
            logged_at,
            message_type,
            emoji_payload_json,
            attachments_json,
            quote_message_id,
            quote_payload_json
        FROM chat_logs
        WHERE class_offering_id = ?
          AND id = ?
        LIMIT 1
        """,
        (class_offering_id, normalized_id),
    ).fetchone()
    if row is None:
        return None

    return _build_discussion_quote_payload(row_to_chat_message(row))


def _enforce_discussion_message_rate_limit(conn, *, user_pk: int, user_role: str) -> None:
    now, window_start = build_rate_limit_window_start(window_seconds=DISCUSSION_MESSAGE_RATE_WINDOW_SECONDS)
    rows = conn.execute(
        """
        SELECT id, COALESCE(logged_at, timestamp) AS logged_at_value
        FROM chat_logs
        WHERE user_id = ?
          AND user_role = ?
          AND COALESCE(logged_at, timestamp) >= ?
        ORDER BY COALESCE(logged_at, timestamp) ASC, id ASC
        LIMIT ?
        """,
        (
            str(user_pk),
            str(user_role),
            window_start,
            DISCUSSION_MESSAGE_RATE_LIMIT,
        ),
    ).fetchall()
    if len(rows) < DISCUSSION_MESSAGE_RATE_LIMIT:
        return

    retry_after_seconds = calculate_retry_after_seconds(
        oldest_event_at=rows[0]["logged_at_value"],
        window_seconds=DISCUSSION_MESSAGE_RATE_WINDOW_SECONDS,
        now=now,
    )
    raise RateLimitExceededError(
        "\u53d1\u4fe1\u592a\u9891\u7e41\u7a0d\u540e\u518d\u53d1",
        retry_after_seconds=retry_after_seconds,
    )


def _prepare_discussion_message_context_sync(
    *,
    class_offering_id: int,
    user: dict,
    user_pk: int,
    user_role: str,
    normalized_text: str,
    requested_custom_ids: list,
    requested_attachment_ids: list,
    quote_message_id: Optional[object],
) -> dict:
    with get_db_connection() as conn:
        _ensure_classroom_access_for_user(conn, class_offering_id, user)
        custom_emoji_payloads = resolve_custom_emoji_payloads(
            conn,
            class_offering_id,
            requested_custom_ids,
            user,
        )
        attachment_payloads = resolve_discussion_attachment_payloads(
            conn,
            class_offering_id,
            requested_attachment_ids,
            user,
        )
        quote_payload = _load_discussion_quote_payload(conn, class_offering_id, quote_message_id)

        if normalized_text or custom_emoji_payloads or attachment_payloads or quote_payload:
            _enforce_discussion_message_rate_limit(
                conn,
                user_pk=user_pk,
                user_role=user_role,
            )

    return {
        "custom_emoji_payloads": custom_emoji_payloads,
        "attachment_payloads": attachment_payloads,
        "quote_payload": quote_payload,
    }


def _finalize_discussion_message_sync(
    *,
    class_offering_id: int,
    user: dict,
    requested_unicode_emojis: list,
    custom_emoji_payloads: list[dict],
    normalized_text: str,
    display_name: str,
    stored_message_id: int,
    used_at: str,
) -> None:
    with get_db_connection() as conn:
        increment_emoji_usage(
            conn,
            class_offering_id,
            user,
            requested_unicode_emojis,
            [item["id"] for item in custom_emoji_payloads],
            used_at=used_at,
        )
        try:
            create_discussion_mention_notifications(
                conn,
                class_offering_id=class_offering_id,
                sender_user=user,
                sender_display_name=display_name,
                message_text=normalized_text,
                message_id=stored_message_id,
            )
        except Exception as exc:
            print(f"[MESSAGE_CENTER] discussion mention notify failed: {exc}")
        conn.commit()


def _ensure_websocket_room_access_sync(class_offering_id: int, user: dict, user_pk: int) -> None:
    with get_db_connection() as conn:
        offering = conn.execute(
            "SELECT id, class_id, teacher_id FROM class_offerings WHERE id = ?",
            (class_offering_id,),
        ).fetchone()

        if not offering:
            raise HTTPException(status_code=403, detail="未找到该课堂")

        if user.get("role") == "teacher":
            if int(offering["teacher_id"]) != user_pk:
                raise HTTPException(status_code=403, detail="无权访问当前内容")
            return

        if user.get("role") != "student":
            raise HTTPException(status_code=403, detail="无权访问当前内容")

        student_class = conn.execute(
            """
            SELECT class_id
            FROM students
            WHERE id = ?
              AND COALESCE(enrollment_status, 'active') = 'active'
            """,
            (user_pk,),
        ).fetchone()
        if not student_class or not student_belongs_to_offering(
            conn,
            student_class_id=int(student_class["class_id"] or 0),
            offering=offering,
        ):
            raise HTTPException(status_code=403, detail="无权访问当前内容")


def _discussion_room_recipient_count(class_offering_id: int) -> int:
    return max(1, len(manager.rooms.get(class_offering_id, {})))


def _is_benign_websocket_disconnect_error(exc: Exception) -> bool:
    message = str(exc or "")
    if isinstance(exc, WebSocketDisconnect):
        return True
    benign_fragments = (
        "ClientDisconnected",
        "ConnectionClosedOK",
        "WebSocket is not connected",
        "Cannot call \"send\" once a close message has been sent",
        "close message has been sent",
    )
    return any(fragment in message for fragment in benign_fragments)


async def _broadcast_discussion_payload(class_offering_id: int, payload: dict) -> None:
    await manager.broadcast(class_offering_id, json.dumps(payload, ensure_ascii=False))
    record_websocket_sent(class_offering_id, _discussion_room_recipient_count(class_offering_id))


async def _save_discussion_ai_reply(class_offering_id: int, reply_text: str) -> dict:
    now = local_now()
    return await save_chat_message(class_offering_id, {
        "type": "chat",
        "sender": DISCUSSION_AI_ASSISTANT_NAME,
        "role": "assistant",
        "message": reply_text,
        "message_type": "text",
        "timestamp": now.strftime("%H:%M"),
        "class_offering_id": class_offering_id,
        "user_id": DISCUSSION_AI_USER_ID,
        "logged_at": now.isoformat(),
    })


async def _handle_discussion_ai_mention(
    class_offering_id: int,
    user_pk: int,
    user_role: str,
    caller_display_name: str,
    original_text: str,
    current_message_id: int,
    current_message_attachments: Optional[list[dict]] = None,
    current_quote: Optional[dict] = None,
) -> None:
    stream_id = uuid.uuid4().hex
    started_at = local_now()

    await _broadcast_discussion_payload(class_offering_id, {
        "type": "discussion_ai_stream_start",
        "stream_id": stream_id,
        "sender": DISCUSSION_AI_ASSISTANT_NAME,
        "role": "assistant",
        "message": "",
        "message_type": "text",
        "timestamp": started_at.strftime("%H:%M"),
        "class_offering_id": class_offering_id,
        "user_id": DISCUSSION_AI_USER_ID,
        "logged_at": started_at.isoformat(),
    })

    final_reply = ""
    pending_delta_parts: list[str] = []
    pending_delta_chars = 0
    loop = asyncio.get_running_loop()
    last_delta_flush = loop.time()

    async def flush_pending_delta() -> None:
        nonlocal pending_delta_parts, pending_delta_chars, last_delta_flush
        if not pending_delta_parts:
            return
        delta = "".join(pending_delta_parts)
        pending_delta_parts = []
        pending_delta_chars = 0
        last_delta_flush = loop.time()
        await _broadcast_discussion_payload(class_offering_id, {
            "type": "discussion_ai_stream_delta",
            "stream_id": stream_id,
            "delta": delta,
        })

    try:
        async for event in stream_discussion_ai_reply(
            class_offering_id=class_offering_id,
            user_pk=user_pk,
            user_role=user_role,
            caller_display_name=caller_display_name,
            original_text=original_text,
            current_message_id=current_message_id,
            current_message_attachments=current_message_attachments or [],
            current_quote=current_quote,
        ):
            event_type = str(event.get("event") or "")
            if event_type == "answer_delta":
                delta = str(event.get("delta") or "")
                if not delta:
                    continue
                pending_delta_parts.append(delta)
                pending_delta_chars += len(delta)
                if pending_delta_chars >= 80 or loop.time() - last_delta_flush >= 0.08:
                    await flush_pending_delta()
                continue

            if event_type == "status":
                await _broadcast_discussion_payload(class_offering_id, {
                    "type": "discussion_ai_stream_status",
                    "stream_id": stream_id,
                    "status": str(event.get("status") or ""),
                    "message": str(event.get("message") or ""),
                })
                continue

            if event_type == "error":
                await _broadcast_discussion_payload(class_offering_id, {
                    "type": "discussion_ai_stream_error",
                    "stream_id": stream_id,
                    "message": str(event.get("message") or ""),
                })
                continue

            if event_type == "done":
                final_reply = str(event.get("message") or "")
                break

        await flush_pending_delta()
        if not final_reply.strip():
            final_reply = DISCUSSION_REPLY_FALLBACK

        stored_message = await _save_discussion_ai_reply(class_offering_id, final_reply)
        await _broadcast_discussion_payload(class_offering_id, {
            **stored_message,
            "type": "discussion_ai_stream_done",
            "stream_id": stream_id,
        })
    except Exception as exc:
        print(f"[DISCUSSION_AI] discussion AI stream send failed: {exc}")
        await flush_pending_delta()
        stored_message = await _save_discussion_ai_reply(class_offering_id, DISCUSSION_REPLY_FALLBACK)
        await _broadcast_discussion_payload(class_offering_id, {
            **stored_message,
            "type": "discussion_ai_stream_done",
            "stream_id": stream_id,
        })


async def _process_discussion_chat_message(
    class_offering_id: int,
    user: dict,
    ws_user: dict,
    user_pk: int,
    client_id: str,
    message_text: str,
    requested_custom_ids: Optional[list] = None,
    requested_unicode_emojis: Optional[list] = None,
    requested_attachment_ids: Optional[list] = None,
    quote_message_id: Optional[object] = None,
) -> None:
    normalized_text = str(message_text or "").strip()
    requested_custom_ids = requested_custom_ids or []
    requested_unicode_emojis = requested_unicode_emojis or []
    requested_attachment_ids = requested_attachment_ids or []

    prepared_context = await asyncio.to_thread(
        _prepare_discussion_message_context_sync,
        class_offering_id=class_offering_id,
        user=user,
        user_pk=user_pk,
        user_role=str(ws_user["role"]),
        normalized_text=normalized_text,
        requested_custom_ids=list(requested_custom_ids),
        requested_attachment_ids=list(requested_attachment_ids),
        quote_message_id=quote_message_id,
    )
    custom_emoji_payloads = prepared_context["custom_emoji_payloads"]
    attachment_payloads = prepared_context["attachment_payloads"]
    quote_payload = prepared_context["quote_payload"]

    if not normalized_text and not custom_emoji_payloads and not attachment_payloads and not quote_payload:
        return

    now = local_now()
    display_time = now.strftime("%H:%M")
    display_name = manager.get_display_name(class_offering_id, client_id, ws_user['name'])
    stored_message = await save_chat_message(class_offering_id, {
        "type": "chat",
        "sender": display_name,
        "role": ws_user['role'],
        "message": normalized_text,
        "message_type": "rich" if (custom_emoji_payloads or attachment_payloads or quote_payload) else "text",
        "custom_emojis": custom_emoji_payloads,
        "attachments": attachment_payloads,
        "quote_message_id": quote_payload.get("id") if isinstance(quote_payload, dict) else None,
        "quote": quote_payload,
        "timestamp": display_time,
        "class_offering_id": class_offering_id,
        "user_id": user_pk,
        "logged_at": now.isoformat(),
    })

    await asyncio.to_thread(
        _finalize_discussion_message_sync,
        class_offering_id=class_offering_id,
        user=user,
        requested_unicode_emojis=list(requested_unicode_emojis),
        custom_emoji_payloads=list(custom_emoji_payloads),
        normalized_text=normalized_text,
        display_name=display_name,
        stored_message_id=int(stored_message["id"]),
        used_at=now.isoformat(),
    )

    profile_trigger = await asyncio.to_thread(record_message_activity,
        class_offering_id=class_offering_id,
        user_pk=user_pk,
        user_role=str(ws_user["role"]),
        display_name=display_name,
        message_text=normalized_text,
        unicode_emojis=[str(item) for item in requested_unicode_emojis if str(item).strip()],
        custom_emoji_labels=[str(item.get("name") or "自定义表情") for item in custom_emoji_payloads],
        attachment_names=[str(item.get("name") or "图片") for item in attachment_payloads],
        quoted_message_id=int(quote_payload["id"]) if isinstance(quote_payload, dict) and quote_payload.get("id") else None,
        mentioned_assistant=contains_discussion_ai_mention(normalized_text),
    )

    await manager.broadcast(class_offering_id, json.dumps(stored_message, ensure_ascii=False))
    record_websocket_sent(class_offering_id, max(1, len(manager.rooms.get(class_offering_id, {}))))
    schedule_discussion_mood_refresh_soon(
        class_offering_id,
        reason="message",
        latest_message_id=int(stored_message["id"]),
    )

    if contains_discussion_ai_mention(normalized_text):
        asyncio.create_task(
            _handle_discussion_ai_mention(
                class_offering_id=class_offering_id,
                user_pk=user_pk,
                user_role=str(ws_user["role"]),
                caller_display_name=display_name,
                original_text=normalized_text,
                current_message_id=int(stored_message["id"]),
                current_message_attachments=stored_message.get("attachments") or [],
                current_quote=stored_message.get("quote"),
            )
        )


async def _send_discussion_rate_limit_message(websocket: WebSocket, exc: RateLimitExceededError) -> None:
    await websocket.send_text(json.dumps({
        "type": "send_rate_limited",
        "message": str(exc),
        "retry_after_seconds": max(int(getattr(exc, "retry_after_seconds", 1) or 1), 1),
    }, ensure_ascii=False))


def sync_save_chunk(chunk_path: Path, upload_file: UploadFile):
    """【线程池函数】快速将缓冲文件写入磁盘"""
    with open(chunk_path, "wb") as buffer:
        shutil.copyfileobj(upload_file.file, buffer)


def sync_assemble_file(temp_dir: Path, total_chunks: int):
    """【线程池函数】高速重组大文件并计算哈希"""
    sha256_hash = hashlib.sha256()
    total_size = 0
    temp_assembled = temp_dir / "assembled"

    with open(temp_assembled, 'wb') as out_file:
        for i in range(total_chunks):
            chunk_path = temp_dir / f"chunk_{i:06d}"
            if not chunk_path.exists():
                raise FileNotFoundError(f"Missing chunk {i}")
            with open(chunk_path, 'rb') as in_file:
                # 增大读写缓冲至 10MB，极大提升 1GB 以上文件重组速度
                while data := in_file.read(1024 * 1024 * 10):
                    sha256_hash.update(data)
                    out_file.write(data)
                    total_size += len(data)

    file_hash = sha256_hash.hexdigest()
    final_path = global_file_write_path(file_hash)
    final_path.parent.mkdir(parents=True, exist_ok=True)
    if not final_path.exists():
        shutil.move(str(temp_assembled), str(final_path))
    else:
        temp_assembled.unlink(missing_ok=True)
    return file_hash, total_size


# ==================== Pydantic 模型 ====================

class FileCheckRequest(BaseModel):
    file_name: str
    file_size: int
    course_id: int
    file_hash: Optional[str] = None

class UploadInitRequest(BaseModel):
    file_name: str
    file_size: int
    course_id: int
    description: str = ""
    is_public: bool = True
    is_teacher_resource: bool = False

class UploadCompleteRequest(BaseModel):
    upload_id: str

class FileMetadataUpdateRequest(BaseModel):
    description: str = ""
    original_link: str = ""


class DescriptionUpdateRequest(BaseModel):
    description: str = ""


# ==================== 辅助函数 ====================

def _coerce_db_flag(value: object) -> bool:
    """把数据库里读回的标志位还原成真正的布尔值。

    ``chunked_uploads.is_public`` / ``is_teacher_resource`` 是 TEXT 列，
    PostgreSQL 读回的是 'true'/'false' 字符串，而 ``bool('false')`` 为 True。
    """
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "t", "yes", "y", "on"}
    return bool(value)


async def broadcast_file_update(course_id: int, message_text: str):
    """
    查找与某个课程ID关联的所有班级课堂 (聊天室)，并广播一条系统消息。
    """
    room_ids = []
    try:
        with get_db_connection() as conn:
            # 查找所有使用此 course_id 的 class_offering (即聊天室)
            rooms = conn.execute(
                "SELECT id FROM class_offerings WHERE course_id = ?",
                (course_id,)
            ).fetchall()
            room_ids = [room['id'] for room in rooms]

    except Exception as e:
        print(f"[ERROR] 广播文件更新时，查找聊天室失败: {e}")
        return

    if room_ids:
        # 格式化系统消息
        message_obj = {
            "type": "system",
            "message": message_text,
            "highlight": True
        }
        message_json = json.dumps(message_obj)

        # One stalled WebSocket must not keep an already committed upload and
        # its Agent budget alive indefinitely. The file list remains canonical.
        try:
            async with asyncio.timeout(5):
                for room_id in room_ids:
                    try:
                        await manager.broadcast(room_id, message_json)
                    except Exception:
                        continue
        except TimeoutError:
            return


router = APIRouter()


# ==================== 分块上传协议 (新增) ====================

@router.post("/api/files/check")
async def check_file_exists(
    req: FileCheckRequest,
    user: dict = Depends(get_current_teacher)
):
    """Check an exact, accessible file in the destination course without writes.

    Filename and size are not content identity. Legacy clients which do not
    supply SHA-256 continue normal upload; the content-addressed store still
    deduplicates the actual bytes after upload. Never copy another course's
    private record, or change publication scope, during a pre-upload check.
    """
    def check():
        with get_db_connection() as conn:
            context = resolve_teacher_course_context(conn, req.course_id, user['id'])
            digest = str(req.file_hash or "").strip().lower()
            if not digest:
                return {"exists": False}
            if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
                raise HTTPException(422, "文件 SHA-256 格式无效，请重新上传。")
            if req.file_size < 0:
                raise HTTPException(422, "文件大小无效。")
            candidates = conn.execute(
                "SELECT * FROM course_files WHERE course_id=? AND file_name=? AND file_size=? AND file_hash=? "
                "ORDER BY id DESC LIMIT 20",
                (context["course_id"], req.file_name, req.file_size, digest),
            ).fetchall()
            for row in candidates:
                if not can_read_scoped_resource(conn, row, user):
                    continue
                path = resolve_global_file_path(digest)
                try:
                    present = path is not None and path.stat().st_size == req.file_size
                except OSError:
                    present = False
                if not present:
                    continue
                return {
                    "exists": True, "in_current_course": True, "linked": False,
                    "file": {key: row[key] for key in ("id", "file_name", "file_size", "description", "original_link", "uploaded_at")},
                }
            return {"exists": False}
    return await asyncio.to_thread(check)


@router.post("/api/files/upload/init")
async def init_chunked_upload(
    req: UploadInitRequest,
    user: dict = Depends(get_current_teacher)
):
    with get_db_connection() as conn:
        course_context = resolve_teacher_course_context(conn, req.course_id, user['id'])
    req.course_id = course_context["course_id"]

    """初始化分块上传会话"""
    # 验证课程存在；权限已由 resolve_teacher_course_context 统一处理。
    with get_db_connection() as conn:
        course = conn.execute(
            "SELECT id FROM courses WHERE id = ?",
            (req.course_id,)
        ).fetchone()
        if not course:
            raise HTTPException(404, "课程不存在")
    upload_id = str(uuid.uuid4())
    chunk_size = UPLOAD_CHUNK_SIZE_BYTES
    total_chunks = max(1, math.ceil(req.file_size / chunk_size))

    # 创建临时目录
    temp_dir = CHUNKED_UPLOADS_DIR / upload_id
    temp_dir.mkdir(parents=True, exist_ok=True)

    with get_db_connection() as conn:
        conn.execute("""
            INSERT INTO chunked_uploads
            (upload_id, course_id, teacher_id, file_name, file_size,
             chunk_size, total_chunks, temp_dir, description,
             is_public, is_teacher_resource, class_offering_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            upload_id, req.course_id, user['id'], req.file_name,
            req.file_size, chunk_size, total_chunks, str(temp_dir),
            req.description, req.is_public, req.is_teacher_resource,
            course_context["class_offering_id"],
        ))
        conn.commit()

    return {
        "upload_id": upload_id,
        "chunk_size": chunk_size,
        "total_chunks": total_chunks
    }


@router.post("/api/files/upload/chunk")
async def upload_chunk(
    upload_id: str = Form(...),
    chunk_index: int = Form(...),
    chunk: UploadFile = File(...),
    user: dict = Depends(get_current_teacher)
):
    """上传单个文件分块"""
    with get_db_connection() as conn:
        upload = conn.execute(
            "SELECT * FROM chunked_uploads WHERE upload_id = ? AND teacher_id = ? AND status = 'uploading'",
            (upload_id, user['id'])
        ).fetchone()
        if not upload:
            raise HTTPException(404, "上传会话不存在或已完成")

        if chunk_index < 0 or chunk_index >= upload['total_chunks']:
            raise HTTPException(400, f"无效的分块索引: {chunk_index}")

    # 保存分块到临时目录
    temp_dir = Path(upload['temp_dir'])
    chunk_path = temp_dir / f"chunk_{chunk_index:06d}"

    # 核心优化：丢给子线程处理磁盘写入，绝对不卡死聊天室和主线程
    await asyncio.to_thread(sync_save_chunk, chunk_path, chunk)

    # async with aiofiles.open(chunk_path, 'wb') as f:
    #     while data := await chunk.read(65536):  # 64KB 读取缓冲
    #         await f.write(data)

    # 更新已接收分块列表
    with get_db_connection() as conn:
        upload_row = conn.execute(
            "SELECT received_chunks FROM chunked_uploads WHERE upload_id = ?",
            (upload_id,)
        ).fetchone()
        received = json.loads(upload_row['received_chunks'])
        if chunk_index not in received:
            received.append(chunk_index)
            received.sort()
        conn.execute(
            "UPDATE chunked_uploads SET received_chunks = ? WHERE upload_id = ?",
            (json.dumps(received), upload_id)
        )
        conn.commit()

    return {
        "status": "ok",
        "chunk_index": chunk_index,
        "received_count": len(received),
        "total_chunks": upload['total_chunks']
    }


@router.post("/api/files/upload/complete")
async def complete_chunked_upload(
    req: UploadCompleteRequest,
    user: dict = Depends(get_current_teacher)
):
    """完成分块上传：重组文件、计算哈希、存入全局存储、写入数据库"""
    with get_db_connection() as conn:
        upload = conn.execute(
            "SELECT * FROM chunked_uploads WHERE upload_id = ? AND teacher_id = ?",
            (req.upload_id, user['id'])
        ).fetchone()
        if not upload:
            raise HTTPException(404, "上传会话不存在")
        if upload['status'] != 'uploading':
            raise HTTPException(400, f"上传已处于状态: {upload['status']}")

        received = json.loads(upload['received_chunks'])
        if len(received) != upload['total_chunks']:
            raise HTTPException(400,
                f"分块未完整: 已接收 {len(received)}/{upload['total_chunks']}")

        # 标记为 completing 防止重复完成
        conn.execute(
            "UPDATE chunked_uploads SET status = 'completing' WHERE upload_id = ?",
            (req.upload_id,)
        )
        conn.commit()

    temp_dir = Path(upload['temp_dir'])
    total_chunks = upload['total_chunks']
    is_public = _coerce_db_flag(upload['is_public'])
    is_teacher_resource = _coerce_db_flag(upload['is_teacher_resource'])

    try:
        file_hash, total_size = await asyncio.to_thread(
            sync_assemble_file, temp_dir, total_chunks
        )

        # 阶段 2：写入数据库
        with get_db_connection() as conn:
            scope_payload = build_course_file_scope(
                conn,
                user=user,
                course_id=int(upload['course_id']),
                class_offering_id=upload['class_offering_id'],
                is_public=is_public,
                is_teacher_resource=is_teacher_resource,
            )
            timestamp = datetime.now().isoformat()
            bind_global_file_references(conn, (file_hash,))
            file_id = execute_insert_returning_id(conn, """
                INSERT INTO course_files
                (course_id, file_name, file_hash, file_size,
                 is_public, is_teacher_resource, description, original_link, uploaded_by_teacher_id,
                 owner_role, owner_user_pk, scope_level, class_offering_id, class_id,
                 school_code, school_name, college, department, published_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                upload['course_id'], upload['file_name'], file_hash, total_size,
                upload['is_public'], upload['is_teacher_resource'],
                upload['description'], '', upload['teacher_id'],
                scope_payload["owner_role"], scope_payload["owner_user_pk"], scope_payload["scope_level"],
                scope_payload["class_offering_id"], scope_payload["class_id"],
                scope_payload["school_code"], scope_payload["school_name"],
                scope_payload["college"], scope_payload["department"],
                timestamp if is_public else None,
                timestamp,
            ))
            conn.execute(
                "UPDATE chunked_uploads SET status = 'completed' WHERE upload_id = ?",
                (req.upload_id,)
            )
            conn.commit()

        # 阶段 3：广播通知
        try:
            await broadcast_file_update(
                upload['course_id'],
                f"老师上传了新文件: {upload['file_name']}。请刷新列表查看。"
            )
        except Exception as e:
            print(f"[ERROR] 广播上传消息失败: {e}")

        # 阶段 4：清理临时目录
        shutil.rmtree(str(temp_dir), ignore_errors=True)

        # 阶段 5：检查是否需要 AI 自动填充软件信息
        ai_description = ""
        ai_download_url = ""
        try:
            with get_db_connection() as conn:
                existing = conn.execute(
                    """SELECT cf.description, cf.original_link
                       FROM course_files cf
                       WHERE cf.file_name = ? AND cf.id != ? AND cf.description != ''
                       LIMIT 1""",
                    (upload['file_name'], file_id),
                ).fetchone()

            if existing and existing["description"]:
                # 同名文件已有描述，直接沿用
                ai_description = str(existing["description"] or "")
                ai_download_url = str(existing["original_link"] or "")
            else:
                # 无已有描述，调用 AI 联网搜索获取
                from ..core import ai_client
                ai_resp = await ai_client.post(
                    "/api/ai/software-info",
                    json={"file_name": upload['file_name']},
                    timeout=60.0,
                )
                ai_resp.raise_for_status()
                ai_data = ai_resp.json()
                ai_description = str(ai_data.get("description", "")).strip()
                ai_download_url = str(ai_data.get("download_url", "")).strip()

            # 写入数据库
            if ai_description or ai_download_url:
                final_desc = _normalize_shared_file_description(ai_description)
                try:
                    final_link = _normalize_shared_file_original_link(ai_download_url)
                except HTTPException:
                    final_link = ""
                with get_db_connection() as conn:
                    conn.execute(
                        "UPDATE course_files SET description = ?, original_link = ? WHERE id = ?",
                        (final_desc, final_link, file_id),
                    )
                    conn.commit()
        except Exception as e:
            print(f"[FILES] AI 自动填充失败 (file_id={file_id}): {e}")

        return {
            "status": "success",
            "message": f"文件 '{upload['file_name']}' 上传成功",
            "file_hash": file_hash,
            "file_size": total_size,
            "file_id": file_id,
            "file_name": upload['file_name'],
        }

    except HTTPException:
        raise
    except Exception as e:
        with get_db_connection() as conn:
            conn.execute(
                "UPDATE chunked_uploads SET status = 'failed' WHERE upload_id = ?",
                (req.upload_id,)
            )
            conn.commit()
        raise HTTPException(500, f"上传完成失败: {e}")


@router.put("/api/files/{file_id}/metadata")
async def update_file_metadata(
    file_id: int,
    req: FileMetadataUpdateRequest,
    user: dict = Depends(get_current_teacher)
):
    """更新共享文件详情（仅教师）"""
    with get_db_connection() as conn:
        metadata = _update_course_file_metadata(
            conn,
            file_id=file_id,
            user=user,
            description=req.description,
            original_link=req.original_link,
        )
        conn.commit()
    return {
        "status": "success",
        "message": "文件详情已更新",
        "file": metadata,
    }


@router.put("/api/files/{file_id}/description")
async def update_file_description(
    file_id: int,
    req: DescriptionUpdateRequest,
    user: dict = Depends(get_current_teacher)
):
    """兼容旧版，仅更新文件简介。"""
    with get_db_connection() as conn:
        metadata = _update_course_file_metadata(
            conn,
            file_id=file_id,
            user=user,
            description=req.description,
            original_link=None,
        )
        conn.commit()
    return {
        "status": "success",
        "message": "文件简介已更新",
        "file": metadata,
    }


@router.post("/api/files/{file_id}/ai-enrich")
async def ai_enrich_file_metadata(
    file_id: int,
    user: dict = Depends(get_current_teacher)
):
    """手动触发 AI 联网搜索强制更新文件的描述和原始下载链接"""
    # 1. 查找文件并验证权限
    with get_db_connection() as conn:
        file_row = conn.execute(
            """
            SELECT cf.*, c.created_by_teacher_id
            FROM course_files cf
            JOIN courses c ON cf.course_id = c.id
            WHERE cf.id = ?
            """,
            (file_id,),
        ).fetchone()

    if not file_row:
        raise HTTPException(404, "文件不存在或无操作权限")

    with get_db_connection() as conn:
        _ensure_course_file_manage(conn, file_row, user)

    file_name = file_row["file_name"]
    existing_desc = str(file_row["description"] or "").strip()
    existing_link = str(file_row["original_link"] or "")

    # 2. 调用 AI 服务强制获取最新软件信息
    try:
        from ..core import ai_client
        response = await ai_client.post(
            "/api/ai/software-info",
            json={"file_name": file_name},
            timeout=60.0,
        )
        response.raise_for_status()
        data = response.json()
    except Exception as e:
        print(f"[FILES] AI 填充调用失败 (file_id={file_id}): {e}")
        return {
            "status": "error",
            "message": "AI服务暂时不可用",
            "file": {
                "id": int(file_row["id"]),
                "file_name": str(file_name),
                "description": existing_desc,
                "original_link": existing_link,
            },
        }

    # 3. 提取并校验 AI 返回的数据
    ai_description = str(data.get("description", "")).strip()
    ai_download_url = str(data.get("download_url", "")).strip()

    # AI 返回空值时保留原有数据
    final_description = ai_description if ai_description else existing_desc
    final_original_link = ai_download_url if ai_download_url else existing_link

    try:
        final_original_link = _normalize_shared_file_original_link(final_original_link)
    except HTTPException:
        final_original_link = ""

    final_description = _normalize_shared_file_description(final_description)

    # 4. 更新数据库
    with get_db_connection() as conn:
        conn.execute(
            "UPDATE course_files SET description = ?, original_link = ? WHERE id = ?",
            (final_description, final_original_link, file_id),
        )
        conn.commit()

    return {
        "status": "success",
        "message": "AI信息更新完成",
        "file": {
            "id": file_id,
            "file_name": str(file_name),
            "description": final_description,
            "original_link": final_original_link,
        },
    }


# ==================== 原有端点 (保留) ====================

def resolve_teacher_course_context(conn, course_or_offering_id: int, teacher_id: int) -> dict:
    if is_super_admin_teacher(conn, teacher_id):
        offering = conn.execute(
            "SELECT id, course_id FROM class_offerings WHERE id = ?",
            (course_or_offering_id,),
        ).fetchone()
        if offering:
            return {
                "course_id": int(offering["course_id"]),
                "class_offering_id": int(offering["id"]),
            }
        course = conn.execute(
            "SELECT id FROM courses WHERE id = ?",
            (course_or_offering_id,),
        ).fetchone()
        if course:
            return {"course_id": int(course["id"]), "class_offering_id": None}

    offering = conn.execute(
        "SELECT id, course_id FROM class_offerings WHERE id = ? AND teacher_id = ?",
        (course_or_offering_id, teacher_id)
    ).fetchone()
    if offering:
        return {
            "course_id": int(offering["course_id"]),
            "class_offering_id": int(offering["id"]),
        }

    course = conn.execute(
        "SELECT id FROM courses WHERE id = ? AND created_by_teacher_id = ?",
        (course_or_offering_id, teacher_id)
    ).fetchone()
    if course:
        return {"course_id": int(course["id"]), "class_offering_id": None}

    raise HTTPException(403, "无权操作当前课堂资源")


def resolve_teacher_course_id(conn, course_or_offering_id: int, teacher_id: int) -> int:
    return resolve_teacher_course_context(conn, course_or_offering_id, teacher_id)["course_id"]


@router.post("/api/courses/{course_id}/files/upload")
async def upload_course_file(
        course_id: int,
        file: UploadFile = File(...),
        is_public: bool = Form(True),
        is_teacher_resource: bool = Form(False),
        user: dict = Depends(get_current_teacher)
):
    """上传课程资源文件(教师) — 兼容旧版小文件直传"""
    # 检查课程权限
    with get_db_connection() as conn:
        course_context = resolve_teacher_course_context(conn, course_id, user['id'])
        resolved_course_id = course_context["course_id"]
        # Permission already validated by resolve_teacher_course_context.

        # 全局保存文件
        file_info = await save_file_globally(file)
        if not file_info:
            raise HTTPException(500, "文件保存失败")

        bind_global_file_references(conn, (file_info["hash"],))

        try:
            scope_payload = build_course_file_scope(
                conn,
                user=user,
                course_id=resolved_course_id,
                class_offering_id=course_context["class_offering_id"],
                is_public=is_public,
                is_teacher_resource=is_teacher_resource,
            )
            timestamp = datetime.now().isoformat()
            file_id = execute_insert_returning_id(conn, """
                         INSERT INTO course_files
                         (course_id, file_name, file_hash, file_size, is_public, is_teacher_resource, uploaded_by_teacher_id,
                          owner_role, owner_user_pk, scope_level, class_offering_id, class_id,
                          school_code, school_name, college, department, published_at, updated_at)
                         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                         """, (
                             resolved_course_id,
                             file.filename,
                             file_info["hash"],
                             file_info["size"],
                             is_public,
                             is_teacher_resource,
                             user['id'],
                             scope_payload["owner_role"],
                             scope_payload["owner_user_pk"],
                             scope_payload["scope_level"],
                             scope_payload["class_offering_id"],
                             scope_payload["class_id"],
                             scope_payload["school_code"],
                             scope_payload["school_name"],
                             scope_payload["college"],
                             scope_payload["department"],
                             timestamp if is_public else None,
                             timestamp,
                         ))
            conn.commit()

        except HTTPException:
            raise
        except Exception:
            raise HTTPException(500, "课程文件保存失败，请核对上传结果后重试。") from None

        # 广播消息
        try:
            await broadcast_file_update(resolved_course_id, f"老师上传了新文件: {file.filename}。请刷新列表查看。")
        except Exception as e:
            print(f"[ERROR] 广播上传消息失败: {e}")

    return {
        "status": "success",
        "message": f"文件 '{file.filename}' 上传成功",
        "file": {'id': file_id, 'file_name': file.filename, 'file_size': file_info['size'],
                 'sha256': file_info['hash'], 'course_id': resolved_course_id,
                 'download_url': f'/download/course_file/{file_id}', 'scope_level': scope_payload['scope_level']},
    }


@router.delete("/api/courses/{course_id}/files/{file_id}")
async def delete_course_file(
        course_id: int,
        file_id: int,
        user: dict = Depends(get_current_teacher)
):
    """删除课程文件"""
    with get_db_connection() as conn:
        # 检查权限
        resolved_course_id = resolve_teacher_course_id(conn, course_id, user['id'])

        # 获取文件信息
        file_data = conn.execute(
            "SELECT * FROM course_files WHERE id = ? AND course_id = ?",
            (file_id, resolved_course_id)
        ).fetchone()
        if not file_data:
            raise HTTPException(404, "文件不存在")

        # 检查是否有其他课程引用同一物理文件
        if not can_manage_scoped_resource(conn, file_data, user):
            raise HTTPException(403, "无权执行此操作")

        # 删除数据库记录
        conn.execute("DELETE FROM course_files WHERE id = ?", (file_id,))
        conn.commit()

        # 仅当没有其他引用时才删除物理文件
        save_status = True
        if count_global_file_references(conn, file_data['file_hash']) <= 0:
            save_status = await delete_global_file(file_data['file_hash'], conn=conn)

        # 广播消息
        try:
            await broadcast_file_update(resolved_course_id, f"老师删除了文件: {file_data['file_name']}")
        except Exception as e:
            print(f"[ERROR] 广播删除消息失败: {e}")

    return {"status": "success", "message": "文件已删除。"}


# 修改 classroom_app/routers/files.py 中的 download_course_file 函数
@router.get("/download/course_file/{file_id}")
async def download_course_file(
        file_id: int,
        user: Optional[dict] = Depends(get_current_user)
):
    """下载课程文件(支持断点续传、高并发控制、中文防乱码)"""
    if not user:
        raise HTTPException(401, "请先登录")

    with get_db_connection() as conn:
        file_info = conn.execute("""
                                 SELECT cf.*, c.created_by_teacher_id
                                 FROM course_files cf
                                          JOIN courses c ON cf.course_id = c.id
                                 WHERE cf.id = ?
                                 """, (file_id,)).fetchone()

    if not file_info:
        raise HTTPException(404, "文件不存在")

    with get_db_connection() as conn:
        _ensure_course_file_access(conn, file_info, user)

    ensure_download_allowed(file_info["file_size"], resource_label="共享文件")

    file_path = resolve_global_file_path(file_info['file_hash'])
    if not file_path:
        raise HTTPException(404, "文件不存在")

    async def streamed_file():
        # 【Windows 高并发守护】使用信号量代替 Lock，控制极限并发但不引起单线程阻塞排队
        async with windows_io_semaphore:
            async for chunk in stream_file(file_path):
                yield chunk

    # 【Windows 中文名防乱码】使用 RFC 5987 URL编码标准
    safe_filename = quote(file_info['file_name'])

    return StreamingResponse(
        streamed_file(),
        media_type='application/octet-stream',
        headers={
            # 兼容旧版与现代浏览器的中文字符规范声明
            'Content-Disposition': f"attachment; filename*=utf-8''{safe_filename}",
            'Content-Length': str(file_info['file_size'])
        }
    )


# --- 用于异步刷新文件列表的 API ---
@router.get("/api/courses/{class_offering_id}/files")
async def get_classroom_files(
        class_offering_id: int,
        user: dict = Depends(get_current_user)
):
    """获取指定课堂(课程)的文件列表。"""
    """获取指定课堂(课程)的文件列表"""
    with get_db_connection() as conn:
        # 1. 根据课堂ID找到课程ID
        _ensure_classroom_access_for_user(conn, class_offering_id, user)

        offering = conn.execute(
            "SELECT course_id FROM class_offerings WHERE id = ?",
            (class_offering_id,)
        ).fetchone()

        if not offering:
            raise HTTPException(404, "未找到该课堂")
        course_id = offering['course_id']

        # 2. 根据用户角色获取文件列表（含新字段）
        query = """SELECT *
                   FROM course_files WHERE course_id = ?"""
        params = [course_id]

        # Student visibility is now decided by the unified resource scope gate below.

        query += " ORDER BY uploaded_at DESC"
        files = conn.execute(query, params).fetchall()

        # 3. 告知前端当前是否是教师 (用于显示操作按钮)
        is_teacher = (user['role'] == 'teacher')
        payload_files = []
        for row in files:
            try:
                ensure_scoped_resource_access(conn, row, user)
            except HTTPException:
                continue
            item = dict(row)
            item["download_url"] = f"/download/course_file/{item['id']}"
            payload_files.append(apply_download_policy(item, resource_label="shared file"))


    return {"files": payload_files, "is_teacher": is_teacher}


@router.post("/api/classrooms/{class_offering_id}/discussion-attachments")
async def upload_discussion_attachments(
        class_offering_id: int,
        files: list[UploadFile] = File(...),
        user: dict = Depends(get_current_user)
):
    if not files:
        raise HTTPException(status_code=400, detail="请选择至少一张图片")
    if len(files) > MAX_DISCUSSION_ATTACHMENTS_PER_MESSAGE:
        raise HTTPException(
            status_code=400,
            detail=f"单条讨论消息最多只能发送 {MAX_DISCUSSION_ATTACHMENTS_PER_MESSAGE} 张图片",
        )

    with get_db_connection() as conn:
        _ensure_classroom_access_for_user(conn, class_offering_id, user)
        attachment_payloads = []
        for file in files:
            try:
                attachment_payloads.append(
                    await create_discussion_attachment(conn, class_offering_id, user, file)
                )
            finally:
                await file.close()
        conn.commit()

    return {
        "attachments": attachment_payloads,
        "limits": {
            "max_attachment_count": MAX_DISCUSSION_ATTACHMENTS_PER_MESSAGE,
            "max_upload_bytes": DISCUSSION_ATTACHMENT_MAX_BYTES,
        },
    }


@router.get("/api/classrooms/{class_offering_id}/discussion-mood")
async def get_discussion_mood(
        class_offering_id: int,
        user: dict = Depends(get_current_user)
):
    payload = await asyncio.to_thread(
        _load_discussion_mood_for_user,
        class_offering_id,
        dict(user),
    )

    schedule_discussion_mood_refresh_soon(
        class_offering_id,
        reason="poll",
    )
    return payload


@router.get("/api/classrooms/{class_offering_id}/discussion-attachments/{attachment_id}")
async def download_discussion_attachment(
        class_offering_id: int,
        attachment_id: int,
        download: bool = False,
        user: dict = Depends(get_current_user)
):
    with get_db_connection() as conn:
        _ensure_classroom_access_for_user(conn, class_offering_id, user)
    attachment_payload = await ensure_discussion_attachment_file_payload(
        class_offering_id,
        attachment_id,
        "original",
    )
    return _stream_discussion_attachment_payload(attachment_payload, download=download)

@router.get("/api/classrooms/{class_offering_id}/discussion-attachments/{attachment_id}/{variant}")
async def download_discussion_attachment_variant(
        class_offering_id: int,
        attachment_id: int,
        variant: str,
        download: bool = False,
        user: dict = Depends(get_current_user)
):
    normalized_variant = str(variant or "").strip().lower()
    if normalized_variant not in {"thumbnail", "preview", "original"}:
        raise HTTPException(status_code=404, detail="未找到该讨论图片")

    with get_db_connection() as conn:
        _ensure_classroom_access_for_user(conn, class_offering_id, user)

    attachment_payload = await ensure_discussion_attachment_file_payload(
        class_offering_id,
        attachment_id,
        normalized_variant,
    )
    return _stream_discussion_attachment_payload(attachment_payload, download=download)


def _stream_discussion_attachment_payload(attachment_payload: dict, *, download: bool = False):
    file_path = attachment_payload["path"]

    async def streamed_file():
        async with windows_io_semaphore:
            async for chunk in stream_file(file_path):
                yield chunk

    safe_filename = quote(str(attachment_payload.get("filename") or "image"))
    disposition = "attachment" if download else "inline"
    return StreamingResponse(
        streamed_file(),
        media_type=str(attachment_payload.get("mime_type") or "application/octet-stream"),
        headers={
            "Content-Disposition": f"{disposition}; filename*=utf-8''{safe_filename}",
            "Content-Length": str(int(attachment_payload.get("file_size") or 0)),
            "Cache-Control": "private, max-age=604800",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/api/submission-files/{file_id}/preview", response_class=JSONResponse)
async def get_submission_file_preview(file_id: int, user: Optional[dict] = Depends(get_current_user)):
    with get_db_connection() as conn:
        file_info = ensure_submission_file_access(conn, file_id, user)

    preview_payload = await build_submission_file_preview_payload(file_info)
    return {"status": "success", "file": preview_payload}


@router.get("/submission-files/raw/{file_id}", response_class=FileResponse)
async def get_submission_file_raw(file_id: int, user: Optional[dict] = Depends(get_current_user)):
    with get_db_connection() as conn:
        file_info = ensure_submission_file_access(conn, file_id, user)

    preview_type = str(serialize_submission_file_row(file_info).get("preview_type") or "").lower()
    if preview_type != "image":
        raise HTTPException(400, "仅图片文件支持原图预览")

    file_path = _resolve_file_path(str(file_info["stored_path"]))
    if file_path is None:
        raise HTTPException(404, "文件不存在或已被移除")

    media_type, headers = submission_inline_response_params(file_info)
    return FileResponse(file_path, media_type=media_type, headers=headers)


@router.get("/submission-files/{file_id}/image", response_class=FileResponse)
async def get_submission_file_image(
    file_id: int,
    variant: str = "thumb",
    request: Request = None,
    user: Optional[dict] = Depends(get_current_user),
):
    """Compressed thumbnail / preview of an image attachment (falls back to the original)."""
    with get_db_connection() as conn:
        file_info = ensure_submission_file_access(conn, file_id, user)

    if not serialize_submission_file_row(file_info).get("is_image"):
        raise HTTPException(400, "仅图片文件支持缩略图预览")

    file_path = _resolve_file_path(str(file_info["stored_path"]))
    if file_path is None:
        raise HTTPException(404, "文件不存在或已被移除")

    image_format = negotiate_variant_format(request.headers.get("accept") if request is not None else None)
    variant_path = await resolve_submission_image_variant(
        Path(file_path),
        str(file_info.get("file_hash") or ""),
        normalize_image_variant(variant),
        image_format=image_format,
    )
    cache_headers = {"Cache-Control": "private, max-age=604800", "Vary": "Accept"}
    if variant_path is None:
        media_type, safety_headers = submission_inline_response_params(file_info)
        return FileResponse(file_path, media_type=media_type, headers={**cache_headers, **safety_headers})
    return FileResponse(
        variant_path,
        media_type=IMAGE_VARIANT_MIME_TYPES.get(image_format, IMAGE_VARIANT_MIME_TYPE),
        headers={**cache_headers, **untrusted_file_headers()},
    )


@router.get("/submissions/download/{file_id}", response_class=FileResponse)
async def download_submission_file(file_id: int, user: Optional[dict] = Depends(get_current_user)):
    """V4.0: 下载学生提交的文件"""
    if not user: raise HTTPException(401, "请先登录")

    with get_db_connection() as conn:
        file_info = ensure_submission_file_access(conn, file_id, user)


    # 安全检查：只允许教师 或 文件所有者学生 下载

    file_path = _resolve_file_path(str(file_info['stored_path']))
    if file_path is None:
        raise HTTPException(404, "文件不存在或已被移除")

    return FileResponse(
        file_path,
        media_type=submission_download_media_type(file_info),
        filename=file_info['original_filename'],
        headers=untrusted_file_headers(),
    )


@router.websocket("/ws/{class_offering_id}")
async def websocket_endpoint(websocket: WebSocket, class_offering_id: int):
    """V4.0: 支持多房间的 WebSocket"""
    # 获取客户端IP
    client_ip = None
    try:
        # 首先尝试从 headers 获取真实IP（反向代理情况）
        forwarded_for = websocket.headers.get("x-forwarded-for")
        real_ip = websocket.headers.get("x-real-ip")
        if forwarded_for:
            client_ip = forwarded_for.split(',')[0].strip()
        elif real_ip:
            client_ip = real_ip.strip()
        else:
            # 使用连接IP
            client_ip = websocket.client.host
        client_ip = normalize_ip(client_ip) or client_ip
    except Exception as e:
        print(f"[WS ERROR] 获取客户端IP失败: {e}")
        record_websocket_error(class_offering_id, f"client_ip_failed: {e}")
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    token = websocket.cookies.get("access_token")

    # 使用新的verify_token函数，传入client_ip
    user = await asyncio.to_thread(verify_token, token, client_ip)
    # 兼容代理环境中 WebSocket IP 与 HTTP 登录 IP 不一致的情况
    if user is None and token is not None:
        user = await asyncio.to_thread(verify_token, token, None)
        if user is not None:
            print(f"[WS WARN] 回退到会话级验证通过 - IP: {client_ip}")

    if user is None:
        print(f"[WS ERROR] Token验证失败 - IP: {client_ip}")
        record_websocket_error(class_offering_id, "token_verification_failed")
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    try:
        user_pk = int(user.get("id"))
    except (TypeError, ValueError):
        print("[WS ERROR] 非法用户ID")
        record_websocket_error(class_offering_id, "invalid_user_id")
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    try:
        await asyncio.to_thread(_ensure_websocket_room_access_sync, class_offering_id, user, user_pk)
    except HTTPException as exc:
        print(f"[WS ERROR] WebSocket 房间鉴权失败 - user_id: {user_pk}, classroom: {class_offering_id}, detail: {exc.detail}")
        record_websocket_error(class_offering_id, f"room_access_denied: {exc.detail}")
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    client_id = f"{user['role']}_{user_pk}"
    ws_user = dict(user)
    ws_user['id'] = client_id

    connection_id = ""
    try:
        connection_id = await manager.connect(websocket, ws_user)
    except Exception as exc:
        if _is_benign_websocket_disconnect_error(exc):
            record_websocket_disconnect(class_offering_id)
            return
        print(f"[WS ERROR] {exc}")
        record_websocket_error(class_offering_id, str(exc))
        record_websocket_disconnect(class_offering_id)
        return
    record_websocket_connect(class_offering_id)
    try:
        while True:
            raw_data = await websocket.receive_text()
            record_websocket_received(class_offering_id)
            data = raw_data.strip()
            if not data:
                continue

            command = None
            try:
                parsed = json.loads(data)
                if isinstance(parsed, dict) and parsed.get("action") in {"switch_alias", "load_history", "send_message"}:
                    command = parsed
            except json.JSONDecodeError:
                command = None

            if command:
                if command["action"] == "switch_alias":
                    switch_result = await manager.switch_temporary_name(class_offering_id, client_id)
                    alias_trigger = await asyncio.to_thread(record_alias_switch_activity,
                        class_offering_id=class_offering_id,
                        user_pk=user_pk,
                        user_role=str(ws_user["role"]),
                        display_name=manager.get_display_name(class_offering_id, client_id, ws_user['name']),
                        success=bool(switch_result.get("success")),
                        previous_name=switch_result.get("previous_name"),
                        new_name=switch_result.get("new_name"),
                        reason=switch_result.get("reason"),
                    )

                    await websocket.send_text(json.dumps({
                        "type": "alias_switch_result",
                        "success": bool(switch_result.get("success")),
                        "message": switch_result.get("message"),
                        "reason": switch_result.get("reason"),
                        "alias_state": switch_result.get("alias_state"),
                    }, ensure_ascii=False))

                    if not switch_result.get("success"):
                        continue

                    previous_name = switch_result.get("previous_name")
                    new_name = switch_result.get("new_name")
                    await manager.broadcast(
                        class_offering_id,
                        json.dumps({
                            "type": "system",
                            "message": f"{previous_name} 已更换代号为 {new_name}。",
                        }, ensure_ascii=False),
                    )
                    await manager.broadcast_user_list(class_offering_id)
                    await manager.broadcast_alias_states(class_offering_id)
                    continue

                if command["action"] == "load_history":
                    before_id = command.get("before_id")
                    if before_id is not None:
                        try:
                            before_id = int(before_id)
                        except (TypeError, ValueError):
                            before_id = None

                    await websocket.send_text(
                        json.dumps(await load_older_history_payload(class_offering_id, before_id), ensure_ascii=False)
                    )
                    continue

                try:
                    await _process_discussion_chat_message(
                        class_offering_id=class_offering_id,
                        user=user,
                        ws_user=ws_user,
                        user_pk=user_pk,
                        client_id=client_id,
                        message_text=str(command.get("text") or ""),
                        requested_custom_ids=command.get("custom_emoji_ids") or [],
                        requested_unicode_emojis=command.get("used_unicode_emojis") or [],
                        requested_attachment_ids=command.get("attachment_ids") or [],
                        quote_message_id=command.get("quote_message_id"),
                    )
                except RateLimitExceededError as exc:
                    await _send_discussion_rate_limit_message(websocket, exc)
                continue

            try:
                await _process_discussion_chat_message(
                    class_offering_id=class_offering_id,
                    user=user,
                    ws_user=ws_user,
                    user_pk=user_pk,
                    client_id=client_id,
                    message_text=data,
                )
            except RateLimitExceededError as exc:
                await _send_discussion_rate_limit_message(websocket, exc)
    except WebSocketDisconnect:
        record_websocket_disconnect(class_offering_id)
        await manager.disconnect(connection_id)
    except Exception as e:
        if not _is_benign_websocket_disconnect_error(e):
            print(f"[WS ERROR] {e}")
            record_websocket_error(class_offering_id, str(e))
        record_websocket_disconnect(class_offering_id)
        if connection_id:
            await manager.disconnect(connection_id)
