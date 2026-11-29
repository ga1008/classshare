import json
import tempfile
import unittest
from pathlib import Path

import fitz

from classroom_app.database import get_db_connection
from classroom_app.services import attendance_withdrawal_service as withdrawals
from classroom_app.services.attendance_scoped_pdf_service import scoped_pdf
from classroom_app.services.attendance_report_parser_service import parse_attendance_pdf
from classroom_app.services.smart_classroom_checkin_sync_service import store_school_checkin
from tests.sqlite_database_fixture import isolated_sqlite_database
from tests.test_attendance_parser_and_source import make_grid_pdf, manifest


class SchoolRosterWithdrawalTests(unittest.TestCase):
    def test_remote_only_and_readmission_after_two_school_imports(self):
        self.enterContext(isolated_sqlite_database())
        with get_db_connection() as conn:
            conn.execute("INSERT INTO teachers (id,email,name,hashed_password) VALUES (711,'qa@example.invalid','T','x')")
            conn.execute("INSERT INTO classes (id,name,created_by_teacher_id) VALUES (711,'QA',711)")
            conn.execute("INSERT INTO students (id,name,student_id_number,class_id) VALUES (711,'A','001',711)")
            detail = {"stuList": [{"no": "001", "name": "A", "status": "UNCHECKED"},
                                  {"no": "007", "name": "B", "status": "CHECKED"}],
                      "statusCounts": {"checked": 1, "unchecked": 1}}
            scope = dict(teacher_id=711, offering=None, session=None, schedule_item_id=None, schedule={"id": "qa"},
                         record={"id": "session"}, match_message="test", synced_at="2026-11-29", detail=detail)
            self.assertEqual(store_school_checkin(conn, **scope), 2)
            withdrawals.record_removed_student(conn, 711)
            conn.execute("DELETE FROM students WHERE id=711")
            for step in range(2):
                stored = conn.execute("SELECT * FROM smart_classroom_checkin_sessions WHERE teacher_id=711").fetchone()
                self.assertEqual((stored["total_count"], stored["unchecked_count"], stored["checked_count"]), (1, 0, 1))
                self.assertEqual([row["no"] for row in json.loads(stored["metadata_json"])["detail"]["stuList"]], ["007"])
                self.assertEqual(store_school_checkin(conn, **scope), 1)
            self.assertTrue(withdrawals.is_removed_student_number(conn, "001"))
            conn.execute("INSERT INTO students (id,name,student_id_number,class_id) VALUES (712,'A','001',711)")
            self.assertFalse(withdrawals.is_removed_student_number(conn, "001"))
            self.assertEqual(store_school_checkin(conn, **scope), 2)

    def test_vector_source_redaction_and_scan_download(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = folder / "school.pdf"
        make_grid_pdf(path)
        meta = manifest()
        meta["details"] = [{"id": "event-0", "stuList": [
            {"no": "000001", "name": "A", "status": "CHECKED"}, {"no": "000002", "name": "B", "status": "CHECKED"}]}]
        filtered = withdrawals.filter_manifest(meta, {"000001"})
        content, source_evidence = scoped_pdf(path, filtered, {"000001"})
        self.assertTrue(source_evidence)
        cleaned = folder / "filtered.pdf"
        cleaned.write_bytes(content)
        self.assertEqual([r["student_number"] for r in parse_attendance_pdf(cleaned, filtered)["students"]], ["000002"])
        scan = folder / "scan.pdf"
        with fitz.open() as doc:
            page = doc.new_page()
            page.insert_text((40, 50), "000001")
            doc.save(scan)
        content, source_evidence = scoped_pdf(scan, filtered, {"000001"})
        self.assertFalse(source_evidence)
        with fitz.open(stream=content, filetype="pdf") as doc:
            text = "".join(p.get_text() for p in doc)
        self.assertIn("000002", text)
        self.assertNotIn("000001", text)
