import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from tools.prune_orphan_files import find_orphans, is_content_addressed_name, load_referenced_hashes
from tools.storage_report import collect_report


OLD_HASH = "a" * 64
YOUNG_HASH = "b" * 64
KEPT_HASH = "c" * 64
DAY = 86_400.0


class ContentAddressedNameTests(unittest.TestCase):
    def test_only_lowercase_hex_digests_are_eligible(self):
        self.assertTrue(is_content_addressed_name(OLD_HASH))
        self.assertFalse(is_content_addressed_name("A" * 64))
        self.assertFalse(is_content_addressed_name("a" * 63))
        self.assertFalse(is_content_addressed_name("a" * 65))
        self.assertFalse(is_content_addressed_name("manifest.json"))


class FindOrphanTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "sha256"
        (self.root / "aa" / "bb").mkdir(parents=True)
        self.now = time.time()

    def write(self, name: str, *, age_days: float, size: int = 10) -> Path:
        path = self.root / name[:2] / name[2:4] / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        stamp = self.now - age_days * DAY
        os.utime(path, (stamp, stamp))
        return path

    def test_old_unreferenced_blob_is_an_orphan(self):
        path = self.write(OLD_HASH, age_days=30)
        orphans = find_orphans(self.root, {KEPT_HASH}, min_age_days=7, now=self.now)
        self.assertEqual([path], orphans)

    def test_referenced_blob_is_never_an_orphan(self):
        self.write(KEPT_HASH, age_days=30)
        self.assertEqual([], find_orphans(self.root, {KEPT_HASH}, min_age_days=7, now=self.now))

    def test_blob_inside_the_age_window_is_kept(self):
        self.write(YOUNG_HASH, age_days=1)
        self.assertEqual([], find_orphans(self.root, set(), min_age_days=7, now=self.now))

    def test_non_digest_files_are_ignored(self):
        (self.root / "aa" / "bb" / "manifest.json").write_text("{}", encoding="utf-8")
        (self.root / "aa" / "bb" / "notes.txt").write_text("hi", encoding="utf-8")
        self.assertEqual([], find_orphans(self.root, set(), min_age_days=0, now=self.now))

    def test_negative_age_is_rejected(self):
        with self.assertRaises(ValueError):
            find_orphans(self.root, set(), min_age_days=-1, now=self.now)


class ReferencedHashFileTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "refs.json"

    def test_array_and_envelope_forms_are_both_accepted(self):
        self.path.write_text(json.dumps([KEPT_HASH]), encoding="utf-8")
        self.assertEqual({KEPT_HASH}, load_referenced_hashes(self.path))
        self.path.write_text(json.dumps({"hashes": [KEPT_HASH.upper()]}), encoding="utf-8")
        self.assertEqual({KEPT_HASH}, load_referenced_hashes(self.path))

    def test_empty_reference_set_is_an_error_not_a_full_sweep(self):
        self.path.write_text("[]", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "non-empty"):
            load_referenced_hashes(self.path)

    def test_malformed_entries_are_rejected_instead_of_matching_nothing(self):
        self.path.write_text(json.dumps([KEPT_HASH, "not-a-hash", {"file": 1}]), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "not 64-character"):
            load_referenced_hashes(self.path)


class StorageReportTests(unittest.TestCase):
    def test_report_measures_directories_and_content_addressed_blobs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "logs").mkdir()
            (root / "top-level.db").write_bytes(b"z" * 20)
            (root / "logs" / "chat.jsonl").write_bytes(b"x" * 100)
            blob_dir = root / "media" / "blobs" / "sha256" / OLD_HASH[:2] / OLD_HASH[2:4]
            blob_dir.mkdir(parents=True)
            (blob_dir / OLD_HASH).write_bytes(b"y" * 50)

            report = collect_report(root, top_files=5)

            self.assertEqual(3, report["totals"]["files"])
            self.assertEqual(170, report["totals"]["bytes"])
            self.assertEqual(1, report["content_addressed"]["files"])
            self.assertEqual(50, report["content_addressed"]["bytes"])
            self.assertEqual(3, len(report["largest_files"]))
            self.assertEqual(100, report["largest_files"][0]["bytes"])
            self.assertIn(OLD_HASH, {entry["path"].rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
                                    for entry in report["largest_files"]})
            self.assertTrue(0.0 <= report["disk"]["used_percent"] <= 100.0)

    def test_missing_data_dir_fails_loudly(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaises(FileNotFoundError):
                collect_report(Path(temporary) / "absent")


if __name__ == "__main__":
    unittest.main()
