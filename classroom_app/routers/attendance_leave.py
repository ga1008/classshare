"""Private, bounded leave intake shared by classroom and home entry points."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import hashlib
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from starlette.datastructures import UploadFile

from ..database import get_db_connection
from ..dependencies import get_current_user
from ..services import attendance_leave_recognition as recognition
from ..services import attendance_leave_service as leaves
from ..services.chat_image_derivatives import run_chat_image_processing
from ..services.trusted_network_service import require_same_origin

router = APIRouter(prefix="/api/attendance")
_active = set()


@contextmanager
def _admit(user):
    actor = (user["role"], user["id"])
    if actor in _active or len(_active) >= 8:
        raise HTTPException(429, {"code": "leave_busy", "message": "请假材料正在处理中，请稍后重试。"},
                            headers={"Retry-After": "5"})
    _active.add(actor)
    try:
        yield
    finally:
        _active.discard(actor)


def _with_db(action, *args):
    with get_db_connection() as conn:
        return action(conn, *args)


@router.post("/leave")
async def submit_attendance_leave(request: Request, response: Response, user: dict = Depends(get_current_user)):
    require_same_origin(request)
    response.headers["Cache-Control"] = "private, no-store"
    if user.get("role") not in {"student", "teacher"}:
        raise HTTPException(403, "此账号不能登记请假。")
    if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
        raise recognition.invalid("请通过上传请假条或学生请假入口提交。")
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > recognition.MAX_TOTAL_BYTES + 512 * 1024:
        raise recognition.invalid("本次提交的图片合计不能超过 24 MiB。")
    with _admit(user):
        async with request.form(max_files=recognition.MAX_IMAGES + 1, max_fields=4) as form:
            if set(form) - {"files", "description", "request_key", "offering_id"}:
                raise recognition.invalid("请假表单字段无效，请刷新再试。")
            if any(len(form.getlist(field)) > 1 for field in ("description", "request_key", "offering_id")):
                raise recognition.invalid("请假表单含重复字段，请刷新再试。")
            files = form.getlist("files")
            description = str(form.get("description") or "").strip()
            try:
                key = str(UUID(str(form["request_key"])))
                offering = int(form["offering_id"]) if form.get("offering_id") else None
                if offering is not None and (offering <= 0 or user["role"] != "teacher"):
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                raise recognition.invalid("请假提交标识或课堂信息无效，请刷新再试。")
            if len(files) > recognition.MAX_IMAGES or not all(isinstance(f, UploadFile) for f in files):
                raise recognition.invalid("一次最多上传 6 张同一次请假的截图或照片。")
            if user["role"] == "student" and (not files or description):
                raise recognition.invalid("请上传请假截图或照片。" + recognition.GUIDE)
            if user["role"] == "teacher" and (not description or len(description) > 3000):
                raise recognition.invalid("请用 1—3000 字描述学生及本次请假。")
            if offering is not None:
                await asyncio.to_thread(_with_db, leaves.local.require_teacher, offering, user)
            hashes, total = [], 0
            for file in files:
                if file.size is not None and file.size > recognition.MAX_FILE_BYTES:
                    raise recognition.invalid("每张请假图片不能超过 8 MiB。")
                content = await file.read(recognition.MAX_FILE_BYTES + 1)
                total += len(content)
                if not content or len(content) > recognition.MAX_FILE_BYTES or total > recognition.MAX_TOTAL_BYTES:
                    raise recognition.invalid("请上传非空图片，每张最多 8 MiB，合计最多 24 MiB。")
                hashes.append(hashlib.sha256(content).hexdigest())
                await file.seek(0)
                del content
            fingerprint = recognition.fingerprint(user["role"], description, hashes, offering)
            saved = await asyncio.to_thread(_with_db, leaves.receipt, user, key, fingerprint)
            if saved is not None:
                return saved
            images = [await run_chat_image_processing(recognition.prepare_image, await file.read())
                      for file in files]
        data = await recognition.recognize(user["role"], description, images)
        return await asyncio.to_thread(_with_db, leaves.register, user, key, fingerprint, data, hashes, offering)
