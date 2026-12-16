"""Rich structured preview for 公文 files (Word / Excel / CSV / PDF / Image).

Solves the limitation where DOCX/DOC/XLS/CSV attachments were flattened into raw
Markdown pipe text inside ``<pre>`` blocks and Excel sheets dropped merged cells:

- ``.docx``: parses OOXML body order (headings, paragraphs, tables) with exact
  ``gridSpan`` (``colspan``), ``vMerge`` (``rowspan``), column width ratios,
  alignment, and shading.
- ``.doc``: converts to ``.docx`` via the guarded LibreOffice helper (cached by
  SHA-256) and runs the same OOXML parser; degrades cleanly to Markdown-table
  structuring when LibreOffice is unavailable.
- ``.xlsx`` / ``.xls`` / ``.csv`` / ``.tsv``: parses multi-sheet workbooks with
  real merged-cell ranges (``colspan`` / ``rowspan``), clean date/number
  formatting, alignments, bold headers, and column widths.
- Optional native PDF preview (``render_gongwen_part_pdf``) delegates to
  ``document_render_service`` on demand when the teacher switches to「原版版式」.

Works on the fly for BOTH newly parsed documents and already-cached documents
in PostgreSQL/SQLite without requiring a full backfill re-parse.
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import mimetypes
import re
from datetime import date, datetime, time as dt_time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from ..database import get_db_connection
from ..db.schema_gongwen import ensure_gongwen_schema
from . import material_scope_service as ms
from .file_preview_service import TEXT_CONTENT_ENCODINGS
from .gongwen_archive_service import ARCHIVE_EXTS, resolve_extracted_file
from .gongwen_document_sync_service import (
    GONGWEN_ATTACHMENT_DIR,
    ensure_local_attachment,
)
from .libreoffice_service import (
    LibreOfficeBusy,
    LibreOfficeConversionError,
    LibreOfficeUnavailable,
    convert_office_file,
    soffice_is_runnable,
)

DOCX_EXTS = {".docx"}
LEGACY_DOC_EXTS = {".doc"}
SPREADSHEET_EXTS = {".xlsx", ".xls", ".csv", ".tsv"}
PDF_EXTS = {".pdf"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
OFFICE_PDF_EXTS = {".doc", ".docx", ".xls", ".xlsx"}

MAX_PREVIEW_BLOCKS = 800
MAX_PREVIEW_TABLE_ROWS = 400
MAX_PREVIEW_TABLE_COLS = 40
MAX_PREVIEW_SHEETS = 16
MAX_FULL_XLSX_BYTES = 20 * 1024 * 1024

GONGWEN_PREVIEW_CACHE_DIR = GONGWEN_ATTACHMENT_DIR / "_preview_cache"

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_W_VAL = f"{{{_W_NS}}}val"
_W_FILL = f"{{{_W_NS}}}fill"
_W_W = f"{{{_W_NS}}}w"
_W_FIRST_LINE = f"{{{_W_NS}}}firstLine"
_W_FIRST_LINE_CHARS = f"{{{_W_NS}}}firstLineChars"

_MD_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$")
_TABLE_LABEL_RE = re.compile(r"^\[表格\s*(\d+)\]$")
_HEADING_STYLE_RE = re.compile(r"(?:heading|标题)\s*([1-6])", re.IGNORECASE)


def _format_cell_value(value: Any) -> tuple[str, bool]:
    """Return ``(formatted_text, is_numeric)`` for a spreadsheet cell value."""
    if value is None:
        return "", False
    if isinstance(value, bool):
        return ("是" if value else "否"), False
    if isinstance(value, datetime):
        if value.hour == 0 and value.minute == 0 and value.second == 0:
            return value.strftime("%Y-%m-%d"), False
        return value.strftime("%Y-%m-%d %H:%M"), False
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d"), False
    if isinstance(value, dt_time):
        return value.strftime("%H:%M"), False
    if isinstance(value, int):
        return str(value), True
    if isinstance(value, float):
        if value != value:  # NaN
            return "", False
        if value.is_integer() and abs(value) < 1e15:
            return str(int(value)), True
        return f"{value:.6f}".rstrip("0").rstrip("."), True
    text = str(value).strip()
    return text, False


def _is_nonwhite_fill(hex_color: str | None) -> bool:
    if not hex_color:
        return False
    raw = str(hex_color).strip().upper()
    if len(raw) == 8:  # ARGB from openpyxl
        if raw.startswith("00"):
            return False
        raw = raw[2:]
    if raw in {"", "AUTO", "FFFFFF", "000000", "NONE"}:
        return False
    return bool(re.fullmatch(r"[0-9A-F]{6}", raw))


def _normalize_align(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if raw in {"center", "centre"}:
        return "center"
    if raw in {"right", "end"}:
        return "right"
    if raw in {"both", "justify", "distribute"}:
        return "justify"
    return ""


# --------------------------------------------------------------------------- #
# DOCX structured parser (OOXML: paragraphs + tables with colspan / rowspan)
# --------------------------------------------------------------------------- #


def _extract_paragraph_text(p_el) -> str:
    """Extract paragraph text including line breaks (<w:br/>) and tabs (<w:tab/>)."""
    pieces: list[str] = []
    for node in p_el.iter():
        tag = node.tag.rsplit("}", 1)[-1] if "}" in node.tag else node.tag
        if tag == "t" and node.text:
            pieces.append(node.text)
        elif tag == "tab":
            pieces.append("  ")
        elif tag == "br":
            pieces.append("\n")
    return "".join(pieces).strip()


def _paragraph_is_bold(p_el) -> bool:
    runs = p_el.findall(f".//{{{_W_NS}}}r")
    text_runs = 0
    bold_runs = 0
    for run in runs:
        text = "".join(t.text or "" for t in run.findall(f".//{{{_W_NS}}}t")).strip()
        if not text:
            continue
        text_runs += 1
        rpr = run.find(f"{{{_W_NS}}}rPr")
        if rpr is not None:
            b_el = rpr.find(f"{{{_W_NS}}}b")
            if b_el is not None and str(b_el.get(_W_VAL) or "true").lower() not in {"0", "false"}:
                bold_runs += 1
    return text_runs > 0 and bold_runs == text_runs


def _paragraph_align(p_el) -> str:
    ppr = p_el.find(f"{{{_W_NS}}}pPr")
    if ppr is None:
        return ""
    jc = ppr.find(f"{{{_W_NS}}}jc")
    return _normalize_align(jc.get(_W_VAL) if jc is not None else "")


def _paragraph_has_indent(p_el) -> bool:
    ppr = p_el.find(f"{{{_W_NS}}}pPr")
    if ppr is None:
        return False
    ind = ppr.find(f"{{{_W_NS}}}ind")
    if ind is None:
        return False
    for attr in (_W_FIRST_LINE, _W_FIRST_LINE_CHARS):
        val = ind.get(attr)
        if val:
            try:
                if int(val) > 0:
                    return True
            except ValueError:
                pass
    return False


def _paragraph_heading_level(p_el, style_name: str) -> int:
    match = _HEADING_STYLE_RE.search(style_name or "")
    if match:
        return min(3, max(1, int(match.group(1))))
    ppr = p_el.find(f"{{{_W_NS}}}pPr")
    if ppr is not None:
        outline = ppr.find(f"{{{_W_NS}}}outlineLvl")
        if outline is not None:
            try:
                lvl = int(outline.get(_W_VAL) or "9")
                if 0 <= lvl <= 2:
                    return lvl + 1
            except ValueError:
                pass
    return 0


def _extract_cell_text(tc_el) -> str:
    """Extract all paragraph lines and any nested table rows inside a <w:tc>."""
    lines: list[str] = []
    for child in tc_el:
        tag = child.tag.rsplit("}", 1)[-1] if "}" in child.tag else child.tag
        if tag == "p":
            txt = _extract_paragraph_text(child)
            if txt:
                lines.append(txt)
        elif tag == "tbl":
            for tr in child.findall(f"{{{_W_NS}}}tr"):
                nested_cells = [
                    _extract_cell_text(nested_tc)
                    for nested_tc in tr.findall(f"{{{_W_NS}}}tc")
                ]
                joined = " | ".join(c for c in nested_cells if c)
                if joined:
                    lines.append(joined)
    return "\n".join(lines).strip()


def _cell_meta(tc_el) -> tuple[str, bool, bool]:
    """Return ``(align, bold, shaded)`` for a Word table cell."""
    shaded = False
    tc_pr = tc_el.find(f"{{{_W_NS}}}tcPr")
    if tc_pr is not None:
        shd = tc_pr.find(f"{{{_W_NS}}}shd")
        if shd is not None and _is_nonwhite_fill(shd.get(_W_FILL)):
            shaded = True

    align = ""
    paragraphs = tc_el.findall(f"{{{_W_NS}}}p")
    nonempty_ps = [p for p in paragraphs if _extract_paragraph_text(p)]
    if nonempty_ps:
        align = _paragraph_align(nonempty_ps[0])
        bold = all(_paragraph_is_bold(p) for p in nonempty_ps)
    else:
        bold = False
    return align, bold, shaded


def _docx_col_widths(tbl_el) -> list[float]:
    tbl_grid = tbl_el.find(f"{{{_W_NS}}}tblGrid")
    if tbl_grid is None:
        return []
    raw: list[float] = []
    for col in tbl_grid.findall(f"{{{_W_NS}}}gridCol")[:MAX_PREVIEW_TABLE_COLS]:
        try:
            w = float(col.get(_W_W) or 0)
        except ValueError:
            w = 0.0
        if w > 0:
            raw.append(w)
    total = sum(raw)
    if not raw or total <= 0:
        return []
    return [round(max(4.0, (w / total) * 100.0), 2) for w in raw]


def _parse_docx_table(tbl_el, index: int) -> dict[str, Any] | None:
    tr_list = tbl_el.findall(f"{{{_W_NS}}}tr")
    if not tr_list:
        return None

    col_widths = _docx_col_widths(tbl_el)
    rows_out: list[list[dict[str, Any]]] = []
    active_vmerge: dict[int, dict[str, Any]] = {}
    max_cols = len(col_widths)
    truncated = False
    has_explicit_header = False

    for row_idx, tr in enumerate(tr_list):
        if row_idx >= MAX_PREVIEW_TABLE_ROWS:
            truncated = True
            break
        tr_pr = tr.find(f"{{{_W_NS}}}trPr")
        is_tbl_header = tr_pr is not None and tr_pr.find(f"{{{_W_NS}}}tblHeader") is not None
        if is_tbl_header:
            has_explicit_header = True

        col_idx = 0
        if tr_pr is not None:
            grid_before = tr_pr.find(f"{{{_W_NS}}}gridBefore")
            if grid_before is not None:
                try:
                    col_idx = max(0, int(grid_before.get(_W_VAL) or 0))
                except ValueError:
                    col_idx = 0

        row_cells: list[dict[str, Any]] = []
        incremented_origins: set[int] = set()

        for tc in tr.findall(f"{{{_W_NS}}}tc"):
            if col_idx >= MAX_PREVIEW_TABLE_COLS:
                truncated = True
                break
            tc_pr = tc.find(f"{{{_W_NS}}}tcPr")
            colspan = 1
            if tc_pr is not None:
                gspan = tc_pr.find(f"{{{_W_NS}}}gridSpan")
                if gspan is not None:
                    try:
                        colspan = max(1, int(gspan.get(_W_VAL) or 1))
                    except ValueError:
                        colspan = 1
            colspan = min(colspan, MAX_PREVIEW_TABLE_COLS - col_idx)

            vmerge = tc_pr.find(f"{{{_W_NS}}}vMerge") if tc_pr is not None else None
            vmerge_val = (vmerge.get(_W_VAL) or "continue").lower() if vmerge is not None else None

            if vmerge is not None and vmerge_val != "restart":
                origin = active_vmerge.get(col_idx)
                if origin is not None:
                    if id(origin) not in incremented_origins:
                        origin["rowspan"] = int(origin.get("rowspan") or 1) + 1
                        incremented_origins.add(id(origin))
                    # Append any stray text inside continuation cell (rare Word quirk).
                    extra = _extract_cell_text(tc)
                    if extra:
                        origin["text"] = f"{origin['text']}\n{extra}".strip()
                    col_idx += colspan
                    continue

            cell_text = _extract_cell_text(tc)
            align, bold, shaded = _cell_meta(tc)
            cell: dict[str, Any] = {"text": cell_text}
            if colspan > 1:
                cell["colspan"] = colspan
            if align:
                cell["align"] = align
            if bold:
                cell["bold"] = True
            if shaded:
                cell["shaded"] = True
            if is_tbl_header:
                cell["header"] = True

            if vmerge is not None and vmerge_val == "restart":
                cell["rowspan"] = 1
                for c in range(col_idx, col_idx + colspan):
                    active_vmerge[c] = cell
            else:
                for c in range(col_idx, col_idx + colspan):
                    active_vmerge.pop(c, None)

            row_cells.append(cell)
            col_idx += colspan

        max_cols = max(max_cols, col_idx)
        rows_out.append(row_cells)

    # Clean up rowspan == 1 noise and prune empty trailing rows that aren't part of merges.
    for row in rows_out:
        for cell in row:
            if cell.get("rowspan") == 1:
                cell.pop("rowspan", None)

    has_any_text = any(
        cell.get("text") for row in rows_out for cell in row
    )
    if not rows_out or not has_any_text:
        return None

    # Heuristic header tagging only when row 0 looks like a true column header or section banner.
    if not has_explicit_header and rows_out:
        first_row = rows_out[0]
        nonempty = [c for c in first_row if c.get("text")]
        all_banner = bool(nonempty) and all(
            c.get("colspan", 1) > 1 or c.get("bold") or c.get("shaded") or c.get("align") == "center"
            for c in nonempty
        )
        if all_banner and len(rows_out) >= 2:
            for c in first_row:
                c["header"] = True

    return {
        "type": "table",
        "index": index,
        "row_count": len(rows_out),
        "col_count": max_cols,
        "col_widths": col_widths[:max_cols] if len(col_widths) >= max_cols else [],
        "truncated": truncated,
        "rows": rows_out,
    }


def parse_docx_structured(path: Path) -> dict[str, Any]:
    """Parse a ``.docx`` file into ordered rich blocks (headings, paragraphs, merged tables)."""
    from docx import Document
    from docx.oxml.table import CT_Tbl
    from docx.oxml.text.paragraph import CT_P
    from docx.text.paragraph import Paragraph

    document = Document(str(path))
    blocks: list[dict[str, Any]] = []
    table_count = 0
    truncated = False

    for child in document.element.body.iterchildren():
        if len(blocks) >= MAX_PREVIEW_BLOCKS:
            truncated = True
            break
        if isinstance(child, CT_P):
            text = _extract_paragraph_text(child)
            if not text:
                continue
            para = Paragraph(child, document)
            style_name = getattr(para.style, "name", "") or ""
            level = _paragraph_heading_level(child, style_name)
            align = _paragraph_align(child)
            bold = _paragraph_is_bold(child)
            if level > 0:
                block: dict[str, Any] = {"type": "heading", "level": level, "text": text}
                if align:
                    block["align"] = align
                blocks.append(block)
            else:
                block = {"type": "paragraph", "text": text}
                if align:
                    block["align"] = align
                if bold:
                    block["bold"] = True
                if _paragraph_has_indent(child):
                    block["indent"] = True
                blocks.append(block)
        elif isinstance(child, CT_Tbl):
            table_count += 1
            parsed_tbl = _parse_docx_table(child, table_count)
            if parsed_tbl:
                blocks.append(parsed_tbl)
            else:
                table_count -= 1

    return {
        "kind": "document",
        "blocks": blocks,
        "table_count": table_count,
        "truncated": truncated,
        "warnings": [],
    }


def parse_doc_structured(path: Path, fallback_text: str = "") -> dict[str, Any]:
    """Parse a legacy ``.doc`` file by converting to ``.docx`` (cached) when LibreOffice is available."""
    warnings: list[str] = []
    if soffice_is_runnable():
        try:
            file_hash = hashlib.sha256(path.read_bytes()).hexdigest()[:24]
            GONGWEN_PREVIEW_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            cached_docx = GONGWEN_PREVIEW_CACHE_DIR / f"doc_{file_hash}.docx"
            if not cached_docx.exists():
                converted = convert_office_file(path, "docx", timeout=60)
                tmp = cached_docx.with_suffix(".tmp")
                tmp.write_bytes(converted.output_bytes)
                tmp.replace(cached_docx)
            result = parse_docx_structured(cached_docx)
            if result.get("blocks"):
                return result
        except LibreOfficeBusy:
            warnings.append("文档排版引擎繁忙，当前展示结构化文本预览，稍后可重试。")
        except (LibreOfficeUnavailable, LibreOfficeConversionError, OSError, Exception) as exc:  # noqa: BLE001
            warnings.append(f"旧版 Word 原样解析降级：{str(exc)[:100]}")

    fallback = parse_markdown_text_to_blocks(fallback_text)
    fallback["warnings"] = [*warnings, *fallback.get("warnings", [])]
    return fallback


# --------------------------------------------------------------------------- #
# Spreadsheet structured parser (.xlsx / .xls / .csv / .tsv) with merged cells
# --------------------------------------------------------------------------- #


def _parse_xlsx_structured(path: Path) -> dict[str, Any]:
    import openpyxl
    from openpyxl.utils import get_column_letter

    use_readonly = path.stat().st_size > MAX_FULL_XLSX_BYTES
    wb = openpyxl.load_workbook(path, read_only=use_readonly, data_only=True)
    sheets: list[dict[str, Any]] = []
    warnings: list[str] = []
    any_truncated = False

    try:
        if len(wb.worksheets) > MAX_PREVIEW_SHEETS:
            warnings.append(f"工作簿共 {len(wb.worksheets)} 个工作表，当前预览前 {MAX_PREVIEW_SHEETS} 个。")
        for ws in wb.worksheets[:MAX_PREVIEW_SHEETS]:
            if use_readonly:
                rows_out: list[list[dict[str, Any]]] = []
                max_col = 0
                sheet_truncated = False
                for raw in ws.iter_rows(values_only=True):
                    vals = [_format_cell_value(v) for v in raw[:MAX_PREVIEW_TABLE_COLS]]
                    if any(t for t, _ in vals):
                        last_nonempty = max((i for i, (t, _) in enumerate(vals) if t), default=-1) + 1
                        max_col = max(max_col, last_nonempty)
                        rows_out.append([
                            {"text": t, **({"numeric": True} if num else {})}
                            for t, num in vals
                        ])
                    if len(rows_out) >= MAX_PREVIEW_TABLE_ROWS:
                        sheet_truncated = True
                        break
                if not rows_out or max_col == 0:
                    continue
                trimmed = [r[:max_col] for r in rows_out]
                sheets.append({
                    "sheet": str(ws.title),
                    "row_count": len(trimmed),
                    "col_count": max_col,
                    "col_widths": [],
                    "truncated": sheet_truncated,
                    "rows": trimmed,
                })
                any_truncated = any_truncated or sheet_truncated
                continue

            # Full openpyxl mode: preserves merged_cells, alignment, bold, fill, col widths!
            merge_top: dict[tuple[int, int], tuple[int, int]] = {}
            merge_covered: set[tuple[int, int]] = set()
            max_merge_r, max_merge_c = 0, 0
            for rng in ws.merged_cells.ranges:
                r1, c1, r2, c2 = rng.min_row, rng.min_col, rng.max_row, rng.max_col
                if r1 > MAX_PREVIEW_TABLE_ROWS or c1 > MAX_PREVIEW_TABLE_COLS:
                    continue
                er2 = min(r2, MAX_PREVIEW_TABLE_ROWS)
                ec2 = min(c2, MAX_PREVIEW_TABLE_COLS)
                merge_top[(r1, c1)] = (er2 - r1 + 1, ec2 - c1 + 1)
                max_merge_r = max(max_merge_r, er2)
                max_merge_c = max(max_merge_c, ec2)
                for r in range(r1, er2 + 1):
                    for c in range(c1, ec2 + 1):
                        if (r, c) != (r1, c1):
                            merge_covered.add((r, c))

            raw_max_row = ws.max_row or 0
            raw_max_col = ws.max_column or 0
            scan_max_row = min(raw_max_row, MAX_PREVIEW_TABLE_ROWS)
            scan_max_col = min(raw_max_col, MAX_PREVIEW_TABLE_COLS)
            sheet_truncated = raw_max_row > MAX_PREVIEW_TABLE_ROWS or raw_max_col > MAX_PREVIEW_TABLE_COLS

            # Determine tight bounding box of non-empty data (so blank trailing rows/cols vanish).
            last_row = 0
            last_col = 0
            for r in range(1, scan_max_row + 1):
                for c in range(1, scan_max_col + 1):
                    val = ws.cell(r, c).value
                    if val is not None and str(val).strip() != "":
                        span_r, span_c = merge_top.get((r, c), (1, 1))
                        last_row = max(last_row, r + span_r - 1)
                        last_col = max(last_col, c + span_c - 1)
            if last_row == 0 or last_col == 0:
                continue

            col_widths: list[int] = []
            for c in range(1, last_col + 1):
                dim = ws.column_dimensions.get(get_column_letter(c))
                width = getattr(dim, "width", None)
                if isinstance(width, (int, float)) and width > 0:
                    col_widths.append(int(max(64, min(360, width * 8.5 + 16))))
                else:
                    col_widths.append(0)

            rows_out = []
            for r in range(1, last_row + 1):
                row_cells: list[dict[str, Any]] = []
                for c in range(1, last_col + 1):
                    if (r, c) in merge_covered:
                        continue
                    cell_obj = ws.cell(r, c)
                    text, is_num = _format_cell_value(cell_obj.value)
                    span_r, span_c = merge_top.get((r, c), (1, 1))
                    span_r = min(span_r, last_row - r + 1)
                    span_c = min(span_c, last_col - c + 1)

                    entry: dict[str, Any] = {"text": text}
                    if span_c > 1:
                        entry["colspan"] = span_c
                    if span_r > 1:
                        entry["rowspan"] = span_r
                    if is_num:
                        entry["numeric"] = True

                    align = _normalize_align(getattr(cell_obj.alignment, "horizontal", ""))
                    if align:
                        entry["align"] = align
                    if getattr(cell_obj.font, "bold", False):
                        entry["bold"] = True
                    fill = cell_obj.fill
                    if fill and getattr(fill, "fill_type", None) == "solid":
                        fg = getattr(fill.fgColor, "rgb", None)
                        if isinstance(fg, str) and _is_nonwhite_fill(fg):
                            entry["shaded"] = True
                    row_cells.append(entry)
                rows_out.append(row_cells)

            sheets.append({
                "sheet": str(ws.title),
                "row_count": last_row,
                "col_count": last_col,
                "col_widths": col_widths,
                "truncated": sheet_truncated,
                "rows": rows_out,
            })
            any_truncated = any_truncated or sheet_truncated
    finally:
        wb.close()

    return {
        "kind": "spreadsheet",
        "sheets": sheets,
        "sheet_count": len(sheets),
        "truncated": any_truncated,
        "warnings": warnings,
    }


def _parse_xls_structured(path: Path) -> dict[str, Any]:
    import xlrd

    try:
        wb = xlrd.open_workbook(str(path), formatting_info=True)
    except Exception:  # noqa: BLE001 — some .xls omit BIFF formatting records
        wb = xlrd.open_workbook(str(path), formatting_info=False)

    sheets: list[dict[str, Any]] = []
    warnings: list[str] = []
    any_truncated = False

    if wb.nsheets > MAX_PREVIEW_SHEETS:
        warnings.append(f"工作簿共 {wb.nsheets} 个工作表，当前预览前 {MAX_PREVIEW_SHEETS} 个。")

    for sheet in wb.sheets()[:MAX_PREVIEW_SHEETS]:
        merge_top: dict[tuple[int, int], tuple[int, int]] = {}
        merge_covered: set[tuple[int, int]] = set()
        for rlo, rhi, clo, chi in getattr(sheet, "merged_cells", []) or []:
            if rlo >= MAX_PREVIEW_TABLE_ROWS or clo >= MAX_PREVIEW_TABLE_COLS:
                continue
            erhi = min(rhi, MAX_PREVIEW_TABLE_ROWS)
            echi = min(chi, MAX_PREVIEW_TABLE_COLS)
            merge_top[(rlo, clo)] = (erhi - rlo, echi - clo)
            for r in range(rlo, erhi):
                for c in range(clo, echi):
                    if (r, c) != (rlo, clo):
                        merge_covered.add((r, c))

        scan_rows = min(sheet.nrows, MAX_PREVIEW_TABLE_ROWS)
        scan_cols = min(sheet.ncols, MAX_PREVIEW_TABLE_COLS)
        sheet_truncated = sheet.nrows > MAX_PREVIEW_TABLE_ROWS or sheet.ncols > MAX_PREVIEW_TABLE_COLS

        def _xls_cell(r_idx: int, c_idx: int) -> tuple[str, bool]:
            ctype = sheet.cell_type(r_idx, c_idx)
            val = sheet.cell_value(r_idx, c_idx)
            if ctype == xlrd.XL_CELL_EMPTY:
                return "", False
            if ctype == xlrd.XL_CELL_DATE:
                try:
                    dt = xlrd.xldate_as_datetime(val, wb.datemode)
                    return _format_cell_value(dt)
                except Exception:  # noqa: BLE001
                    return str(val), False
            if ctype == xlrd.XL_CELL_BOOLEAN:
                return ("是" if val else "否"), False
            return _format_cell_value(val)

        last_row = 0
        last_col = 0
        for r in range(scan_rows):
            for c in range(scan_cols):
                txt, _ = _xls_cell(r, c)
                if txt:
                    span_r, span_c = merge_top.get((r, c), (1, 1))
                    last_row = max(last_row, r + span_r)
                    last_col = max(last_col, c + span_c)
        if last_row == 0 or last_col == 0:
            continue

        rows_out: list[list[dict[str, Any]]] = []
        for r in range(last_row):
            row_cells: list[dict[str, Any]] = []
            for c in range(last_col):
                if (r, c) in merge_covered:
                    continue
                txt, is_num = _xls_cell(r, c)
                span_r, span_c = merge_top.get((r, c), (1, 1))
                span_r = min(span_r, last_row - r)
                span_c = min(span_c, last_col - c)
                entry: dict[str, Any] = {"text": txt}
                if span_c > 1:
                    entry["colspan"] = span_c
                if span_r > 1:
                    entry["rowspan"] = span_r
                if is_num:
                    entry["numeric"] = True
                if r == 0 and txt:
                    entry["bold"] = True
                row_cells.append(entry)
            rows_out.append(row_cells)

        sheets.append({
            "sheet": str(sheet.name),
            "row_count": last_row,
            "col_count": last_col,
            "col_widths": [],
            "truncated": sheet_truncated,
            "rows": rows_out,
        })
        any_truncated = any_truncated or sheet_truncated

    return {
        "kind": "spreadsheet",
        "sheets": sheets,
        "sheet_count": len(sheets),
        "truncated": any_truncated,
        "warnings": warnings,
    }


def _decode_text_bytes(raw: bytes) -> str:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            pass
    candidates = ("utf-8-sig", "utf-8", "gb18030", "gbk")
    if b"\x00" in raw[:512]:
        candidates = ("utf-16-le", "utf-16-be", *candidates)
    for enc in candidates:
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _parse_csv_structured(path: Path, ext: str) -> dict[str, Any]:
    text = _decode_text_bytes(path.read_bytes())

    delimiter = "\t" if ext == ".tsv" else ","
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    raw_rows: list[list[str]] = []
    truncated = False
    for raw_row in reader:
        cleaned = [cell.strip() for cell in raw_row[:MAX_PREVIEW_TABLE_COLS]]
        if any(cleaned):
            raw_rows.append(cleaned)
        if len(raw_rows) >= MAX_PREVIEW_TABLE_ROWS:
            truncated = True
            break

    if not raw_rows:
        return {"kind": "spreadsheet", "sheets": [], "sheet_count": 0, "truncated": False, "warnings": []}

    width = max(len(r) for r in raw_rows)
    rows_out: list[list[dict[str, Any]]] = []
    for idx, row in enumerate(raw_rows):
        padded = row + [""] * (width - len(row))
        cells = []
        for val in padded:
            entry: dict[str, Any] = {"text": val}
            if idx == 0 and val:
                entry["bold"] = True
            cells.append(entry)
        rows_out.append(cells)

    return {
        "kind": "spreadsheet",
        "sheets": [{
            "sheet": path.stem or "数据表",
            "row_count": len(rows_out),
            "col_count": width,
            "col_widths": [],
            "truncated": truncated,
            "rows": rows_out,
        }],
        "sheet_count": 1,
        "truncated": truncated,
        "warnings": [],
    }


def parse_spreadsheet_structured(path: Path, ext: str | None = None) -> dict[str, Any]:
    suffix = (ext or path.suffix or "").lower()
    if suffix == ".xlsx":
        return _parse_xlsx_structured(path)
    if suffix == ".xls":
        return _parse_xls_structured(path)
    if suffix in {".csv", ".tsv"}:
        return _parse_csv_structured(path, suffix)
    return {"kind": "spreadsheet", "sheets": [], "sheet_count": 0, "truncated": False, "warnings": []}


def extract_spreadsheet_legacy_tables(path: Path, ext: str | None = None) -> tuple[list[dict[str, Any]], str]:
    """Produce lightweight ``(sheets, plain_text)`` for ``gongwen_content_service`` across .xlsx/.xls/.csv."""
    try:
        parsed = parse_spreadsheet_structured(path, ext)
    except Exception:  # noqa: BLE001
        return [], ""
    sheets_out: list[dict[str, Any]] = []
    text_lines: list[str] = []
    for sheet in parsed.get("sheets") or []:
        plain_rows: list[list[str]] = []
        for row in sheet.get("rows") or []:
            flat: list[str] = []
            for cell in row:
                flat.append(str(cell.get("text") or ""))
                for _ in range(max(1, int(cell.get("colspan") or 1)) - 1):
                    flat.append("")
            plain_rows.append(flat)
        if plain_rows:
            width = max(len(r) for r in plain_rows)
            plain_rows = [r + [""] * (width - len(r)) for r in plain_rows]
            sheets_out.append({"sheet": sheet["sheet"], "rows": plain_rows})
            text_lines.append(f"## 工作表：{sheet['sheet']}")
            text_lines.extend("\t".join(r).strip() for r in plain_rows)
    return sheets_out, "\n".join(text_lines).strip()


# --------------------------------------------------------------------------- #
# Markdown-table fallback parser (handles cached text / OCR output gracefully)
# --------------------------------------------------------------------------- #


def _split_md_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.replace("<br>", "\n").replace("\\|", "|").strip() for cell in stripped.split("|")]


_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*$")
_MD_HR_RE = re.compile(r"^(?:(?:-\s*){3,}|(?:\*\s*){3,}|(?:_\s*){3,})$")
_MD_UL_RE = re.compile(r"^(?:[-*+•]|▪|●)\s+(.+)$")
_MD_OL_RE = re.compile(r"^(\d+)\.\s+(.+)$")
_MD_QUOTE_RE = re.compile(r"^>\s?(.*)$")
_MD_FENCE_RE = re.compile(r"^```")
_MD_STANDALONE_BOLD_RE = re.compile(r"^\*\*[^*]+\*\*$|^__[^_]+__$")
_HTML_BR_RE = re.compile(r"<br\s*/?>", re.I)


def _strip_heading_decor(text: str) -> str:
    cleaned = _HTML_BR_RE.sub(" ", text).strip()
    if len(cleaned) >= 4 and (
        (cleaned.startswith("**") and cleaned.endswith("**") and "**" not in cleaned[2:-2])
        or (cleaned.startswith("__") and cleaned.endswith("__") and "__" not in cleaned[2:-2])
    ):
        cleaned = cleaned[2:-2].strip()
    return cleaned


def parse_markdown_text_to_blocks(text: str) -> dict[str, Any]:
    """Turn OCR/AI Markdown text (headings, dividers, lists, quotes, bold, tables) into structured blocks."""
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    raw = _HTML_BR_RE.sub("\n", raw)
    lines = raw.split("\n")
    blocks: list[dict[str, Any]] = []
    table_count = 0
    i = 0
    n = len(lines)

    def _is_block_boundary(idx: int) -> bool:
        if idx >= n:
            return True
        s = lines[idx].strip()
        if not s:
            return True
        if (
            _TABLE_LABEL_RE.match(s)
            or _MD_HEADING_RE.match(s)
            or _MD_HR_RE.match(s)
            or _MD_FENCE_RE.match(s)
            or _MD_QUOTE_RE.match(s)
            or _MD_UL_RE.match(s)
            or _MD_OL_RE.match(s)
            or _MD_STANDALONE_BOLD_RE.match(s)
        ):
            return True
        if "|" in s and idx + 1 < n and _MD_TABLE_SEP_RE.match(lines[idx + 1]):
            return True
        return False

    while i < n and len(blocks) < MAX_PREVIEW_BLOCKS:
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue

        # Skip raw "[表格 N]" markers emitted by _extract_docx when followed by a table.
        if _TABLE_LABEL_RE.match(stripped):
            j = i + 1
            while j < n and not lines[j].strip():
                j += 1
            if j + 1 < n and "|" in lines[j] and _MD_TABLE_SEP_RE.match(lines[j + 1]):
                i = j
                continue

        # Fenced code block
        if _MD_FENCE_RE.match(stripped):
            i += 1
            code_lines: list[str] = []
            while i < n and not _MD_FENCE_RE.match(lines[i].strip()):
                code_lines.append(lines[i])
                i += 1
            if i < n:
                i += 1
            blocks.append({"type": "code", "text": "\n".join(code_lines)})
            continue

        # Horizontal rule (--- / *** / ___)
        if _MD_HR_RE.match(stripped):
            blocks.append({"type": "divider"})
            i += 1
            continue

        # Markdown pipe table: header row + separator row + body rows.
        if "|" in stripped and i + 1 < n and _MD_TABLE_SEP_RE.match(lines[i + 1]):
            header_cells = _split_md_row(line)
            raw_rows = [header_cells]
            i += 2
            while i < n and lines[i].strip() and "|" in lines[i]:
                if len(raw_rows) >= MAX_PREVIEW_TABLE_ROWS:
                    break
                raw_rows.append(_split_md_row(lines[i]))
                i += 1

            max_cols = max((len(r) for r in raw_rows), default=0)
            max_cols = min(max_cols, MAX_PREVIEW_TABLE_COLS)
            if max_cols > 0:
                table_count += 1
                structured_rows: list[list[dict[str, Any]]] = []
                for r_idx, row in enumerate(raw_rows):
                    padded = (row + [""] * (max_cols - len(row)))[:max_cols]
                    # Collapse horizontal empty-placeholder merges in row 0 banners like
                    # `| 被培养教师基本信息 | | 导师基本信息 | |`.
                    if r_idx == 0 and any(c == "" for c in padded) and any(c != "" for c in padded):
                        merged_row: list[dict[str, Any]] = []
                        c_idx = 0
                        while c_idx < max_cols:
                            val = padded[c_idx]
                            span = 1
                            if val:
                                while c_idx + span < max_cols and padded[c_idx + span] == "":
                                    span += 1
                            cell_entry: dict[str, Any] = {"text": val, "header": True}
                            if span > 1:
                                cell_entry["colspan"] = span
                                cell_entry["align"] = "center"
                            merged_row.append(cell_entry)
                            c_idx += span
                        structured_rows.append(merged_row)
                    else:
                        structured_rows.append([
                            {"text": val, **({"header": True} if r_idx == 0 else {})}
                            for val in padded
                        ])
                blocks.append({
                    "type": "table",
                    "index": table_count,
                    "row_count": len(structured_rows),
                    "col_count": max_cols,
                    "col_widths": [],
                    "truncated": False,
                    "rows": structured_rows,
                })
            continue

        # Markdown headings (# through ######)
        heading_match = _MD_HEADING_RE.match(stripped)
        if heading_match:
            blocks.append({
                "type": "heading",
                "level": len(heading_match.group(1)),
                "text": _strip_heading_decor(heading_match.group(2)),
            })
            i += 1
            continue

        # Blockquote (> ...)
        quote_match = _MD_QUOTE_RE.match(stripped)
        if quote_match:
            quote_lines = [quote_match.group(1).strip()]
            i += 1
            while i < n:
                qm = _MD_QUOTE_RE.match(lines[i].strip())
                if not qm:
                    break
                quote_lines.append(qm.group(1).strip())
                i += 1
            blocks.append({"type": "quote", "text": "\n".join(quote_lines)})
            continue

        # Unordered list (- / * / + / •)
        ul_match = _MD_UL_RE.match(stripped)
        if ul_match:
            items = [ul_match.group(1).strip()]
            i += 1
            while i < n:
                m = _MD_UL_RE.match(lines[i].strip())
                if not m:
                    break
                items.append(m.group(1).strip())
                i += 1
            blocks.append({"type": "list", "ordered": False, "items": items})
            continue

        # Ordered list (1. / 2. ...)
        ol_match = _MD_OL_RE.match(stripped)
        if ol_match:
            start_num = int(ol_match.group(1))
            items = [ol_match.group(2).strip()]
            i += 1
            while i < n:
                m = _MD_OL_RE.match(lines[i].strip())
                if not m:
                    break
                items.append(m.group(2).strip())
                i += 1
            blocks.append({"type": "list", "ordered": True, "start": start_num, "items": items})
            continue

        # Standalone bold subhead line (e.g. "**教授：9人**" or "**附件：**")
        if _MD_STANDALONE_BOLD_RE.match(stripped):
            blocks.append({"type": "paragraph", "text": stripped, "bold_lead": True})
            i += 1
            continue

        # Collect consecutive normal paragraph lines until blank line or next structural block.
        para_lines = [stripped]
        i += 1
        while i < n and not _is_block_boundary(i):
            para_lines.append(lines[i].strip())
            i += 1
        blocks.append({"type": "paragraph", "text": "\n".join(para_lines)})

    return {
        "kind": "document",
        "source_format": "markdown",
        "blocks": blocks,
        "table_count": table_count,
        "truncated": False,
        "warnings": [],
    }


# --------------------------------------------------------------------------- #
# Part lookup, live preview orchestration & optional Office-to-PDF rendering
# --------------------------------------------------------------------------- #


def _load_visible_doc_and_part(
    teacher_scope: dict[str, str],
    document_id: int,
    part_index: int,
    *,
    is_super_admin: bool,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    with get_db_connection() as conn:
        ensure_gongwen_schema(conn)
        row = conn.execute(
            "SELECT * FROM gongwen_documents WHERE id = ? LIMIT 1", (int(document_id),)
        ).fetchone()
    if row is None:
        return None, None
    doc = dict(row)
    if not ms.can_view(doc, teacher_scope, is_super_admin=is_super_admin):
        return None, None
    try:
        cached = json.loads(doc.get("parsed_payload_json") or "{}")
    except (TypeError, ValueError):
        cached = {}
    parts = cached.get("parts") if isinstance(cached, dict) else None
    if not isinstance(parts, list) or not (0 <= int(part_index) < len(parts)):
        return doc, None
    return doc, dict(parts[int(part_index)])


async def _resolve_part_local_file(
    teacher_scope: dict[str, str],
    doc: dict[str, Any],
    part: dict[str, Any],
    *,
    is_super_admin: bool,
) -> Path | None:
    which = str(part.get("which") or "")
    if which == "extracted":
        url = str(part.get("download_url") or part.get("view_url") or "")
        qs = parse_qs(urlparse(url).query)
        entry = (qs.get("entry") or [""])[0]
        if entry:
            return resolve_extracted_file(doc, entry)
        return None

    col = "local_file_path" if which == "primary" else "local_attachment_path"
    local_raw = str(doc.get(col) or "")
    if local_raw and Path(local_raw).is_file():
        return Path(local_raw)

    if which in {"primary", "attachment"}:
        cache = await ensure_local_attachment(
            teacher_scope, int(doc["id"]), which, is_super_admin=is_super_admin
        )
        if cache.get("status") == "local" and cache.get("local_path"):
            p = Path(cache["local_path"])
            if p.is_file():
                return p
    return None


async def build_gongwen_part_preview(
    teacher_scope: dict[str, str],
    document_id: int,
    part_index: int,
    *,
    is_super_admin: bool = False,
) -> dict[str, Any] | None:
    """Build a rich structured preview payload for one part of a visible 公文."""
    doc, part = _load_visible_doc_and_part(
        teacher_scope, document_id, part_index, is_super_admin=is_super_admin
    )
    if doc is None or part is None:
        return None

    local_path = await _resolve_part_local_file(
        teacher_scope, doc, part, is_super_admin=is_super_admin
    )
    name = str(part.get("name") or "")
    ext = (local_path.suffix if local_path else Path(name).suffix).lower()
    if not ext and part.get("ext"):
        ext = "." + str(part["ext"]).lstrip(".").lower()

    pdf_url = f"/api/manage/gongwen/documents/{int(document_id)}/parts/{int(part_index)}/pdf"
    can_render_pdf = bool(local_path and ext in OFFICE_PDF_EXTS and soffice_is_runnable())
    fallback_text = str(part.get("text") or "")

    result: dict[str, Any]
    if ext in PDF_EXTS or part.get("kind") == "pdf":
        parsed_text_blocks = parse_markdown_text_to_blocks(fallback_text) if fallback_text.strip() else {"blocks": [], "table_count": 0}
        result = {
            "kind": "pdf",
            "source_format": "markdown",
            "view_url": str(part.get("view_url") or ""),
            "blocks": parsed_text_blocks.get("blocks") or [],
            "table_count": int(parsed_text_blocks.get("table_count") or 0),
            "warnings": list(part.get("warnings") or []),
            "can_render_pdf": False,
        }
    elif ext in IMAGE_EXTS or part.get("kind") == "image":
        result = {
            "kind": "image",
            "view_url": str(part.get("view_url") or ""),
            "warnings": list(part.get("warnings") or []),
            "can_render_pdf": False,
        }
    elif ext in DOCX_EXTS:
        if local_path:
            try:
                result = await asyncio.to_thread(parse_docx_structured, local_path)
            except Exception as exc:  # noqa: BLE001
                result = parse_markdown_text_to_blocks(fallback_text)
                result["warnings"] = [f"Word 结构化解析降级：{str(exc)[:100]}", *result.get("warnings", [])]
        else:
            result = parse_markdown_text_to_blocks(fallback_text)
        result["can_render_pdf"] = can_render_pdf
        if can_render_pdf:
            result["pdf_url"] = pdf_url
    elif ext in LEGACY_DOC_EXTS:
        if local_path:
            result = await asyncio.to_thread(parse_doc_structured, local_path, fallback_text)
        else:
            result = parse_markdown_text_to_blocks(fallback_text)
        result["can_render_pdf"] = can_render_pdf
        if can_render_pdf:
            result["pdf_url"] = pdf_url
    elif ext in SPREADSHEET_EXTS or part.get("kind") == "table":
        if local_path and ext in SPREADSHEET_EXTS:
            try:
                result = await asyncio.to_thread(parse_spreadsheet_structured, local_path, ext)
            except Exception as exc:  # noqa: BLE001
                result = {"kind": "spreadsheet", "sheets": [], "sheet_count": 0, "warnings": [f"表格解析降级：{str(exc)[:100]}"]}
        else:
            result = {"kind": "spreadsheet", "sheets": [], "sheet_count": 0, "warnings": []}

        # Fallback to stored legacy `part["tables"]` or Markdown tables if local file is missing.
        if not result.get("sheets"):
            legacy_tables = part.get("tables") or []
            if legacy_tables:
                sheets = []
                for idx, tbl in enumerate(legacy_tables):
                    raw_rows = tbl.get("rows") or []
                    if not raw_rows:
                        continue
                    width = max(len(r) for r in raw_rows)
                    sheets.append({
                        "sheet": str(tbl.get("sheet") or f"工作表 {idx + 1}"),
                        "row_count": len(raw_rows),
                        "col_count": width,
                        "col_widths": [],
                        "truncated": False,
                        "rows": [
                            [{"text": str(c or ""), **({"bold": True} if r_i == 0 else {})} for c in r]
                            for r_i, r in enumerate(raw_rows)
                        ],
                    })
                result["sheets"] = sheets
                result["sheet_count"] = len(sheets)
            elif fallback_text.strip():
                result = parse_markdown_text_to_blocks(fallback_text)
        result["can_render_pdf"] = can_render_pdf
        if can_render_pdf:
            result["pdf_url"] = pdf_url
    elif ext in ARCHIVE_EXTS or part.get("kind") == "archive":
        result = {
            "kind": "archive",
            "text": fallback_text,
            "note": str(part.get("note") or ""),
            "warnings": list(part.get("warnings") or []),
            "can_render_pdf": False,
        }
    elif fallback_text.strip():
        result = parse_markdown_text_to_blocks(fallback_text)
        result["can_render_pdf"] = False
    else:
        result = {
            "kind": "unsupported",
            "warnings": list(part.get("warnings") or []),
            "can_render_pdf": False,
        }

    result["name"] = name
    result["ext"] = ext.lstrip(".")
    result["part_index"] = int(part_index)
    return result


async def render_gongwen_part_pdf(
    teacher_scope: dict[str, str],
    document_id: int,
    part_index: int,
    *,
    is_super_admin: bool = False,
) -> tuple[Path, str] | None:
    """Render an Office attachment/primary part to a cached PDF via ``document_render_service``."""
    from . import document_render_service

    doc, part = _load_visible_doc_and_part(
        teacher_scope, document_id, part_index, is_super_admin=is_super_admin
    )
    if doc is None or part is None:
        return None
    local_path = await _resolve_part_local_file(
        teacher_scope, doc, part, is_super_admin=is_super_admin
    )
    if local_path is None or local_path.suffix.lower() not in OFFICE_PDF_EXTS:
        return None
    name = str(part.get("name") or local_path.name)
    mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
    raw_bytes = await asyncio.to_thread(local_path.read_bytes)
    job = await asyncio.to_thread(
        document_render_service.render_artifact,
        raw_bytes,
        filename=name,
        media_type=mime,
    )
    pdf_path = job.root / job.manifest["pdf_file"]
    return pdf_path, f"{Path(name).stem}.pdf"
