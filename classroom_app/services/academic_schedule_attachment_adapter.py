"""The application results grid's separate 补课附件 upload dialog."""
from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

from .academic_schedule_adjustment_adapter import fetch_application_headers


class _AttachmentForm(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.active = False
        self.forms = 0
        self.action = ""
        self.files = []
        self.fields = []
        self.inputs = {}

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "form":
            self.active = "multipartForm" in (values.get("id"), values.get("name"))
            if self.active:
                self.forms += 1
                self.action = values.get("action") or ""
        elif tag == "input":
            for key in (values.get("name"), values.get("id")):
                if key:
                    self.inputs[key] = values.get("value") or ""
            if self.active and values.get("name") and "disabled" not in values:
                name, kind = values["name"], (values.get("type") or "text").lower()
                if kind == "file":
                    self.files.append(name)
                elif kind == "hidden":
                    self.fields.append((name, values.get("value") or ""))

    def handle_endtag(self, tag):
        if tag == "form":
            self.active = False


def _upload_setting(entry, name):
    match = re.search(rf"""\b{re.escape(name)}\s*=\s*(?:["']([^"']*)["']|(\d+)\b)""", entry)
    if match:
        return match.group(1) if match.group(1) is not None else match.group(2)
    document = _AttachmentForm()
    document.feed(entry)
    if name in document.inputs:
        return document.inputs[name]
    raise ValueError("教务未返回补课附件上传条件，请在教务核对。")


async def upload_makeup_attachment(client, page, attachment):
    """Upload exactly one nonempty file via the school's own dialog, including approval/time rules."""
    from .academic_schedule_draft_push_service import (
        _request, _headers, _multipart, ENTRY_PATH, GNMKDM, ZF_ATTACHMENT_MIME,
    )

    ttk_id, jxb_id = page["ttk_id"], page["jxb_id"]
    name, content = attachment
    if not content:
        raise ValueError("教务不能上传空的补课附件。")
    params = {"xnm": page["xnm"], "xqm": page["xqm"]}
    rows = await fetch_application_headers(client, params)
    row = next((row for row in rows if row["ttk_id"] == ttk_id and row["jxb_id"] == jxb_id), None)
    if row is None:
        raise ValueError("当前教务申请已变化，请同步教务状态。")
    entry = await _request(client, "GET", ENTRY_PATH, label="读取补课附件上传条件", headers=_headers(html=True))
    if _upload_setting(entry.text, "ttkbkfjsfshtghsc") == "1" and row["shzt"] != "3":
        raise ValueError("教务规定审核通过后才能上传补课附件。")
    if _upload_setting(entry.text, "ttkbkfjscsjkz"):
        window = await _request(client, "POST", "/tkgl/ttksq_cxBkfjsjkz.html", label="查询补课附件上传时段",
                                params={"gnmkdm": GNMKDM}, data={"ttk_id": ttk_id}, headers=_headers())
        try:
            result = window.json()
        except ValueError as exc:
            raise ValueError("教务未返回有效的补课附件上传时段。") from exc
        if str(result) == "1":
            raise ValueError("当前不在教务允许的补课附件上传时段。")

    dialog = await _request(client, "POST", "/tkgl/ttksq_cxScfjView.html", label="打开教务补课附件区域",
                            params={"gnmkdm": GNMKDM}, data={"ttk_id": ttk_id}, headers=_headers(html=True))
    form = _AttachmentForm()
    form.feed(dialog.text)
    action = dialog.url.join(form.action)
    if (form.forms != 1 or len(form.files) != 1 or not form.action
            or (action.scheme, action.netloc) != (dialog.url.scheme, dialog.url.netloc)
            or not re.search(r"fj|file|upload", action.path.rsplit("/", 1)[-1], re.I)):
        raise ValueError("教务补课附件窗口缺少可识别的上传表单。")
    ids = [value for key, value in form.fields if key == "ttk_id"] + action.params.get_list("ttk_id")
    if any(value != ttk_id for value in ids):
        raise ValueError("教务补课附件表单对应的申请已变化。")
    if not ids:
        form.fields.append(("ttk_id", ttk_id))
    if "gnmkdm" not in action.params:
        action = action.copy_add_param("gnmkdm", GNMKDM)
    mime = ZF_ATTACHMENT_MIME.get(Path(name).suffix.lower(), "application/octet-stream")
    parts = [*_multipart(form.fields), (form.files[0], (name, content, mime))]
    saved = await _request(client, "POST", str(action), label="上传教务补课附件", files=parts, headers=_headers())
    if "成功" not in saved.text or "失败" in saved.text:
        raise ValueError("教务未确认补课附件上传成功。")
    rows = await fetch_application_headers(client, params)
    verified = any(row["ttk_id"] == ttk_id and row["jxb_id"] == jxb_id
                   and row["bkfjmc"] == name and row["bkfjlj"] for row in rows)
    if not verified:
        raise ValueError("申请结果列表未显示本次补课附件的文件名与下载记录。")
