from __future__ import annotations

import sqlite3
import unittest
from contextlib import closing

from classroom_app.services.message_center_service import (
    get_message_center_summary,
    get_message_center_unread_total,
)


class DashboardNotificationReadTests(unittest.TestCase):
    def test_badge_matches_full_summary_across_roles_and_read_transitions(self):
        conn = self.enterContext(closing(sqlite3.connect(":memory:")))
        conn.row_factory = sqlite3.Row
        conn.execute("""CREATE TABLE message_center_notifications(
            recipient_role TEXT, recipient_user_pk INTEGER, category TEXT, severity TEXT, read_at TEXT
        )""")
        conn.executemany("INSERT INTO message_center_notifications VALUES(?, ?, ?, ?, ?)", [
            ("student", 7, "private_message", "normal", None),
            ("student", 7, "legacy_kind", "historical", None),
            ("student", 7, "assignment", "important", "2026-12-01"),
            ("student", 7, "assignment", "normal", ""),
            ("teacher", 7, "assignment", "important", None),
            ("student", 8, "assignment", "normal", None),
        ])
        for role, user_id, unread in (("student", 7, 2), ("teacher", 7, 1), ("student", 8, 1), ("teacher", 8, 0)):
            with self.subTest(role=role, user_id=user_id):
                user = {"id": user_id, "role": role}
                self.assertEqual(unread, get_message_center_summary(conn, user)["unread_total"])
                statements = []
                conn.set_trace_callback(statements.append)
                try:
                    self.assertEqual(unread, get_message_center_unread_total(conn, user))
                finally:
                    conn.set_trace_callback(None)
                self.assertEqual(1, len(statements))
                self.assertIn("read_at is null", statements[0].lower())
        user = {"id": 7, "role": "student"}
        conn.execute("UPDATE message_center_notifications SET read_at='seen' WHERE category='private_message'")
        self.assertEqual(1, get_message_center_unread_total(conn, user))
        conn.execute("UPDATE message_center_notifications SET read_at=NULL WHERE recipient_role='student' AND recipient_user_pk=7")
        self.assertEqual(4, get_message_center_unread_total(conn, user))
