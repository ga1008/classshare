"""Authenticated software library for the web workspaces and future classroom clients."""

import threading
import time
from typing import Annotated, Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from .. import config
from ..core import templates
from ..database import get_db_connection
from ..dependencies import get_current_teacher, get_current_user
from ..schemas.software_tools import PLATFORMS, SCOPES, SUFFIXES, Edit, Key, Prepare, Publish
from ..services import software_library as library, classecho_resources
from ..services.classecho_companion import browser_channel
from ..services import software_uploads as uploads
from ..services.download_policy import ensure_download_allowed, format_download_size
from ..services.file_service import resolve_global_file_path
from .ui_parts.common import _build_manage_template_context

router = APIRouter()
# Bound in-flight request buffers per worker even when disk writers are queued.
_PART_SLOTS = threading.BoundedSemaphore(4)
Teacher = Annotated[dict, Depends(get_current_teacher)]
Viewer = Annotated[dict, Depends(get_current_user)]
PRIVATE = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}


def filters(q: str = Query("", max_length=100), platform: str = Query("", max_length=20),
            mine: bool = False, page: int = Query(1, ge=1, le=100000)):
    if platform and platform not in PLATFORMS:
        raise HTTPException(422, "请选择有效系统")
    return dict(q=q.strip(), platform=platform, mine=mine, page=page)


@router.get("/tools", response_class=HTMLResponse)
@router.get("/manage/library/tools", response_class=HTMLResponse, dependencies=[Depends(get_current_teacher)])
def page(request: Request, user: Viewer, search: Annotated[dict, Depends(filters)],
         tool: Key | None = None, mode: Literal["view", "new", "edit"] = "view"):
    teacher = user["role"] == "teacher"
    if mode != "view" and not teacher:
        raise HTTPException(403, "仅教师可管理")
    if (mode == "edit" and not tool) or (mode == "new" and tool):
        raise HTTPException(422, "请重新选择工具")
    base = "/manage/library/tools" if teacher else "/tools"
    query = urlencode({**search, "mine": int(search["mine"])})
    channel = browser_channel(request)
    context = dict(ce_resources=bool(channel) and classecho_resources.available(), ce_channel=channel,
                   request=request, user_info=user, teacher=teacher, base=base, mode=mode, search=search,
                   back=base + "?" + query, pages=base + "?" + query.rsplit("&page=", 1)[0] + "&page=",
                   platforms=[{"value": p, "label": p} for p in PLATFORMS], tool=None)
    with get_db_connection() as conn:
        if tool:
            context["tool"] = library.get_tool(conn, user, tool)
            if mode == "edit" and not context["tool"]["owned"]:
                raise HTTPException(404, "工具不存在或无管理权限")
        if mode != "view":
            context.update(library.editor_choices(conn, int(user["id"])))
            context.update(scopes=[{"value": key, "label": label} for key, label in SCOPES.items()],
                           accept=",".join(SUFFIXES), maximum=config.MAX_UPLOAD_SIZE_BYTES,
                           size_limit=format_download_size(config.MAX_UPLOAD_SIZE_BYTES))
            if mode == "new":
                context["pending"] = [dict(r) for r in conn.execute(
                    "SELECT id,filename,received,file_size FROM software_uploads WHERE teacher_id=? AND expires>? "
                    "ORDER BY expires DESC", (int(user["id"]), int(time.time()))).fetchall()]
        elif not tool:
            context["result"] = library.catalog(conn, user, **search)
    if teacher:
        context = _build_manage_template_context(request, user, page_title="辅助工具",
                                                 active_page="software_tools", extra=context)
    return templates.TemplateResponse(request, "software_tools.html", context, headers=PRIVATE)


@router.get("/api/software-tools")
def listing(user: Viewer, search: Annotated[dict, Depends(filters)]):
    with get_db_connection() as conn:
        return JSONResponse(library.catalog(conn, user, **search), headers=PRIVATE)


@router.get("/api/software-tools/challenge")
def start(user: Teacher):
    return JSONResponse(uploads.challenge(int(user["id"])), headers=PRIVATE)


@router.post("/api/software-tools/prepare")
def prepare(payload: Prepare, user: Teacher):
    return JSONResponse(uploads.prepare(int(user["id"]), payload), headers=PRIVATE)


@router.put("/api/software-tools/uploads/{identity}")
async def upload(identity: Key, request: Request, user: Teacher, offset: int = Query(ge=0, le=config.MAX_UPLOAD_SIZE_BYTES)):
    if request.headers.get("content-type") != "application/octet-stream":
        raise HTTPException(415, "需要二进制分片")
    length = request.headers.get("content-length", "")
    if not length.isdecimal() or len(length) > 10 or not 0 < int(length) <= uploads.CHUNK:
        raise HTTPException(413, "分片大小无效")
    if not _PART_SLOTS.acquire(blocking=False):
        raise HTTPException(429, "上传繁忙，请稍后重试续传", headers={"Retry-After": "3"})
    try:
        block = bytearray()
        async for chunk in request.stream():
            if len(block) + len(chunk) > int(length):
                raise HTTPException(413, "分片过大")
            block.extend(chunk)
        if len(block) != int(length):
            raise HTTPException(422, "分片传输中断")
        return await run_in_threadpool(uploads.append, int(user["id"]), identity, offset, block)
    finally:
        _PART_SLOTS.release()


@router.post("/api/software-tools/uploads/{identity}/complete")
def complete(identity: Key, user: Teacher):
    return JSONResponse(uploads.complete(int(user["id"]), identity), headers=PRIVATE)


@router.delete("/api/software-tools/uploads/{identity}")
def cancel(identity: Key, user: Teacher):
    return uploads.cancel(int(user["id"]), identity)


@router.post("/api/software-tools")
def publish(payload: Publish, user: Teacher):
    return library.publish(int(user["id"]), payload)


@router.patch("/api/software-tools/{identity}")
def edit(identity: Key, payload: Edit, user: Teacher):
    return library.change(int(user["id"]), identity, payload.revision, payload)


@router.delete("/api/software-tools/{identity}")
def remove(identity: Key, user: Teacher, revision: int = Query(ge=1, lt=2**63 - 1)):
    return library.change(int(user["id"]), identity, revision, None)


@router.get("/api/software-tools/{identity}")
def details(identity: Key, user: Viewer):
    with get_db_connection() as conn:
        return JSONResponse(library.get_tool(conn, user, identity), headers=PRIVATE)


@router.get("/api/software-tools/{identity}/download")
@router.head("/api/software-tools/{identity}/download")
def download(identity: Key, user: Viewer, request: Request):
    with get_db_connection() as conn:
        item = library.get_tool(conn, user, identity)
    ensure_download_allowed(item["file_size"], resource_label="安装包")
    path = resolve_global_file_path(item["file_hash"])
    if not path or path.stat().st_size != item["file_size"]:
        raise HTTPException(410, "安装包不可用，请联系上传教师")
    if "," in request.headers.get("range", ""):
        raise HTTPException(416, "请使用单段下载", headers={"Content-Range": f"bytes */{item['file_size']}"})
    return FileResponse(path, filename=item["filename"], media_type="application/octet-stream",
                        headers={**PRIVATE, "Content-Encoding": "identity", "ETag": '"' + item["file_hash"] + '"'})
