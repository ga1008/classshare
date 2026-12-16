"""Safe metadata & inline preview builder shared by private messages and feedback reports."""
from __future__ import annotations

import mimetypes
from pathlib import Path
from typing import Any
import zipfile

from fastapi import HTTPException

from .file_preview_service import decode_text_bytes, infer_file_preview_profile

MAX_TEXT_PREVIEW_BYTES = 512 * 1024
MAX_ARCHIVE_LIST_ENTRIES = 100

SAFE_INLINE_MIME_TYPES = frozenset({
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
    "application/pdf",
    "audio/mpeg",
    "audio/mp3",
    "audio/wav",
    "audio/x-wav",
    "audio/ogg",
    "audio/webm",
    "audio/mp4",
    "audio/aac",
    "audio/flac",
    "video/mp4",
    "video/webm",
    "video/ogg",
})

IMAGE_EXTENSIONS = frozenset({"png", "jpg", "jpeg", "gif", "webp", "bmp"})
VIDEO_EXTENSIONS = frozenset({"mp4", "webm", "ogv", "mov", "m4v"})
AUDIO_EXTENSIONS = frozenset({"mp3", "wav", "ogg", "m4a", "aac", "flac", "opus"})
ARCHIVE_EXTENSIONS = frozenset({"zip", "rar", "7z", "tar", "gz", "tgz", "bz2", "xz"})
OFFICE_EXTENSIONS = frozenset({"doc", "docx", "xls", "xlsx", "ppt", "pptx", "odt", "ods", "odp"})


def _extract_ext(filename: str) -> str:
    clean = str(filename or "").strip()
    if "." not in clean:
        return ""
    return clean.rsplit(".", 1)[-1].lower()


def is_safe_inline_media(mime_type: str | None, filename: str = "") -> bool:
    normalized = str(mime_type or "").split(";", 1)[0].strip().lower()
    ext = _extract_ext(filename)
    # Never serve HTML/SVG/XML inline from user-uploaded attachment endpoints.
    if ext in {"html", "htm", "xhtml", "svg", "xml"} or normalized in {
        "text/html",
        "application/xhtml+xml",
        "image/svg+xml",
        "application/xml",
        "text/xml",
    }:
        return False
    if normalized in SAFE_INLINE_MIME_TYPES:
        return True
    if ext == "pdf":
        return True
    if ext in {"png", "jpg", "jpeg", "gif", "webp"}:
        return True
    if ext in {"mp4", "webm", "ogv"}:
        return True
    if ext in {"mp3", "wav", "ogg", "m4a", "aac", "flac"}:
        return True
    return False


def classify_attachment_kind(filename: str, mime_type: str | None = None) -> dict[str, str]:
    ext = _extract_ext(filename)
    normalized_mime = str(mime_type or "").split(";", 1)[0].strip().lower()
    if not normalized_mime or normalized_mime == "application/octet-stream":
        normalized_mime = (mimetypes.guess_type(filename)[0] or "application/octet-stream").lower()

    if ext in IMAGE_EXTENSIONS or (normalized_mime.startswith("image/") and ext != "svg" and normalized_mime != "image/svg+xml"):
        return {"kind": "image", "type_label": "图片", "ext": ext, "mime_type": normalized_mime}
    if ext == "pdf" or normalized_mime == "application/pdf":
        return {"kind": "pdf", "type_label": "PDF 文档", "ext": ext or "pdf", "mime_type": "application/pdf"}
    if ext in VIDEO_EXTENSIONS or normalized_mime.startswith("video/"):
        return {"kind": "video", "type_label": "视频", "ext": ext, "mime_type": normalized_mime}
    if ext in AUDIO_EXTENSIONS or normalized_mime.startswith("audio/"):
        return {"kind": "audio", "type_label": "音频", "ext": ext, "mime_type": normalized_mime}
    if ext in ARCHIVE_EXTENSIONS or normalized_mime in {
        "application/zip",
        "application/x-zip-compressed",
        "application/x-rar-compressed",
        "application/vnd.rar",
        "application/x-7z-compressed",
        "application/gzip",
        "application/x-tar",
    }:
        return {"kind": "archive", "type_label": "压缩包", "ext": ext or "zip", "mime_type": normalized_mime}
    if ext in OFFICE_EXTENSIONS:
        label_map = {
            "doc": "Word 文档",
            "docx": "Word 文档",
            "xls": "Excel 表格",
            "xlsx": "Excel 表格",
            "ppt": "PPT 演示",
            "pptx": "PPT 演示",
        }
        return {"kind": "office", "type_label": label_map.get(ext, "办公文档"), "ext": ext, "mime_type": normalized_mime}

    profile = infer_file_preview_profile(filename, normalized_mime)
    if profile["preview_type"] == "markdown":
        return {"kind": "markdown", "type_label": "Markdown", "ext": ext or "md", "mime_type": "text/markdown"}
    if profile["preview_type"] == "text" or ext in {"svg", "html", "htm", "xml"}:
        return {
            "kind": "text",
            "type_label": profile.get("type_label") or (ext.upper() if ext else "文本"),
            "ext": ext,
            "mime_type": normalized_mime,
        }
    return {
        "kind": "file",
        "type_label": ext.upper() if ext else "文件",
        "ext": ext,
        "mime_type": normalized_mime,
    }


def _inspect_zip_entries(file_path: Path) -> tuple[list[dict[str, Any]], int, bool]:
    """Read ZIP central directory metadata only (never decompresses entry payloads)."""
    entries: list[dict[str, Any]] = []
    try:
        with zipfile.ZipFile(file_path, "r") as zf:
            infos = zf.infolist()
            total = len(infos)
            for info in infos[:MAX_ARCHIVE_LIST_ENTRIES]:
                raw_name = str(info.filename or "")
                # Attempt clean UTF-8/GBK display for Windows-zipped Chinese filenames.
                display_name = raw_name
                if not (info.flag_bits & 0x800):
                    try:
                        display_name = raw_name.encode("cp437").decode("gb18030")
                    except (UnicodeEncodeError, UnicodeDecodeError):
                        display_name = raw_name
                entries.append({
                    "name": display_name,
                    "size": int(info.file_size or 0),
                    "compressed_size": int(info.compress_size or 0),
                    "is_dir": bool(info.is_dir()),
                })
            return entries, total, total > MAX_ARCHIVE_LIST_ENTRIES
    except (zipfile.BadZipFile, OSError, RuntimeError):
        return [], 0, False


def build_attachment_preview_payload(
    file_path: Path,
    *,
    filename: str,
    mime_type: str | None,
    file_size: int,
    inline_url: str,
    download_url: str,
) -> dict[str, Any]:
    info = classify_attachment_kind(filename, mime_type)
    kind = info["kind"]
    payload: dict[str, Any] = {
        "filename": filename,
        "mime_type": info["mime_type"],
        "file_size": int(file_size or 0),
        "ext": info["ext"],
        "kind": kind,
        "type_label": info["type_label"],
        "inline_url": inline_url,
        "download_url": download_url,
        "previewable": kind in {"image", "pdf", "video", "audio", "markdown", "text"},
    }

    if kind in {"markdown", "text"}:
        try:
            with file_path.open("rb") as handle:
                raw_bytes = handle.read(MAX_TEXT_PREVIEW_BYTES + 1)
        except OSError:
            payload["previewable"] = False
            payload["notice"] = "暂时无法读取文件内容，请下载后查看。"
            return payload

        truncated = len(raw_bytes) > MAX_TEXT_PREVIEW_BYTES
        sample = raw_bytes[:MAX_TEXT_PREVIEW_BYTES]
        # Avoid breaking a multibyte UTF-8 sequence right at the truncation cut.
        if truncated:
            for trim in range(4):
                try:
                    text_content, encoding = decode_text_bytes(sample[: len(sample) - trim] if trim else sample)
                    break
                except HTTPException:
                    text_content, encoding = "", ""
            else:
                text_content, encoding = "", ""
        else:
            try:
                text_content, encoding = decode_text_bytes(sample)
            except HTTPException:
                text_content, encoding = "", ""

        if text_content or not sample:
            payload["text_content"] = text_content
            payload["encoding"] = encoding or "utf-8"
            payload["truncated"] = truncated
        else:
            payload["kind"] = "file"
            payload["previewable"] = False
            payload["notice"] = "该文件为二进制或暂不支持的编码格式，请下载后查看。"
        return payload

    if kind == "archive" and (info["ext"] == "zip" or info["mime_type"] in {"application/zip", "application/x-zip-compressed"}):
        entries, total, truncated = _inspect_zip_entries(file_path)
        if entries:
            payload["archive_entries"] = entries
            payload["archive_total_entries"] = total
            payload["archive_truncated"] = truncated
            payload["previewable"] = True
        else:
            payload["notice"] = "压缩包内容列表暂不可解析，请下载后查看。"
        return payload

    if not payload["previewable"]:
        payload["notice"] = f"当前格式（{info['type_label']}）请下载后使用本地应用打开。"
    return payload
