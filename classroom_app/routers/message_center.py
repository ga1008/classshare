from __future__ import annotations

import asyncio
from typing import Any, Optional
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from starlette.datastructures import UploadFile as StarletteUploadFile

from ..core import templates
from ..database import get_db_connection
from ..dependencies import get_current_user
from ..schemas.message_center_contracts import (
    BellReadRequest,
    ClassroomPrivateContactsResponse,
    MessageCenterBootstrapResponse,
    MessageCenterItemsResponse,
    MessageCenterMarkReadResponse,
    MessageCenterSummaryResponse,
    PrivateAiReplyJobResponse,
    PrivateBlockMutationResponse,
    PrivateBlocksResponse,
    PrivateContactsResponse,
    PrivateConversationResponse,
    PrivateMessageSendResponse,
)
from ..services.conditional_response import (
    PRIVATE_NO_STORE,
    apply_etag_headers,
    if_none_match_matches,
    not_modified,
    payload_etag,
)
from ..services.attachment_preview_service import build_attachment_preview_payload, is_safe_inline_media
from ..services.file_service import stream_file
from ..services.private_message_report_service import (
    get_private_message_report_context,
    submit_private_message_report,
)
from ..services.message_center_service import (
    add_private_message_block,
    count_message_center_items,
    ensure_private_message_attachment_file_payload,
    get_message_center_bootstrap,
    get_bell_preview,
    get_latest_unread_notification,
    get_message_center_summary,
    get_private_ai_reply_job,
    get_private_message_conversation,
    get_recent_unread_notifications,
    list_classroom_private_message_contacts,
    list_message_center_items,
    list_private_message_blocks,
    list_private_message_contacts,
    mark_message_center_items_read,
    open_message_center_notification,
    process_private_ai_reply_job,
    remove_private_message_block,
    send_private_message_and_maybe_reply,
    MESSAGE_CATEGORY_PRIVATE,
)
from ..services.rate_limit_service import RateLimitExceededError

router = APIRouter()
private_attachment_io_semaphore = asyncio.Semaphore(80)


def _normalize_scope(scope: Optional[int]) -> Optional[int]:
    if scope is None:
        return None
    if scope == "":
        return None
    return int(scope)


async def _read_private_message_payload(request: Request) -> tuple[str, Optional[int], str, list[StarletteUploadFile]]:
    content_type = request.headers.get("content-type", "")
    if "multipart/form-data" not in content_type.lower():
        data = await request.json()
        if not isinstance(data, dict):
            raise HTTPException(status_code=400, detail="请求格式不正确")
        return (
            str(data.get("contact_identity") or ""),
            _normalize_scope(data.get("class_offering_id")),
            str(data.get("content") or ""),
            [],
        )

    form = await request.form()
    files: list[StarletteUploadFile] = []
    for field_name in ("attachments", "files"):
        for item in form.getlist(field_name):
            if isinstance(item, StarletteUploadFile):
                files.append(item)
    return (
        str(form.get("contact_identity") or ""),
        _normalize_scope(form.get("class_offering_id")),
        str(form.get("content") or ""),
        files,
    )


@router.get("/message-center", response_class=HTMLResponse)
async def message_center_page(
    request: Request,
    tab: str = Query(default="all"),
    contact: Optional[str] = Query(default=None),
    scope: Optional[int] = Query(default=None),
    user: dict = Depends(get_current_user),
):
    normalized_tab = str(tab or "all")
    params: dict[str, str] = {}
    if normalized_tab == MESSAGE_CATEGORY_PRIVATE:
        params["section"] = "private"
        params["tab"] = MESSAGE_CATEGORY_PRIVATE
        if contact:
            params["contact"] = str(contact)
        if scope is not None:
            params["scope"] = str(scope)
    else:
        params["section"] = "notifications"
        if normalized_tab and normalized_tab != "all":
            params["tab"] = normalized_tab
    if str(user.get("role") or "") == "teacher":
        # 教师的消息中心住在工作台壳内（docs/manage-center-improvement-plan §5.8）。
        section = params.pop("section")
        query = f"?{urlencode(params)}" if params else ""
        return RedirectResponse(url=f"/manage/me/{section}{query}#profile-message-center", status_code=303)
    return RedirectResponse(url=f"/profile?{urlencode(params)}#profile-message-center", status_code=303)


@router.get(
    "/api/message-center/bootstrap",
    response_class=JSONResponse,
    response_model=MessageCenterBootstrapResponse,
    response_model_exclude_unset=True,
)
def api_message_center_bootstrap(
    include_private: bool = Query(default=True),
    private_data: bool = Query(default=True),
    user: dict = Depends(get_current_user),
):
    with get_db_connection() as conn:
        return {
            "status": "success",
            **get_message_center_bootstrap(
                conn,
                user,
                include_private=include_private,
                include_private_data=private_data,
            ),
        }


@router.get(
    "/api/message-center/summary",
    response_class=JSONResponse,
    response_model=MessageCenterSummaryResponse,
    response_model_exclude_unset=True,
)
def api_message_center_summary(
    include_private: bool = Query(default=True),
    recent_limit: int = Query(default=5, ge=1, le=20),
    user: dict = Depends(get_current_user),
):
    with get_db_connection() as conn:
        recent_unread = get_recent_unread_notifications(conn, user, limit=recent_limit)
        return {
            "status": "success",
            "summary": get_message_center_summary(conn, user, include_private=include_private),
            "latest_unread": recent_unread[0] if recent_unread else None,
            "recent_unread": recent_unread,
        }


@router.get("/api/message-center/preview", response_class=JSONResponse)
def api_message_center_preview(response: Response, key: str = Query(default="all", alias="filter", max_length=32),
                               user: dict = Depends(get_current_user)):
    response.headers["Cache-Control"] = PRIVATE_NO_STORE
    with get_db_connection() as conn:
        try:
            preview = get_bell_preview(conn, user, key)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"status": "success", **preview}


@router.post("/api/message-center/preview/read")
def api_message_center_preview_read(data: BellReadRequest, response: Response, user: dict = Depends(get_current_user)):
    response.headers["Cache-Control"] = PRIVATE_NO_STORE
    if any(not 0 < value < 2**63 for value in data.notification_ids):
        raise HTTPException(status_code=400, detail="无效的消息编号")
    with get_db_connection() as conn:
        try:
            updated = mark_message_center_items_read(
                conn, user, notification_ids=data.notification_ids, preview_filter=data.filter,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        summary = get_message_center_summary(conn, user)
        preview = get_bell_preview(conn, user, data.filter, unread_count=summary['bell_unread_counts'][data.filter])
        if data.filter == "all":
            recent = preview["items"] if preview["unread"] else []
        else:
            recent = get_recent_unread_notifications(conn, user) if summary["all_unread_total"] else []
        conn.commit()
    return {"status": "success", "updated_count": updated, "summary": summary,
            "recent_unread": recent, "preview": preview}


@router.get(
    "/api/message-center/items",
    response_class=JSONResponse,
    response_model=MessageCenterItemsResponse,
    response_model_exclude_unset=True,
)
def api_message_center_items(
    category: str = Query(default="all"),
    keyword: str = Query(default=""),
    filter_key: str = Query(default="all", alias="filter"),
    page: Optional[int] = Query(default=None, ge=1, le=10000),
    page_size: Optional[int] = Query(default=None, ge=1, le=200),
    limit: int = Query(default=120, ge=1, le=300),
    offset: int = Query(default=0, ge=0, le=100000),
    include_private: bool = Query(default=True),
    user: dict = Depends(get_current_user),
):
    with get_db_connection() as conn:
        total_count = count_message_center_items(
            conn,
            user,
            category=category,
            keyword=keyword,
            filter_key=filter_key,
            include_private=include_private,
        )
        if page is not None or page_size is not None:
            effective_page_size = max(1, min(int(page_size or 20), 200))
            total_pages = (total_count + effective_page_size - 1) // effective_page_size if total_count > 0 else 0
            requested_page = max(1, int(page or 1))
            effective_page = min(requested_page, total_pages) if total_pages > 0 else 1
            effective_offset = (effective_page - 1) * effective_page_size if total_count > 0 else 0
            effective_limit = effective_page_size
        else:
            effective_limit = max(1, min(int(limit), 300))
            effective_offset = max(0, int(offset))
            effective_page_size = effective_limit
            total_pages = (total_count + effective_page_size - 1) // effective_page_size if total_count > 0 else 0
            effective_page = (effective_offset // effective_page_size) + 1 if total_count > 0 else 1

        items = list_message_center_items(
            conn,
            user,
            category=category,
            keyword=keyword,
            filter_key=filter_key,
            limit=effective_limit,
            include_private=include_private,
            offset=effective_offset,
        )
        return {
            "status": "success",
            "items": items,
            "total_count": total_count,
            "page": effective_page,
            "page_size": effective_page_size,
            "total_pages": total_pages,
        }


def _resolve_notification_redirect_url(raw_url: str, user: dict) -> str:
    is_teacher = str(user.get("role") or "").strip().lower() == "teacher"
    default_url = (
        "/manage/me/notifications#profile-message-center"
        if is_teacher
        else "/profile?section=notifications#profile-message-center"
    )
    target_url = str(raw_url or "").strip() or default_url
    if target_url.startswith("/message-center/notifications/"):
        return default_url
    if is_teacher and target_url.startswith("/profile?"):
        parsed = urlsplit(target_url)
        pairs = parse_qsl(parsed.query, keep_blank_values=True)
        section = ""
        rest: list[tuple[str, str]] = []
        for k, v in pairs:
            if k == "section":
                section = v
            else:
                rest.append((k, v))
        if section in {"notifications", "private"}:
            query = f"?{urlencode(rest)}" if rest else ""
            frag = f"#{parsed.fragment}" if parsed.fragment else "#profile-message-center"
            return f"/manage/me/{section}{query}{frag}"
    return target_url


@router.get("/message-center/notifications/{notification_id}/open")
def open_notification_detail(notification_id: int, user: dict = Depends(get_current_user)):
    with get_db_connection() as conn:
        try:
            item = open_message_center_notification(conn, user, notification_id)
            conn.commit()
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
    target_url = _resolve_notification_redirect_url(str(item.get("link_url") or ""), user)
    return RedirectResponse(url=target_url, status_code=303)


@router.post(
    "/api/message-center/read",
    response_class=JSONResponse,
    response_model=MessageCenterMarkReadResponse,
    response_model_exclude_unset=True,
)
async def api_message_center_mark_read(request: Request, user: dict = Depends(get_current_user)):
    data = await request.json()
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="请求格式不正确")
    include_private = bool(data.get("include_private", True))
    with get_db_connection() as conn:
        updated_count = mark_message_center_items_read(
            conn,
            user,
            notification_ids=data.get("notification_ids") or [],
            category=str(data.get("category") or "all"),
            contact_identity=str(data.get("contact_identity") or ""),
            class_offering_id=_normalize_scope(data.get("class_offering_id")),
            include_private=include_private,
        )
        summary = get_message_center_summary(conn, user, include_private=include_private)
        conn.commit()
    return {
        "status": "success",
        "updated_count": updated_count,
        "summary": summary,
    }


async def _optional_json(request: Request) -> Any:
    """Body read on the event loop; the sync handler then runs in the threadpool."""
    try:
        return await request.json()
    except ValueError:
        return None


@router.post("/api/message-center/read-by-ref", response_class=JSONResponse)
def api_message_center_read_by_ref(data: Any = Depends(_optional_json), user: dict = Depends(get_current_user)):
    """Opening a blog post settles every unread notification about it (plan §6.3)."""
    from ..services.blog_notifications import mark_post_read

    if not isinstance(data, dict) or str(data.get("source") or "") != "blog":
        raise HTTPException(status_code=400, detail="请求格式不正确")
    try:
        post_id = int(data.get("post_id"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="缺少帖子编号") from exc
    with get_db_connection() as conn:
        try:
            updated_count = mark_post_read(conn, user, post_id)
        except ValueError as exc:
            raise HTTPException(status_code=403, detail="当前账号不能使用该功能") from exc
        summary = get_message_center_summary(conn, user, include_private=False)
        conn.commit()
    return {"status": "success", "updated_count": updated_count, "summary": summary}


@router.get("/api/message-center/preferences", response_class=JSONResponse)
def api_message_center_preferences(response: Response, user: dict = Depends(get_current_user)):
    from ..services.email_notification_service import subscription_email_hint
    from ..services.notification_preferences import preference_groups

    identity = _preference_identity(user)
    role, pk = identity.split(":")
    response.headers["Cache-Control"] = PRIVATE_NO_STORE
    with get_db_connection() as conn:
        return {"status": "success", "groups": preference_groups(conn, identity),
                "email_hint": subscription_email_hint(conn, role, int(pk))}


@router.put("/api/message-center/preferences", response_class=JSONResponse)
def api_set_message_center_preference(data: Any = Depends(_optional_json), user: dict = Depends(get_current_user)):
    from ..services.notification_preferences import save_preference

    identity = _preference_identity(user)
    if not isinstance(data, dict) or not isinstance(data.get("enabled"), bool):
        raise HTTPException(status_code=400, detail="请求格式不正确")
    with get_db_connection() as conn:
        try:
            key = str(data.get("event_key") or "")
            save_preference(conn, identity, key, data["enabled"], data.get("mode"))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        result = {"status": "success"}
        if key.startswith("blog.") and "mode" not in data:
            # Preserve the original response for switch-only blog clients.
            from ..services.blog_notifications import preferences_view
            result["events"] = preferences_view(conn, identity)
        conn.commit()
        return result


def _preference_identity(user: dict) -> str:
    role = str(user.get("role") or "").strip().lower()
    try:
        user_pk = int(user.get("id"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=403, detail="当前账号不能使用该功能") from exc
    if role not in {"student", "teacher"} or user_pk <= 0:
        raise HTTPException(status_code=403, detail="当前账号不能使用该功能")
    return f"{role}:{user_pk}"


@router.get(
    "/api/message-center/private/contacts",
    response_class=JSONResponse,
    response_model=PrivateContactsResponse,
    response_model_exclude_unset=True,
)
def api_private_message_contacts(
    request: Request,
    response: Response,
    user: dict = Depends(get_current_user),
):
    with get_db_connection() as conn:
        payload = {
            "status": "success",
            "contacts": list_private_message_contacts(conn, user),
        }
    etag = payload_etag(payload)
    if if_none_match_matches(request, etag):
        return not_modified(etag, cache_control=PRIVATE_NO_STORE)
    apply_etag_headers(response, etag, cache_control=PRIVATE_NO_STORE)
    return payload


@router.get(
    "/api/classrooms/{class_offering_id}/private/contacts",
    response_class=JSONResponse,
    response_model=ClassroomPrivateContactsResponse,
    response_model_exclude_unset=True,
)
def api_classroom_private_message_contacts(
    class_offering_id: int,
    request: Request,
    response: Response,
    user: dict = Depends(get_current_user),
):
    with get_db_connection() as conn:
        try:
            data = list_classroom_private_message_contacts(conn, user, class_offering_id)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
    payload = {
        "status": "success",
        **data,
    }
    etag = payload_etag(payload)
    if if_none_match_matches(request, etag):
        return not_modified(etag, cache_control=PRIVATE_NO_STORE)
    apply_etag_headers(response, etag, cache_control=PRIVATE_NO_STORE)
    return payload


@router.get(
    "/api/message-center/private/conversation",
    response_class=JSONResponse,
    response_model=PrivateConversationResponse,
    response_model_exclude_unset=True,
)
def api_private_message_conversation(
    request: Request,
    response: Response,
    contact: str = Query(..., min_length=3),
    scope: Optional[int] = Query(default=None),
    limit: int = Query(default=120, ge=1, le=300),
    user: dict = Depends(get_current_user),
):
    with get_db_connection() as conn:
        try:
            conversation = get_private_message_conversation(
                conn,
                user,
                contact_identity=contact,
                class_offering_id=_normalize_scope(scope),
                limit=limit,
            )
            summary = get_message_center_summary(conn, user)
            conn.commit()
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
    payload = {
        "status": "success",
        "conversation": conversation,
        "summary": summary,
    }
    etag = payload_etag(payload)
    if if_none_match_matches(request, etag):
        return not_modified(etag, cache_control=PRIVATE_NO_STORE)
    apply_etag_headers(response, etag, cache_control=PRIVATE_NO_STORE)
    return payload


@router.post(
    "/api/message-center/private/messages",
    response_class=JSONResponse,
    response_model=PrivateMessageSendResponse,
    response_model_exclude_unset=True,
)
async def api_send_private_message(
    request: Request,
    background_tasks: BackgroundTasks,
    user: dict = Depends(get_current_user),
):
    contact_identity, class_offering_id, content, attachments = await _read_private_message_payload(request)
    try:
        result = await send_private_message_and_maybe_reply(
            user,
            contact_identity=contact_identity,
            class_offering_id=class_offering_id,
            content=content,
            attachments=attachments,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RateLimitExceededError as exc:
        raise HTTPException(
            status_code=429,
            detail={
                "message": str(exc),
                "retry_after_seconds": exc.retry_after_seconds,
            },
        ) from exc
    finally:
        for file in attachments:
            await file.close()

    ai_reply_job = result.get("ai_reply_job")
    if ai_reply_job and ai_reply_job.get("id") is not None:
        background_tasks.add_task(process_private_ai_reply_job, int(ai_reply_job["id"]))

    def _load_summary_and_contacts() -> tuple[dict, list[dict]]:
        with get_db_connection() as conn:
            if class_offering_id is not None:
                classroom_contacts = list_classroom_private_message_contacts(conn, user, class_offering_id)
                return get_message_center_summary(conn, user), classroom_contacts["contacts"]
            return get_message_center_summary(conn, user), list_private_message_contacts(conn, user)

    summary, contacts = await asyncio.to_thread(_load_summary_and_contacts)

    return {
        "status": "success",
        **result,
        "summary": summary,
        "contacts": contacts,
    }


@router.get("/api/message-center/private/attachments/{attachment_id}/preview-meta", response_class=JSONResponse)
async def api_private_message_attachment_preview_meta(
    attachment_id: int,
    user: dict = Depends(get_current_user),
):
    try:
        attachment_payload = await ensure_private_message_attachment_file_payload(
            user,
            attachment_id,
            "original",
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    inline_url = f"/api/message-center/private/attachments/{attachment_id}?inline=1"
    download_url = f"/api/message-center/private/attachments/{attachment_id}?download=1"
    preview = await asyncio.to_thread(
        build_attachment_preview_payload,
        attachment_payload["path"],
        filename=str(attachment_payload.get("filename") or "attachment"),
        mime_type=str(attachment_payload.get("mime_type") or ""),
        file_size=int(attachment_payload.get("file_size") or 0),
        inline_url=inline_url,
        download_url=download_url,
    )
    return {"status": "success", "attachment_id": attachment_id, **preview}


@router.get("/api/message-center/private/attachments/{attachment_id}")
async def api_private_message_attachment(
    attachment_id: int,
    download: bool = Query(default=False),
    inline: bool = Query(default=False),
    user: dict = Depends(get_current_user),
):
    try:
        attachment_payload = await ensure_private_message_attachment_file_payload(
            user,
            attachment_id,
            "original",
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return _stream_private_attachment_payload(attachment_payload, download=download, inline=inline)


@router.get("/api/message-center/private/attachments/{attachment_id}/{variant}")
async def api_private_message_attachment_variant(
    attachment_id: int,
    variant: str,
    download: bool = Query(default=False),
    inline: bool = Query(default=False),
    user: dict = Depends(get_current_user),
):
    normalized_variant = str(variant or "").strip().lower()
    if normalized_variant not in {"thumbnail", "preview", "original"}:
        raise HTTPException(status_code=404, detail="未找到该私信附件")
    try:
        attachment_payload = await ensure_private_message_attachment_file_payload(
            user,
            attachment_id,
            normalized_variant,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return _stream_private_attachment_payload(attachment_payload, download=download, inline=inline)


def _stream_private_attachment_payload(attachment_payload: dict, *, download: bool = False, inline: bool = False):
    file_path = attachment_payload["path"]

    async def streamed_file():
        async with private_attachment_io_semaphore:
            async for chunk in stream_file(file_path):
                yield chunk

    raw_filename = str(attachment_payload.get("filename") or "attachment")
    filename = quote(raw_filename)
    mime_type = str(attachment_payload.get("mime_type") or "application/octet-stream")
    is_inline_image = (
        str(attachment_payload.get("attachment_kind") or "") == "image"
        and str(attachment_payload.get("variant") or "") in {"thumbnail", "preview", "original"}
    )
    allow_inline = is_inline_image or (inline and is_safe_inline_media(mime_type, raw_filename))
    disposition = "attachment" if download or not allow_inline else "inline"
    return StreamingResponse(
        streamed_file(),
        media_type=mime_type,
        headers={
            "Content-Disposition": f"{disposition}; filename*=utf-8''{filename}",
            "Content-Length": str(int(attachment_payload.get("file_size") or 0)),
            "Cache-Control": "private, max-age=604800",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/api/message-center/private/report-context", response_class=JSONResponse)
def api_private_message_report_context(
    response: Response,
    contact: str = Query(..., min_length=3),
    scope: Optional[int] = Query(default=None),
    limit: int = Query(default=80, ge=1, le=150),
    user: dict = Depends(get_current_user),
):
    response.headers["Cache-Control"] = PRIVATE_NO_STORE
    with get_db_connection() as conn:
        try:
            context = get_private_message_report_context(
                conn,
                user,
                contact_identity=contact,
                class_offering_id=_normalize_scope(scope),
                limit=limit,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "success", **context}


@router.post("/api/message-center/private/reports", response_class=JSONResponse)
async def api_submit_private_message_report(
    request: Request,
    user: dict = Depends(get_current_user),
):
    content_type = request.headers.get("content-type", "")
    extra_files: list[StarletteUploadFile] = []
    if "multipart/form-data" in content_type.lower():
        form = await request.form()
        for field_name in ("extra_files", "files", "attachments"):
            for item in form.getlist(field_name):
                if isinstance(item, StarletteUploadFile):
                    extra_files.append(item)
        contact_identity = str(form.get("contact_identity") or "")
        class_offering_id = _normalize_scope(form.get("class_offering_id"))
        reason_category = str(form.get("reason_category") or "other")
        description = str(form.get("description") or "")
        selected_message_ids = form.get("selected_message_ids")
        selected_attachment_ids = form.get("selected_attachment_ids")
    else:
        try:
            data = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="请求格式不正确") from exc
        if not isinstance(data, dict):
            raise HTTPException(status_code=400, detail="请求格式不正确")
        contact_identity = str(data.get("contact_identity") or "")
        class_offering_id = _normalize_scope(data.get("class_offering_id"))
        reason_category = str(data.get("reason_category") or "other")
        description = str(data.get("description") or "")
        selected_message_ids = data.get("selected_message_ids")
        selected_attachment_ids = data.get("selected_attachment_ids")

    try:
        result = await submit_private_message_report(
            user,
            contact_identity=contact_identity,
            class_offering_id=class_offering_id,
            reason_category=reason_category,
            description=description,
            selected_message_ids=selected_message_ids,
            selected_attachment_ids=selected_attachment_ids,
            extra_files=extra_files,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        for file in extra_files:
            await file.close()
    return JSONResponse(result, status_code=201)


@router.get(
    "/api/message-center/private/ai-jobs/{job_id}",
    response_class=JSONResponse,
    response_model=PrivateAiReplyJobResponse,
    response_model_exclude_unset=True,
)
def api_private_ai_reply_job(job_id: int, user: dict = Depends(get_current_user)):
    with get_db_connection() as conn:
        try:
            job = get_private_ai_reply_job(conn, user, job_id=job_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "status": "success",
        "job": job,
    }


@router.get(
    "/api/message-center/private/blocks",
    response_class=JSONResponse,
    response_model=PrivateBlocksResponse,
    response_model_exclude_unset=True,
)
def api_private_message_blocks(user: dict = Depends(get_current_user)):
    with get_db_connection() as conn:
        return {
            "status": "success",
            "blocks": list_private_message_blocks(conn, user),
        }


@router.post(
    "/api/message-center/private/blocks",
    response_class=JSONResponse,
    response_model=PrivateBlockMutationResponse,
    response_model_exclude_unset=True,
)
async def api_add_private_message_block(request: Request, user: dict = Depends(get_current_user)):
    data = await request.json()
    with get_db_connection() as conn:
        try:
            block = add_private_message_block(
                conn,
                user,
                contact_identity=str(data.get("contact_identity") or ""),
                class_offering_id=_normalize_scope(data.get("class_offering_id")),
            )
            blocks = list_private_message_blocks(conn, user)
            contacts = list_private_message_contacts(conn, user)
            summary = get_message_center_summary(conn, user)
            conn.commit()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "status": "success",
        "block": block,
        "blocks": blocks,
        "contacts": contacts,
        "summary": summary,
    }


@router.delete(
    "/api/message-center/private/blocks",
    response_class=JSONResponse,
    response_model=PrivateBlockMutationResponse,
    response_model_exclude_unset=True,
)
async def api_remove_private_message_block(
    contact_identity: str = Query(..., min_length=3),
    user: dict = Depends(get_current_user),
):
    with get_db_connection() as conn:
        removed_count = remove_private_message_block(conn, user, contact_identity=contact_identity)
        blocks = list_private_message_blocks(conn, user)
        contacts = list_private_message_contacts(conn, user)
        summary = get_message_center_summary(conn, user)
        conn.commit()
    return {
        "status": "success",
        "removed_count": removed_count,
        "blocks": blocks,
        "contacts": contacts,
        "summary": summary,
    }
