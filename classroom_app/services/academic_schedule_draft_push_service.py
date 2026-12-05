"""Save timetable edit drafts into the 教务系统 (正方) 调停课申请 *draft* list.

Read the complete application list before replacing a term or uploading selected
changes. The school's conflict action saves immediately on a clean result. Only
an explicitly accepted soft conflict requires a separate save request. Persist
the returned detail identifier and verify header fields and proof attachments.

It never calls the 提交 endpoint. Submitting stays a human action inside 教务:
the teacher signs in, reviews the saved drafts and presses 提交申请 there
(see docs/course-schedule-editor-2026-09.md).
"""

from __future__ import annotations

import asyncio
import html
import io
import json
import logging
import re
import zipfile
import uuid
from contextvars import ContextVar
from time import monotonic
from contextlib import contextmanager
from pathlib import Path
from html.parser import HTMLParser
from typing import Any

import httpx

from ..database import get_db_connection
from .academic_integration_service import load_teacher_academic_access_method, open_authenticated_academic_client
from .schedule_editor_service import (
    describe_slot, get_draft, list_drafts, update_draft_remote_state, occurrence_key, ScheduleEditError,
    lock_editor_operation, renew_editor_operation, release_editor_operation,
)
from .academic_schedule_sync_service import _find_semester
from .schedule_editor_reconciliation import replace_editor_applications, remove_replaced_proofs, _same_move
from .semester_identity_service import identity_from_year_term

logger = logging.getLogger(__name__)
_remote_lease = ContextVar("schedule_editor_lease", default=None)

GNMKDM = "N2122"
ENTRY_PATH = f"/tkgl/ttksq_cxTtksqIndex.html?information=1&doType=details&gnmkdm={GNMKDM}&layout=default"
FORM_VIEW_PATH = "/tkgl/ttksq_cxTtksqView.html"
CONFLICT_CHECK_PATH = f"/tkgl/ttksq_cxConflictCtzt.html?gnmkdm={GNMKDM}"
SAVE_DETAIL_PATH = f"/tkgl/ttksq_cxSaveTtksj.html?gnmkdm={GNMKDM}"
DELETE_DETAIL_PATH = f"/tkgl/ttksq_scTtksqsj.html?gnmkdm={GNMKDM}"
UPDATE_REASON_PATH = f"/tkgl/ttksq_cxUpdateTkyy.html?gnmkdm={GNMKDM}"
ZF_REASON_MAX = 180                       # #tkyy validate stringMaxLength:180
ZF_NOTE_MAX = 500
ZF_ATTACHMENT_SUFFIXES = {".jpg", ".jpeg", ".png", ".doc", ".docx", ".pdf", ".zip", ".rar"}
ZF_ATTACHMENT_MAX_BYTES = 10 * 1024 * 1024  # filehandle maxSize/maxTotal 10MB, maxCount 1
ZF_ATTACHMENT_MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".pdf": "application/pdf",
                      ".doc": "application/msword", ".zip": "application/zip", ".rar": "application/octet-stream",
                      ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
HTTP_TIMEOUT_SECONDS = 25.0
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
TK_TYPE_CODE = "01"          # 调课类别：调课
TK_FLOW_ID = "TKGL_TK"       # spl_id for 调课

# conflictNum bit meanings taken from the 教务 page script (index_ttksq.js).
CONFLICT_BITS = {
    1: "学生冲突（超出允许范围）", 2: "教师冲突", 4: "场地冲突", 8: "该时间段已申请过",
    16: "课表冲突", 32: "学生冲突", 64: "该停课信息已补课", 128: "实践课冲突",
}
HARD_CONFLICT_BITS = (8, 64)     # 教务 itself refuses these outright
MAX_CONFLICT_DETAILS = 80        # ctxxList can enumerate every clashing student; keep a bounded copy


class DraftPushError(ValueError):
    pass


def week_bitmask(weeks: list[int] | int) -> int:
    values = [weeks] if isinstance(weeks, int) else list(weeks)
    return sum(1 << (int(week) - 1) for week in values if int(week) >= 1)


def section_bitmask(sections: list[int]) -> int:
    return sum(1 << (int(section) - 1) for section in sections if int(section) >= 1)


def describe_conflict(conflict_num: int) -> str:
    labels = [label for bit, label in CONFLICT_BITS.items() if conflict_num & bit]
    return "，".join(labels) or f"冲突代码 {conflict_num}"


# ---------------------------------------------------------------------------
# Form page parsing
# ---------------------------------------------------------------------------

class _FormHTML(HTMLParser):
    """Collect hidden/text input values by id and the ``<option>`` rows of #tdlb."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.inputs: dict[str, str] = {}
        self.tdlb_options: list[dict[str, str]] = []
        self._in_tdlb = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key: (value or "") for key, value in attrs}
        tag = tag.lower()
        if tag == "input":
            key = values.get("id") or values.get("name")
            if key and key not in self.inputs:
                self.inputs[key] = values.get("value", "")
        elif tag == "select" and values.get("id") == "tdlb":
            self._in_tdlb = True
        elif tag == "option" and self._in_tdlb:
            self.tdlb_options.append({"value": values.get("value", ""), "spl_id": values.get("spl_id", "")})

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "select":
            self._in_tdlb = False


def _inline_list(page_html: str, name: str) -> list[dict[str, Any]]:
    match = re.search(rf"\b{re.escape(name)}\s*=\s*eval\(", page_html)
    if not match:
        return []
    start = match.end()
    if start >= len(page_html) or page_html[start] != "[":
        return []
    try:
        value, _ = json.JSONDecoder().raw_decode(page_html, start)
    except ValueError as exc:
        raise DraftPushError(f"教务表单中的 {name} 数据无法解析。") from exc
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def parse_form_page(page_html: str) -> dict[str, Any]:
    """Structured view of the 调停课申请 form page for one teaching class."""
    if len(page_html) > MAX_RESPONSE_BYTES:
        raise DraftPushError("教务表单响应过大，停止解析。")
    document = _FormHTML()
    document.feed(page_html)
    inputs = document.inputs
    required = ("ttk_id", "jxb_id", "xnm", "xqm")
    missing = [key for key in required if not inputs.get(key)]
    if missing:
        raise DraftPushError("教务调停课表单缺少字段：" + "、".join(missing) + "（可能登录失效或页面协议变化）。")
    option = next((o for o in document.tdlb_options if o["value"] == TK_TYPE_CODE), None)
    if option is None or option.get("spl_id") != TK_FLOW_ID:
        raise DraftPushError("教务当前不允许发起「调课」类别申请，请登录教务系统核对。")
    return {
        "ttk_id": inputs["ttk_id"], "jxb_id": inputs["jxb_id"], "xnm": inputs["xnm"], "xqm": inputs["xqm"],
        "xqh_id": inputs.get("xqh_id", ""), "xsxy2": inputs.get("xsxy2", ""), "kkbm_id": inputs.get("kkbm_id", ""),
        "sfzf": inputs.get("sfzf", ""), "max_week": int(inputs.get("skzdzc") or 0) or None,
        "max_section": int(inputs.get("dqjc") or 0) or None,
        "slots": _inline_list(page_html, "modelList"),
        "existing_details": _inline_list(page_html, "tkxxList"),
        # 待提交 rows of the open draft application; they carry the header fields (tkyy/tksm/tksmfjm/fjm).
        "draft_details": _inline_list(page_html, "tjModelList"),
    }


def _int_csv(value: Any) -> list[int]:
    return sorted(int(part) for part in re.split(r"[,，]", str(value or "")) if part.strip().isdigit())


def find_original_slot(slots: list[dict[str, Any]], original: dict[str, Any]) -> dict[str, Any] | None:
    """Match a lesson occurrence to the class's official slot: same weekday,
    week bit set in ``zc`` and identical section list."""
    week = int(original.get("week") or 0)
    weekday = int(original.get("weekday") or 0)
    sections = sorted(int(s) for s in original.get("sections") or [])
    for slot in slots:
        try:
            zc = int(str(slot.get("zc") or "0"))
        except ValueError:
            continue
        if int(str(slot.get("xqj") or 0) or 0) != weekday or not zc & (1 << (week - 1)):
            continue
        if _int_csv(slot.get("jcarr")) == sections:
            return slot
    return None


def find_existing_detail(details: list[dict[str, Any]], original: dict[str, Any]) -> dict[str, Any] | None:
    week = int(original.get("week") or 0)
    weekday = int(original.get("weekday") or 0)
    sections = sorted(int(s) for s in original.get("sections") or [])
    for detail in details:
        if int(str(detail.get("xqj") or 0) or 0) != weekday:
            continue
        if week not in _int_csv(detail.get("zcarr")) or _int_csv(detail.get("jcarr")) != sections:
            continue
        return detail
    return None


def _reject_unverified_existing_detail(page: dict[str, Any], draft: dict[str, Any]) -> None:
    # The save form's tkxxList contains the original slot, not the complete
    # proposed slot. Matching it cannot prove that our intended move was saved.
    # The separate published snapshot can be stale, so it cannot establish that
    # fact either. Preserve the local draft and require a remote review instead
    # of linking an unrelated change or creating a duplicate detail.
    if find_existing_detail(page["existing_details"], draft["original"]) is not None:
        raise DraftPushError(
            "教务已有该原课次的调整记录，但当前表单无法核对完整拟安排；"
            "未自动关联或重复保存。请先在教务核对并处理已有调整，再重试。"
        )


def _verify_withdrawable_detail(page: dict[str, Any], draft: dict[str, Any]) -> None:
    if page["ttk_id"] != draft["remote_ttk_id"]:
        raise DraftPushError("教务当前草稿申请已变化，原申请可能已经提交；未撤回，请到教务核对。")
    details = [row for row in page["existing_details"]
               if str(row.get("ttkxx_id") or "") == draft["remote_detail_id"]]
    if len(details) != 1:
        raise DraftPushError("教务当前申请中未找到唯一的原草稿明细；未撤回，请到教务核对。")
    detail, original = details[0], draft["original"]
    # One locally saved occurrence must not delete a remote detail that was
    # subsequently changed to cover several weeks or a different lesson.
    if (find_existing_detail(details, original) is None
            or _int_csv(detail.get("zcarr")) != [int(original["week"])]
            or (detail.get("jxb_id") and str(detail["jxb_id"]) != draft["teaching_class_id"])
            or (original.get("room_id") and str(detail.get("cd_id") or "") != original["room_id"])):
        raise DraftPushError("教务草稿明细的原安排与本地记录不一致；未撤回，请到教务核对。")


def build_detail_form(page: dict[str, Any], slot: dict[str, Any], draft: dict[str, Any]) -> list[tuple[str, str]]:
    """The exact field set the browser posts for 保存草稿 (``getDatas()`` map +
    the ``#ajaxForm`` inputs), as an ordered multipart list."""
    original, proposed = draft["original"], draft["proposed"]
    y_week, y_day, y_sections = int(original["week"]), int(original["weekday"]), [int(s) for s in original["sections"]]
    x_week, x_day, x_sections = int(proposed["week"]), int(proposed["weekday"]), [int(s) for s in proposed["sections"]]
    teacher_id = str(slot.get("jgh_id") or "")
    teacher_name = str(slot.get("jsxm") or "")
    y_room_id = str(slot.get("cd_id") or "")
    y_room_name = str(slot.get("jxdd") or slot.get("cdmc") or original.get("room") or "")
    x_room_id = str(proposed.get("room_id") or "") or y_room_id
    x_room_name = str(proposed.get("room") or "") or y_room_name
    if not teacher_id or not y_room_id:
        raise DraftPushError("教务原课次缺少教师或场地标识，无法保存草稿。")
    previous = _application_header_state(page) or {}
    reason, note = build_application_reason([draft], previous.get("reason", ""), previous.get("note", ""))
    fields: list[tuple[str, str]] = [
        ("ttk_id", page["ttk_id"]), ("xnm", page["xnm"]), ("xqm", page["xqm"]), ("jxb_id", page["jxb_id"]),
        ("xqh_id", page.get("xqh_id", "")), ("xsxy2", page.get("xsxy2", "")), ("kkbm_id", page.get("kkbm_id", "")),
        ("sfzj", page.get("sfzf", "")), ("tklxdm", TK_TYPE_CODE), ("bdlb", ""), ("spl_id", TK_FLOW_ID),
        ("yzcd", str(week_bitmask(y_week))), ("yxqj", str(y_day)), ("yjc", str(section_bitmask(y_sections))),
        ("xzcd", str(week_bitmask(x_week))), ("xxqj", str(x_day)), ("xjc", str(section_bitmask(x_sections))),
        ("zcd", str(week_bitmask(x_week))), ("xqj", str(x_day)), ("jc", str(section_bitmask(x_sections))),
        # #ajaxForm inputs (the browser serialises the whole form alongside the map)
        ("qymc", ""), ("tkrq", ""), ("yjgh_id", teacher_id), ("yjsxm", teacher_name), ("ycd_id", y_room_id), ("ycdmc", y_room_name),
        ("tkrq", ""), ("xjsxm", teacher_name), ("xjgh_id", teacher_id), ("xcdmc", x_room_name), ("xcd_id", x_room_id),
        *_header_form_fields(page, reason, note),
    ]
    return fields


def _multipart(fields: list[tuple[str, str]]) -> list[tuple[str, tuple[None, str]]]:
    return [(name, (None, value)) for name, value in fields]


def _headers(*, html: bool = False) -> dict[str, str]:
    return {
        "Accept": "text/html,*/*;q=0.8" if html else "application/json,text/javascript,*/*;q=0.8",
        "X-Requested-With": "XMLHttpRequest",
        "Referer": "https://jwxt.gxufl.com" + ENTRY_PATH,
    }


async def _request(client: httpx.AsyncClient, method: str, path: str, *, label: str, **kwargs: Any) -> httpx.Response:
    # A long, paginated school read may precede this write. Recheck ownership before
    # continuing, without holding a database connection during HTTP calls.
    lease = _remote_lease.get()
    if lease and monotonic() - lease[1] >= 60:
        _renew(*lease[0])
        _remote_lease.set((lease[0], monotonic()))
    try:
        response = await client.request(method, path, timeout=HTTP_TIMEOUT_SECONDS, **kwargs)
    except httpx.HTTPError as exc:
        raise DraftPushError(f"{label}请求失败（{type(exc).__name__}）。") from exc
    if 300 <= response.status_code < 400 or "login_" in response.url.path.lower():
        raise DraftPushError(f"{label}：教务登录会话已失效，请重新验证教务账号。")
    if not 200 <= response.status_code < 300:
        raise DraftPushError(f"{label}失败（HTTP {response.status_code}）。")
    if len(response.content) > MAX_RESPONSE_BYTES:
        raise DraftPushError(f"{label}响应过大。")
    return response


def _json_or_none(response: httpx.Response) -> Any:
    text = response.text.strip()
    if not text or text == "null":
        return None
    try:
        return json.loads(text)
    except ValueError:
        return text


async def open_form_page(client: httpx.AsyncClient, *, jxb_id: str, xnm: str, xqm: str) -> dict[str, Any]:
    response = await _request(
        client, "POST", FORM_VIEW_PATH, label="打开教务调停课表单",
        params={"jxb_id": jxb_id, "xnm": xnm, "xqm": xqm, "time": "0", "gnmkdm": GNMKDM}, headers=_headers(html=True),
    )
    page = parse_form_page(response.text)
    if page["jxb_id"] != jxb_id or (page["xnm"], page["xqm"]) != (xnm, xqm):
        raise DraftPushError("教务返回的表单教学班或学期与请求不一致。")
    return page


async def _save_one(client: httpx.AsyncClient, page: dict[str, Any], draft: dict[str, Any], *, force: bool,
                    force_note: str) -> dict[str, Any]:
    slot = find_original_slot(page["slots"], draft["original"])
    if slot is None:
        raise DraftPushError("教务正式课表中未找到该原课次（可能已被调整或本地课表过期），请先同步教务课表。")
    _reject_unverified_existing_detail(page, draft)
    fields = build_detail_form(page, slot, draft)
    check = await _request(client, "POST", CONFLICT_CHECK_PATH, label="教务冲突检测", files=_multipart(fields), headers=_headers())
    result = _json_or_none(check)
    conflict = conflict_outcome(result)
    if conflict["conflict_num"]:
        message = conflict["message"]
        if conflict["hard"] or not force:
            return {"status": "conflict", "ttk_id": page["ttk_id"], "message": message, "conflict": conflict}
        fields = fields + [("sfctttk", "1"), ("ctskapqk", force_note or "已与相关方沟通，按新安排上课"), ("ttkctlx", message)]
        saved = await _request(client, "POST", SAVE_DETAIL_PATH, label="保存教务草稿", files=_multipart(fields), headers=_headers())
        result = _json_or_none(saved)
    # The school's no-conflict response is already the save receipt. A second POST duplicates the application.
    detail_id, label = "", ""
    if isinstance(result, dict):
        detail_id = str(result.get("ttkxx_id") or "").split(",")[0]
        label = str(result.get("bcName") or "")
    if not detail_id:
        raise DraftPushError(f"教务未返回草稿明细标识：{str(result)[:200]}")
    return {"status": "pushed", "ttk_id": page["ttk_id"], "detail_id": detail_id, "label": label,
            "message": "已保存到教务调停课草稿（待提交）。" + (f"教务冲突提示：{conflict['message']}" if conflict["conflict_num"] else "")}


def conflict_outcome(payload: Any) -> dict[str, Any]:
    """Normalise a ``ttksq_cxConflictCtzt`` answer.

    Verified 2026-09-27: ``ctxxList`` items are UPPERCASE-keyed (CTLX 冲突类型 / MC 对象 / JXBMC / KCMC /
    XQJ / JC / ZCD, student rows add XH / BJ / XB); ``conflictXs`` is the student subset. One clash can list
    every affected student, so keep a bounded copy plus the counts.
    """
    if not isinstance(payload, dict) or not re.fullmatch(r"[0-9]+", str(payload.get("conflictNum", ""))):
        raise DraftPushError("教务未返回有效的冲突检测或保存回执，请同步教务状态后重试。")
    conflict_num = int(payload["conflictNum"])
    details = payload.get("ctxxList") if isinstance(payload, dict) and isinstance(payload.get("ctxxList"), list) else []
    students = payload.get("conflictXs") if isinstance(payload, dict) and isinstance(payload.get("conflictXs"), list) else []
    hard = any(conflict_num & bit for bit in HARD_CONFLICT_BITS)
    return {"conflict_num": conflict_num, "hard": hard, "message": describe_conflict(conflict_num) if conflict_num else "",
            "details": details[:MAX_CONFLICT_DETAILS], "detail_count": len(details), "student_count": len(students)}


# ---------------------------------------------------------------------------
# Application header: 调动原因 / 备注 / 附件 (one per 教务 application = teaching class)
# ---------------------------------------------------------------------------

def _unique_texts(values: list[str]) -> list[str]:
    seen: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in seen:
            seen.append(text)
    return seen


def _normalized(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(str(text or ""))).strip()


def build_application_reason(drafts: list[dict[str, Any]], existing: str = "", existing_note: str = "") -> tuple[str, str]:
    """Preserve the school header verbatim and append only new information."""
    def merge(current, field, label, maximum):
        parts = {p.strip() for p in current.split("；")}
        additions = _unique_texts([p for draft in drafts for p in str(draft.get(field) or "").split("；")])
        combined = "；".join([*([current] if current else []), *[p for p in additions if p not in parts]])
        if len(combined) > maximum:
            raise DraftPushError(f"合并后的{label}超过教务 {maximum} 字上限，请缩短本次填写的内容后重试。")
        return combined
    return merge(existing, "reason", "调动原因", ZF_REASON_MAX), merge(existing_note, "note", "备注", ZF_NOTE_MAX)


def build_application_attachment(teacher_id: int, drafts: list[dict[str, Any]]) -> tuple[tuple[str, bytes] | None, str]:
    """教务 accepts exactly one attachment (jpg/png/pdf/doc/docx/zip/rar, ≤10MB).

    A single compatible proof is sent as-is; several proofs (or a type 教务 refuses,
    e.g. webp/txt) are bundled into one zip. Returns (file, warning)."""
    from .schedule_editor_service import ScheduleEditError, draft_proof_path

    files: dict[tuple[str, bytes], None] = {}
    total = 0
    size_warning = "证明材料合计超过教务 10MB 上限，未上传附件，请在教务手动上传。"
    for draft in drafts:
        for proof in draft.get("proofs") or []:
            try:
                path = draft_proof_path(teacher_id, draft["id"], str(proof.get("stored") or ""))
            except ScheduleEditError:
                return None, "所选证明材料已不可用，请重新添加后上传。"
            if not path.is_file():
                return None, "所选证明材料文件已丢失，请重新添加后上传。"
            with path.open("rb") as stream:
                content = stream.read(ZF_ATTACHMENT_MAX_BYTES + 1)
            file = (str(proof.get("name") or path.name), content)
            if file in files:
                continue
            total += len(content)
            if total > ZF_ATTACHMENT_MAX_BYTES:
                return None, size_warning
            files[file] = None
    if not files:
        return None, ""
    name, content = next(iter(files))
    if len(files) > 1 or Path(name).suffix.lower() not in ZF_ATTACHMENT_SUFFIXES:
        buffer = io.BytesIO()
        original_names = {name.casefold() for name, _content in files}
        used: set[str] = set()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, content in files:
                entry = name
                if entry.casefold() in used:
                    number = 2
                    while True:
                        entry = f"{number}-{name}"
                        if entry.casefold() not in used and entry.casefold() not in original_names:
                            break
                        number += 1
                used.add(entry.casefold())
                archive.writestr(entry, content)
        name, content = "调课证明材料.zip", buffer.getvalue()
    if len(content) > ZF_ATTACHMENT_MAX_BYTES:
        return None, size_warning
    return (name, content), ""


def _header_form_fields(page: dict[str, Any], reason: str, note: str) -> list[tuple[str, str]]:
    """Carry the other school-owned #ajaxForm values when changing reason or proof."""
    first = next(iter(page.get("draft_details") or []), {})
    fields = [(key, str(first.get(key) or "")) for key in ("xskcd", "jxnr", "yylb")]
    for key in ("skpthyh", "jtskwz", "gsbm_id", "gsbm", "kcssxfzr"):
        if key in first:
            fields.append((key, str(first.get(key) or "")))
    for key in ("sfyxsgt", "yyxzrgtbzdty"):
        value = str(first.get(key, "1" if key == "sfyxsgt" else ""))
        if value in ("1", "是"):
            fields.append((key, "1"))
    return [*fields, ("tkyy", reason), ("tksm", note)]


def _application_form(page: dict[str, Any], reason: str, note: str, attachment: tuple[str, bytes] | None) -> list[Any]:
    """The #ajaxForm submission ``saveTkyy`` posts (header fields + one ``myFile`` part)."""
    fields: list[tuple[str, str]] = [
        ("ttk_id", page["ttk_id"]), ("spl_id", TK_FLOW_ID), ("sfqxtj", "0"), ("bdlb", ""),
        *_header_form_fields(page, reason, note),
    ]
    parts: list[Any] = _multipart(fields)
    if attachment:
        name, content = attachment
        parts.append(("myFile", (name, content, ZF_ATTACHMENT_MIME.get(Path(name).suffix.lower(), "application/octet-stream"))))
    return parts


def _application_header_state(page: dict[str, Any]) -> dict[str, Any] | None:
    rows = page.get("draft_details") or []
    if not rows:
        return None
    first = rows[0]
    return {"reason": str(first.get("tkyy") or ""), "note": str(first.get("tksm") or ""),
            "has_attachment": str(first.get("tksmfjm") or "") == "1",
            "attachment_name": str(first.get("fjm") or "").strip()}


async def _sync_application(client: httpx.AsyncClient, page: dict[str, Any], teacher_id: int,
                            class_drafts: list[dict[str, Any]]) -> dict[str, Any]:
    """Write 调动原因/备注/附件 onto the open draft application, then read it back.

    Returns ``{"status": synced|unverified|skipped|failed, "message": ...}`` and never raises, so a
    header hiccup cannot undo details that 教务 already saved."""
    from .academic_schedule_attachment_adapter import upload_makeup_attachment

    previous = _application_header_state(page) or {}
    verified = {}
    try:
        reason, note = build_application_reason(class_drafts, previous.get("reason", ""), previous.get("note", ""))
        attachment, warning = await asyncio.to_thread(build_application_attachment, teacher_id, class_drafts)
        if not reason and not attachment:
            return {"status": "failed" if warning else "skipped", "message": warning or "未填写调动原因，请在教务补填。"}
        await _request(client, "POST", UPDATE_REASON_PATH, label="保存教务调动原因",
                       files=_application_form(page, reason, note, attachment), headers=_headers())
        fresh = await open_form_page(client, jxb_id=page["jxb_id"], xnm=page["xnm"], xqm=page["xqm"])
        if fresh["ttk_id"] != page["ttk_id"]:
            return {"status": "unverified", "message": "当前教务申请已变化，请同步后核对原因和附件。"}
        state = _application_header_state(fresh)
        if state:
            verified.update(reason=state["reason"], note=state["note"])
        if attachment:
            name = attachment[0]
            if state and state["has_attachment"] and state["attachment_name"] == name:
                verified.update(has_attachment=True, attachment_name=name)
            await upload_makeup_attachment(client, page, attachment)
            verified.update(has_makeup_attachment=True, makeup_attachment_name=name)
    except (ValueError, OSError, zipfile.BadZipFile) as exc:
        return {**verified, "status": "failed", "message": f"教务明细已保存。{exc}"}
    except Exception:
        logger.exception("Application header sync failed for teacher %s", teacher_id)
        return {"status": "failed", "message": "调动原因或附件写入时发生异常，请在教务核对。"}
    if warning:
        return {**verified, "status": "failed", "message": warning}
    if (state is None or _normalized(state["reason"]) != _normalized(reason)
            or _normalized(state["note"]) != _normalized(note)):
        return {**verified, "status": "unverified", "message": "教务未完整回显本次调动原因和备注，请在提交前核对。"}
    if attachment and not verified.get("has_attachment"):
        return {**verified, "status": "unverified", "message": "已核实补课附件可下载，普通申请附件未回显本次文件名，请在教务核对。"}
    return {**verified, "status": "synced", "message": ("调动原因和附件已写入教务，已在补课附件栏核实文件名和下载记录。"
                                           if attachment else "调动原因已写入教务草稿。")}



@contextmanager
def _remote_operation(teacher_id, year, term):
    token = uuid.uuid4().hex
    with get_db_connection() as conn:
        lock_editor_operation(conn, teacher_id, year, term, token)
        conn.commit()
    context_token = _remote_lease.set(((teacher_id, year, term, token), monotonic()))
    try:
        yield token
    finally:
        _remote_lease.reset(context_token)
        with get_db_connection() as conn:
            release_editor_operation(conn, teacher_id, year, term, token)
            conn.commit()


def _renew(teacher_id, year, term, token):
    with get_db_connection() as conn:
        renew_editor_operation(conn, teacher_id, year, term, token)
        conn.commit()


async def _read_applications(client, teacher_id, identity):
    from .academic_schedule_adjustment_adapter import fetch_editor_applications
    with get_db_connection() as conn:
        semester = _find_semester(conn, teacher_id, identity)
    if not semester:
        raise DraftPushError("请先同步该学期的教务课表，取得正式校历。")
    return await fetch_editor_applications(client, semester)


def _replace(teacher_id, year, term, token, requests, selected):
    with get_db_connection() as conn:
        renew_editor_operation(conn, teacher_id, year, term, token)
        matched, discarded, counts = replace_editor_applications(conn, teacher_id, year, term, requests, selected)
        conn.commit()
    remove_replaced_proofs(teacher_id, discarded)
    return matched, counts


async def sync_application_status(teacher_id: int, *, year: str, term: str) -> dict[str, Any]:
    identity = identity_from_year_term(year, term)
    if identity is None:
        return {"status": "invalid_semester", "message": "学年学期无效。"}
    with get_db_connection() as conn:
        credential = load_teacher_academic_access_method(conn, teacher_id, school_code="gxufl")
    if not credential:
        return {"status": "missing_credential", "message": "请先验证并保存教务账号。"}
    try:
        with _remote_operation(teacher_id, year, term) as token:
            async with open_authenticated_academic_client(credential) as (client, profile, _login):
                if profile.school_code != "gxufl":
                    raise DraftPushError("当前学校尚未启用调课同步。")
                requests = await _read_applications(client, teacher_id, identity)
            _, counts = _replace(teacher_id, year, term, token, requests, ())
        return {"status": "success", **counts, "message": (
            f"已同步教务 {counts['application_count']} 个申请、{counts['detail_count']} 条明细，"
            f"已清理 {counts['discarded']} 条本地待上传变更。")}
    except (ValueError, httpx.HTTPError) as exc:
        return {"status": "busy" if isinstance(exc, ScheduleEditError) else "failed", "message": str(exc)}


async def check_drafts_conflicts(teacher_id: int, *, year: str, term: str, draft_ids: list[int] | None = None) -> dict[str, Any]:
    """Legacy preview. The school's conflict action writes a detail, so only read the application list here."""
    identity = identity_from_year_term(year, term)
    if identity is None:
        return {"status": "invalid_semester", "message": "学年学期无效。", "results": []}
    with get_db_connection() as conn:
        credential = load_teacher_academic_access_method(conn, teacher_id, school_code="gxufl")
        drafts = list_drafts(conn, teacher_id, year, term)
    if not credential:
        return {"status": "missing_credential", "message": "请先验证并保存教务账号。", "results": []}
    results = []
    wanted = set(draft_ids or ())
    try:
        async with open_authenticated_academic_client(credential) as (client, profile, _login):
            if profile.school_code != "gxufl":
                raise DraftPushError("当前学校尚未启用调课同步。")
            requests = await _read_applications(client, teacher_id, identity)
        for draft in drafts:
            if draft["status"] == "pushed" or (wanted and draft["id"] not in wanted):
                continue
            found = any(_same_move(draft, req, detail) for req in requests if req["status"] in ("draft", "pending", "approved")
                        for detail in req["details"])
            results.append({"draft_id": draft["id"], "teaching_class_id": draft["teaching_class_id"],
                            "course_name": draft["course_name"], "original_label": draft["original_label"],
                            "proposed_label": draft["proposed_label"], "status": "already" if found else "unchecked",
                            "message": "教务已有相同的调整。" if found else "教务列表未见相同调整，上传时由教务检查冲突。"})
    except (ValueError, httpx.HTTPError) as exc:
        return {"status": "failed", "message": str(exc), "results": []}
    return {"status": "success", "results": results, "message": "已核对教务申请列表，实际冲突将在上传时检测。"}


def _record_school_header(conn, teacher_id, year, term, page, header):
    facts = {key: header[key] for key in ("attachment_name", "has_attachment", "makeup_attachment_name", "has_makeup_attachment")
             if key in header}
    if "reason" in header or "note" in header:
        conn.execute("""UPDATE teacher_schedule_edit_drafts SET reason=COALESCE(?, reason),note=COALESCE(?, note)
            WHERE teacher_id=? AND academic_year=? AND academic_term=? AND remote_ttk_id=? AND teaching_class_id=?""",
            (header.get("reason"), header.get("note"), teacher_id, year, term, page["ttk_id"], page["jxb_id"]))
    if not facts:
        return
    rows = conn.execute("""SELECT id,remote_snapshot_json FROM teacher_schedule_edit_drafts
        WHERE teacher_id=? AND academic_year=? AND academic_term=? AND remote_ttk_id=? AND teaching_class_id=?""",
        (teacher_id, year, term, page["ttk_id"], page["jxb_id"])).fetchall()
    for row in rows:
        school = json.loads(row["remote_snapshot_json"] or "{}")
        school.update(facts)
        conn.execute("UPDATE teacher_schedule_edit_drafts SET remote_snapshot_json=? WHERE id=?",
                     (json.dumps(school, ensure_ascii=False), row["id"]))


async def sync_application_reasons(teacher_id: int, *, year: str, term: str, draft_ids: list[int] | None = None) -> dict[str, Any]:
    try:
        with _remote_operation(teacher_id, year, term) as token:
            return await _sync_application_reasons(teacher_id, year=year, term=term, token=token, draft_ids=draft_ids)
    except ScheduleEditError as exc:
        return {"status": "busy", "message": str(exc), "results": []}


async def _upload_approved_proofs(client, teacher_id, year, term, token, page, members):
    from .academic_schedule_attachment_adapter import upload_makeup_attachment

    attachment, warning = await asyncio.to_thread(build_application_attachment, teacher_id, members)
    if not attachment or warning:
        raise DraftPushError(warning or "请先选择需要补传的证明材料。")
    await upload_makeup_attachment(client, page, attachment)
    with get_db_connection() as conn:
        renew_editor_operation(conn, teacher_id, year, term, token)
        _record_school_header(conn, teacher_id, year, term, page, {"makeup_attachment_name": attachment[0], "has_makeup_attachment": True})
        for draft in members:
            conn.execute("UPDATE teacher_schedule_edit_drafts SET proof_json='[]' WHERE id=?", (draft["id"],))
        conn.commit()
    remove_replaced_proofs(teacher_id, members)
    return {"status": "synced", "message": f"教务已确认补课附件「{attachment[0]}」。"}


async def _sync_application_reasons(teacher_id, *, year, term, token, draft_ids):
    """Re-send 原因/附件 for drafts already saved to 教务 (e.g. saved before this was supported,
    or edited afterwards). Only touches applications that are still unsubmitted drafts."""
    teacher_id = int(teacher_id)
    identity = identity_from_year_term(year, term)
    if identity is None:
        return {"status": "invalid_semester", "message": "学年学期无效。", "results": []}
    xnm, xqm = identity.as_xnm_xqm()
    with get_db_connection() as conn:
        credential = load_teacher_academic_access_method(conn, teacher_id, school_code="gxufl")
        drafts = list_drafts(conn, teacher_id, year, term)
    if not credential:
        return {"status": "missing_credential", "message": "请先在教务系统对接设置中验证并保存账号。", "results": []}
    groups = {}
    wanted = set(draft_ids) if draft_ids is not None else None
    for draft in drafts:
        if wanted is not None and draft["id"] not in wanted:
            continue
        # Approved proof replacement always requires a specific user-selected application.
        if draft["can_withdraw"] or (wanted is not None and draft["can_upload_makeup"] and draft["proofs"]):
            key = (draft["teaching_class_id"], draft["remote_ttk_id"], draft["remote_status"])
            groups.setdefault(key, []).append(draft)
    if not groups:
        return {"status": "nothing", "message": "没有可写入的申请或待上传材料。", "results": []}
    results = []
    try:
        async with open_authenticated_academic_client(credential) as (client, profile, _login):
            if profile.school_code != "gxufl":
                raise DraftPushError("当前学校尚未启用调课附件上传。")
            for (jxb_id, request_id, status), members in groups.items():
                _renew(teacher_id, year, term, token)
                try:
                    if status == "approved":
                        page = {"jxb_id": jxb_id, "ttk_id": request_id, "xnm": xnm, "xqm": xqm}
                        header = await _upload_approved_proofs(client, teacher_id, year, term, token, page, members)
                    else:
                        page = await open_form_page(client, jxb_id=jxb_id, xnm=xnm, xqm=xqm)
                        if page["ttk_id"] != request_id:
                            header = {"status": "skipped", "message": "该申请已在教务提交或变化，请同步教务状态。"}
                        else:
                            header = await _sync_application(client, page, teacher_id, members)
                            with get_db_connection() as conn:
                                _record_school_header(conn, teacher_id, year, term, page, header)
                                conn.commit()
                except (ValueError, OSError, httpx.HTTPError) as exc:
                    header = {"status": "failed", "message": str(exc)}
                results.append({"teaching_class_id": jxb_id, "request_id": request_id,
                                "course_name": members[0]["course_name"], **header})
    except (ValueError, httpx.HTTPError) as exc:
        message = str(exc) if isinstance(exc, ValueError) else "教务系统访问失败。"
        return {"status": "failed", "message": message, "results": results}
    except Exception:
        logger.exception("Application reason re-sync failed for teacher %s", teacher_id)
        return {"status": "failed", "message": "写入调动原因时发生未知错误，请稍后重试。", "results": results}
    synced = sum(1 for r in results if r["status"] == "synced")
    return {"status": "success" if synced == len(results) else ("partial" if synced else "failed"),
            "message": f"已为 {synced}/{len(results)} 个教务申请写入调动原因和材料。", "results": results}


async def push_drafts_to_academic_system(teacher_id: int, *, year: str, term: str, draft_ids: list[int] | None = None,
                                         force: bool = False, force_note: str = "", force_draft_ids: list[int] | None = None) -> dict[str, Any]:
    identity = identity_from_year_term(year, term)
    if identity is None:
        return {"status": "invalid_semester", "message": "学年学期无效。", "results": []}
    try:
        with _remote_operation(teacher_id, year, term) as token:
            return await _upload(teacher_id, year, term, identity, token, draft_ids, force, force_note, force_draft_ids)
    except ScheduleEditError as exc:
        return {"status": "busy", "message": str(exc), "results": []}


async def _upload(teacher_id, year, term, identity, token, draft_ids, force, force_note, force_draft_ids):
    xnm, xqm = identity.as_xnm_xqm()
    with get_db_connection() as conn:
        credential = load_teacher_academic_access_method(conn, teacher_id, school_code="gxufl")
        drafts = list_drafts(conn, teacher_id, year, term)
    if not credential:
        return {"status": "missing_credential", "message": "请先验证并保存教务账号。", "results": []}
    wanted = set(draft_ids) if draft_ids is not None else None
    forced = set(force_draft_ids or ())
    targets = [d for d in drafts if d["status"] != "pushed" and (wanted is None or d["id"] in wanted)]
    if not targets:
        return {"status": "nothing", "message": "没有待上传的变更。", "results": []}
    groups = {}
    for draft in targets:
        groups.setdefault(draft["teaching_class_id"], []).append(draft)
    results = []
    counts = None
    batch_error = ""
    try:
        async with open_authenticated_academic_client(credential) as (client, profile, _login):
            if profile.school_code != "gxufl":
                raise DraftPushError("当前学校尚未启用调课上传。")
            requests = await _read_applications(client, teacher_id, identity)
            matched, counts = _replace(teacher_id, year, term, token, requests, {d["id"] for d in targets})
            open_origins = {occurrence_key(req["teaching_class_id"], detail["original"])
                            for req in requests if req["status"] in ("draft", "pending", "unknown")
                            for detail in req["details"]}
            await _request(client, "GET", ENTRY_PATH, label="打开教务调停课页面", headers=_headers(html=True))
            for jxb_id, members in groups.items():
                page = None
                for draft in members:
                    _renew(teacher_id, year, term, token)
                    outcome = matched.get(draft["id"])
                    if not outcome and occurrence_key(jxb_id, draft["original"]) in open_origins:
                        outcome = {"status": "conflict", "message": "教务已有该原课次的其他申请，请先处理该申请。",
                                   "conflict": {"hard": True, "conflict_num": 8}}
                    try:
                        if not outcome:
                            if page is None:
                                page = await open_form_page(client, jxb_id=jxb_id, xnm=xnm, xqm=xqm)
                            outcome = await _save_one(client, page, draft, force=force or draft["id"] in forced, force_note=force_note)
                        if outcome["status"] == "pushed" and not outcome.get("already"):
                            page["existing_details"].append({"ttkxx_id": outcome["detail_id"], "xqj": draft["original"]["weekday"],
                                "zcarr": str(draft["original"]["week"]), "jcarr": ",".join(map(str, draft["original"]["sections"]))})
                    except DraftPushError as exc:
                        outcome = {"status": "failed", "message": str(exc)}
                    results.append({"draft_id": draft["id"], "teaching_class_id": jxb_id, "course_name": draft["course_name"],
                                    "original_label": draft["original_label"], "proposed_label": draft["proposed_label"], **outcome})
                # A timed-out earlier upload may already have progressed to approval. Its detail is
                # authoritative; deliver selected proof via the independent makeup slot only.
                approved_proofs = {}
                for draft in members:
                    match = matched.get(draft["id"])
                    if not match or match["remote_status"] == "draft" or not draft["proofs"]:
                        continue
                    approved_proofs.setdefault((match["ttk_id"], match["remote_status"]), []).append(draft)
                for (rid, status), proof_members in approved_proofs.items():
                    _renew(teacher_id, year, term, token)
                    try:
                        if status != "approved":
                            raise DraftPushError("调课明细已提交，所选材料已保留，可在审核通过后补传。")
                        header = await _upload_approved_proofs(client, teacher_id, year, term, token,
                            {"jxb_id": jxb_id, "ttk_id": rid, "xnm": xnm, "xqm": xqm}, proof_members)
                    except (ValueError, OSError, httpx.HTTPError) as exc:
                        header = {"status": "failed", "message": str(exc)}
                    ids = {d["id"] for d in proof_members}
                    for item in results:
                        if item["draft_id"] in ids:
                            item["application"] = header
                            item["message"] += header["message"]
                class_results = [r for r in results if r["teaching_class_id"] == jxb_id and r["status"] == "pushed"
                                 and r.get("remote_status", "draft") == "draft"]
                if class_results:
                    _renew(teacher_id, year, term, token)
                    if page is None:
                        page = await open_form_page(client, jxb_id=jxb_id, xnm=xnm, xqm=xqm)
                    current = [r for r in class_results if r["ttk_id"] == page["ttk_id"]]
                    if current:
                        ids = {r["draft_id"] for r in current}
                        header = await _sync_application(client, page, teacher_id, [d for d in members if d["id"] in ids])
                        for item in current:
                            item["application"] = header
                            item["message"] += header["message"]
                    for item in class_results:
                        if item["ttk_id"] != page["ttk_id"]:
                            item["application"] = {"status": "unverified", "message": "申请已变化，请同步后核对原因及附件。"}
                            item["message"] += item["application"]["message"]
    except (ValueError, httpx.HTTPError) as exc:
        batch_error = str(exc) if isinstance(exc, ValueError) else "教务系统访问中断，请重新同步核对结果。"
    except Exception:
        logger.exception("Schedule upload interrupted for teacher %s", teacher_id)
        batch_error = "上传过程中连接中断，请重新同步核对结果。"
    if counts is None:
        return {"status": "failed", "message": batch_error or "未取得教务申请列表，清单未修改。", "results": []}
    completed = {r["draft_id"] for r in results}
    for draft in targets:
        if draft["id"] not in completed:
            results.append({"draft_id": draft["id"], "teaching_class_id": draft["teaching_class_id"],
                            "course_name": draft["course_name"], "original_label": draft["original_label"],
                            "proposed_label": draft["proposed_label"], "status": "failed", "message": batch_error})
    with get_db_connection() as conn:
        renew_editor_operation(conn, teacher_id, year, term, token)
        for item in results:
            update_draft_remote_state(conn, item["draft_id"], status=item["status"], remote_ttk_id=item.get("ttk_id", ""),
                remote_detail_id=item.get("detail_id", ""), remote_label=item.get("label", ""),
                remote_message=item.get("message", ""), conflict=item.get("conflict"), pushed=item["status"] == "pushed")
        headers = {(item["ttk_id"], item["teaching_class_id"]): item["application"] for item in results if item.get("application")}
        for (rid, class_id), header in headers.items():
            _record_school_header(conn, teacher_id, year, term, {"ttk_id": rid, "jxb_id": class_id}, header)
        conn.commit()
    pushed = sum(r["status"] == "pushed" for r in results)
    conflicts = sum(r["status"] == "conflict" for r in results)
    failed = len(results) - pushed - conflicts
    headers_failed = sum((r.get("application") or {}).get("status") in ("failed", "unverified", "skipped") for r in results)
    parts = [f"教务已记录 {pushed} 项"]
    if conflicts:
        parts.append(f"{conflicts} 项存在教务冲突")
    if failed:
        parts.append(f"{failed} 项失败")
    if headers_failed:
        parts.append(f"{headers_failed} 项原因或附件待补传")
    if batch_error:
        parts.append(batch_error)
    complete = pushed and not (failed or conflicts or headers_failed or batch_error)
    return {"status": "success" if complete else ("partial" if pushed else "failed"), "results": results,
            "message": "，".join(parts) + "。待提交草稿需在教务点击「提交申请」。", **counts,
            "pushed": pushed, "conflicts": conflicts, "failed": failed, "batch_error": batch_error}


async def withdraw_draft_from_academic_system(teacher_id: int, draft_id: int) -> dict[str, Any]:
    with get_db_connection() as conn:
        draft = get_draft(conn, teacher_id, draft_id)
    if not draft:
        return {"status": "not_found", "message": "草稿不存在。"}
    try:
        with _remote_operation(teacher_id, draft["year"], draft["term"]):
            return await _withdraw(teacher_id, draft_id)
    except ScheduleEditError as exc:
        return {"status": "busy", "message": str(exc)}


async def _withdraw(teacher_id, draft_id):
    """Delete one saved detail from the 教务 draft (撤回), then unlock locally."""
    teacher_id = int(teacher_id)
    with get_db_connection() as conn:
        credential = load_teacher_academic_access_method(conn, teacher_id, school_code="gxufl")
        draft = get_draft(conn, teacher_id, int(draft_id))
    if draft is None:
        return {"status": "not_found", "message": "草稿不存在。"}
    if draft["status"] != "pushed":
        return {"status": "nothing", "message": "该变更尚未保存到教务，无需撤回。"}
    if draft["remote_status"] != "draft":
        return {"status": "failed", "message": "已提交的教务申请不能从草稿撤回。"}
    if not draft["remote_ttk_id"] or not draft["remote_detail_id"]:
        return {"status": "failed", "message": "缺少原教务申请或明细标识，无法安全撤回，请到教务核对。"}
    if not credential:
        return {"status": "missing_credential", "message": "请先在教务系统对接设置中验证并保存账号。"}
    identity = identity_from_year_term(draft["year"], draft["term"])
    if identity is None:
        return {"status": "failed", "message": "草稿学年学期无效，无法撤回。"}
    xnm, xqm = identity.as_xnm_xqm()
    try:
        async with open_authenticated_academic_client(credential) as (client, profile, _login):
            if profile.school_code != "gxufl":
                raise DraftPushError("当前学校尚未启用调停课草稿撤回。")
            await _request(client, "GET", ENTRY_PATH, label="打开教务调停课页面", headers=_headers(html=True))
            page = await open_form_page(client, jxb_id=draft["teaching_class_id"], xnm=xnm, xqm=xqm)
            _verify_withdrawable_detail(page, draft)
            await _request(client, "POST", DELETE_DETAIL_PATH, label="撤回教务草稿",
                           data={"ttkxx_id": draft["remote_detail_id"]}, headers=_headers())
            page = await open_form_page(client, jxb_id=draft["teaching_class_id"], xnm=xnm, xqm=xqm)
            if page["ttk_id"] != draft["remote_ttk_id"]:
                raise DraftPushError("撤回后教务申请标识发生变化，未确认删除结果；本地继续保留已保存状态，请到教务核对。")
            if any(str(d.get("ttkxx_id")) == draft["remote_detail_id"] for d in page["existing_details"]):
                raise DraftPushError("教务未删除该草稿明细，可能该申请已提交，请登录教务系统处理。")
    except (ValueError, httpx.HTTPError) as exc:
        message = str(exc) if isinstance(exc, ValueError) else "教务系统访问失败，未撤回草稿。"
        return {"status": "failed", "message": message}
    with get_db_connection() as conn:
        if draft["event_key"].startswith("school-detail:"):
            conn.execute("UPDATE teacher_schedule_edit_drafts SET event_key=? WHERE teacher_id=? AND id=?",
                         (f"withdrawn-detail:{draft['id']}", teacher_id, draft["id"]))
        update_draft_remote_state(conn, draft["id"], status="draft", remote_message="已从教务草稿撤回，可继续修改。")
        conn.commit()
    return {"status": "success", "message": "已从教务草稿撤回，可继续修改后再次保存。"}
