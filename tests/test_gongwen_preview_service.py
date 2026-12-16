"""公文附件结构化预览与同步概览测试（Word 合并单元格 / Excel 多表合并 / CSV / Markdown 兜底 / 权限隔离）。"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

os.environ["DB_ENGINE"] = "sqlite"

import classroom_app.db.schema_gongwen as schema_gongwen
import classroom_app.services.gongwen_preview_service as preview_svc
from classroom_app.db.schema_gongwen import ensure_gongwen_schema
from classroom_app.services.gongwen_document_sync_service import build_gongwen_sync_overview
from classroom_app.services.gongwen_preview_service import (
    build_gongwen_part_preview,
    parse_docx_structured,
    parse_markdown_text_to_blocks,
    parse_spreadsheet_structured,
)

TEACHER_SCOPE = {"school_code": "sch", "school_name": "测试校区", "college": "", "department": ""}


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _create_merged_approval_docx(path: Path) -> None:
    """Create a realistic Chinese official approval form .docx with colspan + rowspan."""
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    doc = Document()
    h = doc.add_heading("附件1：导师制结对审批表", level=1)
    h.alignment = WD_ALIGN_PARAGRAPH.CENTER

    p = doc.add_paragraph("请各二级学院于本月底前提交纸质版与电子版。")
    p.alignment = WD_ALIGN_PARAGRAPH.LEFT

    tbl = doc.add_table(rows=4, cols=4)
    # Row 0: two 2-column merged banners
    tbl.cell(0, 0).merge(tbl.cell(0, 1)).text = "被培养教师基本信息"
    tbl.cell(0, 2).merge(tbl.cell(0, 3)).text = "导师基本信息"
    # Row 1: key/value cells
    tbl.cell(1, 0).text = "教师姓名"
    tbl.cell(1, 1).text = "张三"
    tbl.cell(1, 2).text = "导师姓名"
    tbl.cell(1, 3).text = "李四"
    # Row 2 & 3: vertical merge in column 0 + horizontal merge across cols 1-3 in row 2
    tbl.cell(2, 0).merge(tbl.cell(3, 0)).text = "审批意见"
    tbl.cell(2, 1).merge(tbl.cell(2, 3)).text = "学院同意结对培养"
    tbl.cell(3, 1).text = "签字"
    tbl.cell(3, 2).text = "日期"
    tbl.cell(3, 3).text = "2026-12-16"

    doc.save(str(path))


def _create_merged_excel(path: Path) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font

    wb = Workbook()
    ws = wb.active
    ws.title = "汇总表"
    ws.merge_cells("A1:D1")
    ws["A1"] = "2026年度青年教师培养汇总"
    ws["A1"].font = Font(bold=True)
    ws["A1"].alignment = Alignment(horizontal="center")

    ws.merge_cells("A2:A3")
    ws["A2"] = "学院"
    ws["B2"] = "教师人数"
    ws["C2"] = "导师人数"
    ws["D2"] = "报送日期"

    ws["B3"] = 12
    ws["C3"] = 12.0
    ws["D3"] = datetime(2026, 12, 16)

    ws2 = wb.create_sheet("填报说明")
    ws2["A1"] = "序号"
    ws2["B1"] = "说明"
    ws2["A2"] = 1
    ws2["B2"] = "按学院统一汇总"

    wb.save(str(path))
    wb.close()


class StructuredOfficeParserTests(unittest.TestCase):
    def setUp(self):
        self.workdir = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="gwprev_test_")))

    def test_docx_preserves_headings_colspan_and_rowspan(self):
        docx_path = self.workdir / "approval.docx"
        _create_merged_approval_docx(docx_path)

        result = parse_docx_structured(docx_path)

        self.assertEqual(result["kind"], "document")
        self.assertEqual(result["table_count"], 1)
        blocks = result["blocks"]
        self.assertEqual(blocks[0]["type"], "heading")
        self.assertIn("导师制结对审批表", blocks[0]["text"])
        self.assertEqual(blocks[1]["type"], "paragraph")

        table_block = next(b for b in blocks if b["type"] == "table")
        self.assertEqual(table_block["row_count"], 4)
        self.assertEqual(table_block["col_count"], 4)
        rows = table_block["rows"]

        # Row 0: two cells each with colspan=2
        self.assertEqual(len(rows[0]), 2)
        self.assertEqual(rows[0][0]["text"], "被培养教师基本信息")
        self.assertEqual(rows[0][0]["colspan"], 2)
        self.assertEqual(rows[0][1]["text"], "导师基本信息")
        self.assertEqual(rows[0][1]["colspan"], 2)

        # Row 2: col 0 has rowspan=2; col 1 has colspan=3
        self.assertEqual(rows[2][0]["text"], "审批意见")
        self.assertEqual(rows[2][0]["rowspan"], 2)
        self.assertEqual(rows[2][1]["text"], "学院同意结对培养")
        self.assertEqual(rows[2][1]["colspan"], 3)

        # Row 3: col 0 is covered by vMerge, so only 3 cells emitted
        self.assertEqual(len(rows[3]), 3)
        self.assertEqual([c["text"] for c in rows[3]], ["签字", "日期", "2026-12-16"])

    def test_xlsx_preserves_multiple_sheets_merges_and_formats(self):
        xlsx_path = self.workdir / "summary.xlsx"
        _create_merged_excel(xlsx_path)

        result = parse_spreadsheet_structured(xlsx_path)

        self.assertEqual(result["kind"], "spreadsheet")
        self.assertEqual(result["sheet_count"], 2)
        s0 = result["sheets"][0]
        self.assertEqual(s0["sheet"], "汇总表")
        self.assertEqual(s0["col_count"], 4)
        self.assertEqual(s0["row_count"], 3)
        # Row 0: merged title across 4 columns
        self.assertEqual(len(s0["rows"][0]), 1)
        self.assertEqual(s0["rows"][0][0]["colspan"], 4)
        self.assertTrue(s0["rows"][0][0].get("bold"))
        # Row 1: col 0 merged vertically across 2 rows
        self.assertEqual(s0["rows"][1][0]["rowspan"], 2)
        self.assertEqual(s0["rows"][1][0]["text"], "学院")
        # Row 2: col 0 covered -> 3 cells; 12.0 formatted cleanly as "12"; date as YYYY-MM-DD
        self.assertEqual([c["text"] for c in s0["rows"][2]], ["12", "12", "2026-12-16"])
        self.assertEqual(result["sheets"][1]["sheet"], "填报说明")

    def test_csv_gbk_decodes_cleanly(self):
        csv_path = self.workdir / "list.csv"
        csv_path.write_bytes("姓名,学院,状态\n张海林,信息工程学院,已报送\n".encode("gbk"))

        result = parse_spreadsheet_structured(csv_path)

        self.assertEqual(result["kind"], "spreadsheet")
        self.assertEqual(result["sheet_count"], 1)
        rows = result["sheets"][0]["rows"]
        self.assertEqual([c["text"] for c in rows[0]], ["姓名", "学院", "状态"])
        self.assertEqual([c["text"] for c in rows[1]], ["张海林", "信息工程学院", "已报送"])

    def test_markdown_fallback_converts_legacy_docx_table_pipes(self):
        sample = (
            "附件1\n\n"
            "[表格 1]\n"
            "| 被培养教师基本信息 | | 导师基本信息 | |\n"
            "| --- | --- | --- | --- |\n"
            "| 教师姓名 | 张三 | 职业发展导师姓名 | 李四 |\n\n"
            "二、审批意见"
        )
        result = parse_markdown_text_to_blocks(sample)
        self.assertEqual(result["table_count"], 1)
        tbl = next(b for b in result["blocks"] if b["type"] == "table")
        self.assertEqual(tbl["rows"][0][0]["text"], "被培养教师基本信息")
        self.assertEqual(tbl["rows"][0][0]["colspan"], 2)
        self.assertEqual(tbl["rows"][0][1]["text"], "导师基本信息")
        self.assertEqual(tbl["rows"][0][1]["colspan"], 2)
        self.assertEqual([c["text"] for c in tbl["rows"][1]], ["教师姓名", "张三", "职业发展导师姓名", "李四"])

    def test_markdown_ocr_parses_h4_dividers_bold_leads_lists_and_quotes(self):
        sample = (
            "广西外国语学院职称改革办公室<br>2026年12月4日\n\n"
            "---\n\n"
            "### 附件：\n\n"
            "#### 一、高等学校教师系列\n"
            "**教授：9人**\n"
            "韦玮 伍坚 刘丹羽 农玉娟\n"
            "肖璇 陈钰文 周献策\n\n"
            "**副教授：16人**\n"
            "- 第一条说明\n"
            "- 第二条说明\n\n"
            "> 公示期为5个工作日。\n"
        )
        result = parse_markdown_text_to_blocks(sample)
        self.assertEqual(result["source_format"], "markdown")
        types = [b["type"] for b in result["blocks"]]
        self.assertIn("divider", types)
        self.assertIn("list", types)
        self.assertIn("quote", types)
        h4 = next(b for b in result["blocks"] if b["type"] == "heading" and b["level"] == 4)
        self.assertEqual(h4["text"], "一、高等学校教师系列")
        leads = [b for b in result["blocks"] if b["type"] == "paragraph" and b.get("bold_lead")]
        self.assertEqual([b["text"] for b in leads], ["**教授：9人**", "**副教授：16人**"])
        lst = next(b for b in result["blocks"] if b["type"] == "list")
        self.assertFalse(lst["ordered"])
        self.assertEqual(lst["items"], ["第一条说明", "第二条说明"])


class LivePreviewAndSyncOverviewTests(unittest.TestCase):
    def setUp(self):
        schema_gongwen._SCHEMA_READY = False
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.row_factory = sqlite3.Row
        ensure_gongwen_schema(self.conn)

        @contextlib.contextmanager
        def _shared_conn():
            yield self.conn

        self.enterContext(patch.object(preview_svc, "get_db_connection", _shared_conn))
        self.workdir = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="gwprev_db_")))

    def _insert_doc(self, **overrides) -> int:
        values = {
            "remote_id": "r200",
            "attr_school_code": "sch",
            "attr_level": "school",
            "openness": "school",
            "sn": "校发〔2026〕10号",
            "title": "关于青年教师培养的通知",
            "file_url": "https://doc.gxufl.com/upload/a.pdf",
            "attachment_url": "https://doc.gxufl.com/upload/b.rar",
            "parsed_status": "done",
            "parsed_payload_json": "{}",
            "is_read": 0,
        }
        values.update(overrides)
        cols = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        cur = self.conn.execute(f"INSERT INTO gongwen_documents ({cols}) VALUES ({marks})", tuple(values.values()))
        return int(cur.lastrowid)

    def test_live_preview_upgrades_existing_cached_text_docx_and_enforces_scope(self):
        docx_path = self.workdir / "attachment" / "附件1.审批表.docx"
        docx_path.parent.mkdir(parents=True)
        _create_merged_approval_docx(docx_path)

        cached_parts = [
            {
                "which": "extracted",
                "name": "附件1.审批表.docx",
                "ext": "docx",
                "label": "附件",
                "kind": "text",
                "text": "[表格 1]\n| 旧文本 | |\n| --- | --- |",
                "view_url": "/api/manage/gongwen/documents/1/file?which=extracted&entry=attachment/附件1.审批表.docx&inline=1",
                "download_url": "/api/manage/gongwen/documents/1/file?which=extracted&entry=attachment/附件1.审批表.docx",
            }
        ]
        doc_id = self._insert_doc(parsed_payload_json=json.dumps({"parts": cached_parts}, ensure_ascii=False))

        with patch.object(preview_svc, "resolve_extracted_file", lambda _doc, _entry: docx_path), patch.object(
            preview_svc, "soffice_is_runnable", lambda: False
        ):
            preview = _run(build_gongwen_part_preview(TEACHER_SCOPE, doc_id, 0))
            denied = _run(
                build_gongwen_part_preview(
                    {"school_code": "other", "school_name": "别校", "college": "", "department": ""},
                    doc_id,
                    0,
                )
            )

        self.assertIsNone(denied)
        self.assertIsNotNone(preview)
        self.assertEqual(preview["kind"], "document")
        self.assertEqual(preview["table_count"], 1)
        tbl = next(b for b in preview["blocks"] if b["type"] == "table")
        self.assertEqual(tbl["rows"][2][0]["rowspan"], 2)

    def test_sync_overview_counts_parse_states_safely(self):
        self._insert_doc(remote_id="d1", parsed_status="done", is_read=1)
        self._insert_doc(remote_id="d2", parsed_status="pending", is_read=0)
        self._insert_doc(remote_id="d3", parsed_status="failed", is_read=0)

        overview = build_gongwen_sync_overview(self.conn, 1, TEACHER_SCOPE)
        self.assertEqual(overview["total"], 3)
        self.assertEqual(overview["unread"], 2)
        self.assertEqual(overview["parsed_done"], 1)
        self.assertEqual(overview["parsed_pending"], 1)
        self.assertEqual(overview["parsed_failed"], 1)
        self.assertEqual(overview["parse_percent"], 33)


if __name__ == "__main__":
    unittest.main()
