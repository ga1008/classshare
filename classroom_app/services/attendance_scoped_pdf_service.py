"""Publish a teacher-readable attendance PDF after an explicit roster removal."""

from html import escape
import io
from pathlib import Path
import tempfile
from unicodedata import normalize

import fitz
from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse

from .attendance_report_parser_service import _extract_grid_pages


def _detail_pdf(manifest):
    """A separately labelled download when the original cannot be safely redacted."""
    schedule = manifest.get("schedule") or {}
    sections = [f"<h1>{escape(str(schedule.get('course') or '课堂'))} · 在班学生点名明细</h1>"]
    records = {str(r["id"]): r for r in manifest.get("checkins", [])}
    for detail in manifest.get("details", []):
        stamp = records.get(str(detail.get("id")), {}).get("createTime") or detail.get("id")
        sections.append(f"<h3>{escape(str(stamp))}</h3><table><tr><th>学号</th><th>姓名</th><th>学校状态</th></tr>")
        for row in detail.get("stuList", []):
            sections.append("<tr>" + "".join(f"<td>{escape(str(row.get(k) or ''))}</td>" for k in ("no", "name", "status")) + "</tr>")
        sections.append("</table>")
    page = fitz.paper_rect("a4")
    box = page + (36, 36, -36, -36)
    output = io.BytesIO()
    story = fitz.Story(html='<html lang="zh-CN"><body>' + "".join(sections) + "</body></html>",
                       user_css="td,th {padding:3pt 9pt} table {border-collapse:collapse} td {border-bottom:0.3pt solid #aaa}")
    with fitz.DocumentWriter(output) as writer:
        more = True
        while more:
            device = writer.begin_page(page)
            more, _ = story.place(box)
            story.draw(device)
            writer.end_page()
    return output.getvalue()


def scoped_pdf(path, manifest, excluded):
    """Return (PDF bytes, original evidence available) for a known affected version."""
    grid = _extract_grid_pages(path)
    # Some school PDFs are scanned. Never forward the original page or derive
    # grading evidence from a locally reconstructed attendance table.
    if grid["missing_pages"]:
        return _detail_pdf(manifest), False
    by_page = {}
    for table in grid["blocks"]:
        for row in table["rows"]:
            number = "".join(normalize("NFKC", str(row["student_number"])).split())
            if not number and any(row.get(k) for k in ("name", "class_name", "sequence")):
                return _detail_pdf(manifest), False
            if number in excluded:
                by_page.setdefault(table["page"] - 1, []).append(row["bbox"])
    with fitz.open(path) as pdf:
        for index, boxes in by_page.items():
            page = pdf[index]
            for box in boxes:
                page.add_redact_annot(fitz.Rect(box) + (0.2, 0.2, -0.2, -0.2), fill=False)
            page.apply_redactions(graphics=0)
        # If a footer, annotation or non-table section names a removed person,
        # fall back to a fresh document containing only the allowed rows.
        for page in pdf:
            visible_text = "".join(normalize("NFKC", page.get_text()).split())
            if any(no in visible_text for no in excluded):
                return _detail_pdf(manifest), False
        pdf.scrub(attached_files=True, embedded_files=True, hidden_text=True, metadata=True)
        return pdf.tobytes(garbage=4, deflate=True), True


class ScopedAttendancePdfResponse(FileResponse):
    """Keep range/HEAD handling and release the derived file even on disconnect."""

    def __init__(self, source, manifest, excluded, *, download):
        super().__init__(source, media_type="application/pdf", filename="在班学生点名记录.pdf",
                         content_disposition_type="attachment" if download else "inline",
                         headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})
        self.manifest = manifest
        self.excluded = excluded

    async def __call__(self, scope, receive, send):
        with tempfile.TemporaryDirectory(prefix="attendance-scoped-view-") as folder:
            data, _ = await run_in_threadpool(scoped_pdf, self.path, self.manifest, self.excluded)
            self.path = Path(folder) / "attendance.pdf"
            await run_in_threadpool(self.path.write_bytes, data)
            await super().__call__(scope, receive, send)
