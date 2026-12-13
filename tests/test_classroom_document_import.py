import hashlib
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException

from classroom_app.services import classroom_document_import as importer
from classroom_app.services import file_service


class DocumentImportTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(file_service, "GLOBAL_FILES_DIR", root))
        self.enterContext(patch.object(file_service, "GLOBAL_FILES_LEGACY_DIRS", ()))
        self.data = b"classroom document"
        self.digest = hashlib.sha256(self.data).hexdigest()

    def entry(self, path):
        prefix = importer.proof_prefix(1, 5).encode()
        return SimpleNamespace(sha256=self.digest, proof=hashlib.sha256(prefix + self.data).hexdigest(),
                               relative_path=path)

    def test_reference_requires_possession_and_rechecks_availability(self):
        entries = [self.entry("folder/a.txt"), self.entry("folder/sub/b.txt")]
        self.assertEqual([], importer.verify_manifest(entries, 1, 5))
        result = importer.verify_manifest(entries, 1, 5, {self.digest: io.BytesIO(self.data)})
        self.assertEqual([self.digest] * 2, [r["info"]["hash"] for r in result])
        self.assertEqual([self.digest], importer.verify_manifest(entries, 1, 5))
        self.assertEqual([], importer.verify_manifest(entries, 1, 6))
        self.assertEqual([], importer.verify_manifest(entries, 2, 5))
        self.assertEqual(2, len(importer.verify_manifest(entries, 1, 5, {})))
        entries[0].proof = self.digest
        with self.assertRaises(HTTPException):
            importer.verify_manifest(entries, 1, 5, {})
        file_service.resolve_global_file_path(self.digest).unlink()
        with self.assertRaises(HTTPException):
            importer.verify_manifest(entries[1:], 1, 5, {})

    def test_invalid_upload_is_rejected(self):
        for paths in (["../a"], ["a", "a"], ["a", "a/b"]):
            with self.assertRaises(HTTPException):
                importer.verify_manifest([self.entry(p) for p in paths], 1, 5)
        with self.assertRaises(HTTPException):
            importer.verify_manifest([self.entry("a")], 1, 5, {self.digest: io.BytesIO(b"changed")})

    def test_public_clone_keeps_repository_metadata_and_restricts_addresses(self):
        def clone(args, **kwargs):
            self.assertIn(args[-2], ["https://github.com/course/notes.git", "https://gitee.com/course/notes.git"])
            self.assertIn("http.followRedirects=false", args)
            repo = Path(args[-1])
            (repo / ".git").mkdir(parents=True)
            (repo / ".git/HEAD").write_bytes(b"ref: refs/heads/main")
            (repo / "README.md").write_bytes(self.data)
            return SimpleNamespace(returncode=0)

        with patch.object(importer.subprocess, "run", side_effect=clone) as run:
            for domain in ("github.com", "gitee.com"):
                result = importer.clone_entries(f"https://{domain}/course/notes")
                self.assertEqual({"notes/.git/HEAD", "notes/README.md"}, {r["relative_path"] for r in result})
            for url in ("https://example.com/a/b", "http://github.com/a/b", "https://u:p@gitee.com/a/b"):
                with self.assertRaises(HTTPException):
                    importer.clone_entries(url)
            self.assertEqual(2, run.call_count)
