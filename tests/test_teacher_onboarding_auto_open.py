import sqlite3
import unittest
from unittest.mock import patch

from classroom_app.services import teacher_onboarding_service as onboarding


class OnboardingAutoOpenTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute(
            "CREATE TABLE teacher_onboarding_state (teacher_id INTEGER, dismissed_at TEXT, "
            "completed_at TEXT, dismiss_reason TEXT, updated_at TEXT)"
        )
        self.progress = self.enterContext(patch.object(onboarding, "build_teacher_onboarding_progress"))
        self.wizard = self.enterContext(patch.object(onboarding, "build_teacher_onboarding_wizard_context"))

    def test_dismissed_automatic_check_reads_only_receipt_and_manual_open_still_loads(self):
        self.conn.execute("INSERT INTO teacher_onboarding_state (teacher_id, dismissed_at) VALUES (1, 'today')")
        self.assertFalse(onboarding.build_teacher_onboarding_payload(self.conn, 1, automatic=True)["should_auto_open"])
        self.progress.assert_not_called()
        self.wizard.assert_not_called()
        self.progress.return_value = {"all_core_ready": False}
        manual = onboarding.build_teacher_onboarding_payload(self.conn, 1)
        self.assertIs(manual["wizard"], self.wizard.return_value)
        self.assertFalse(manual["should_auto_open"])

    def test_new_teacher_loads_wizard_only_when_needed(self):
        self.progress.return_value = {"all_core_ready": True}
        self.assertNotIn("wizard", onboarding.build_teacher_onboarding_payload(self.conn, 1, automatic=True))
        self.wizard.assert_not_called()
        self.progress.return_value = {"all_core_ready": False}
        result = onboarding.build_teacher_onboarding_payload(self.conn, 1, automatic=True)
        self.assertTrue(result["should_auto_open"])
        self.assertIs(result["wizard"], self.wizard.return_value)
