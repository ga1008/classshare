import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools.classecho_chromium import publish_release as client
from tools.classecho_chromium import release_store as store


class Response(io.BytesIO):
    def __init__(self, url, data, start=None, end=None):
        self.url = url
        self.status = 200 if start is None else 206
        self.headers = {"Content-Length": str(len(data))}
        if start is not None:
            self.headers["Content-Range"] = f"bytes {start}-{end}/{len(data)}"
            data = data[start:end + 1]
        super().__init__(data)

    def geturl(self):
        return self.url


class ReleaseRotation(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = home / "volume"
        self.assets = self.root / "assets"
        self.assets.mkdir(parents=True)
        self.history = self.assets / "releases.json"
        self.history.write_text('{"schema":1,"releases":[]}')
        self.releases = home / "builds"
        self.backups = home / "archives"
        self.calls = []
        self.enterContext(patch.object(store, "RESERVE", 0))
        self.http = self.enterContext(patch.object(client.urllib.request, "urlopen", side_effect=self.serve))

    def serve(self, request, timeout):
        url = request if isinstance(request, str) else request.full_url
        file = self.assets.joinpath(*url.split("/")[-2:])
        if isinstance(request, str):
            return Response(url, file.read_bytes())
        start, end = map(int, request.headers["Range"].split("=")[1].split("-"))
        return Response(url, file.read_bytes(), start, end)

    def call(self, action, *, stream=None, readers=None, **params):
        self.calls.append(action)
        if action == "retire":
            rows = store.inventory(self.root)
            self.assertEqual(readers, [(rows[n]["dev"], rows[n]["ino"]) for n in params["names"]])
        return store.execute(self.root, dict(action=action, **params), stream)

    def build(self, v):
        folder = self.releases / ("ClassEcho-" + v)
        folder.mkdir(parents=True, exist_ok=True)
        files = []
        for name in (f"ClassEcho-{v}-x64.exe", f"ClassEcho-Teacher-{v}-x64.zip"):
            p = folder / name
            p.write_bytes(name.encode() * 5000)
            p.with_suffix(".sha256").write_text(client.checksum(p) + "  " + name + "\n")
            p.with_suffix(".files.txt").write_text("dummy manifest")
            files.append(p)
        return files

    def seed(self, *versions):
        for v in versions:
            for path in self.build(v):
                folder = self.assets / client.checksum(path)
                folder.mkdir()
                (folder / path.name).write_bytes(path.read_bytes())

    def publish(self, *files):
        return client.run(self.call, list(files), self.backups, self.releases)

    def test_separate_uploads_and_idempotent_retry(self):
        self.seed("1.9.0", "1.10.0")
        rows = store.inventory(self.root)
        unrelated = self.assets / ("a" * 64)
        unrelated.mkdir()
        (unrelated / "app.js").write_bytes(b"code")
        app, teacher = self.build("1.10.1")
        half = self.publish(teacher)
        self.assertEqual(half["pending"], ["1.10.1"])
        self.assertEqual(half["keep"], ["1.10.0", "1.9.0"])
        self.assertEqual(len(store.inventory(self.root)), 5)
        report = self.publish(app)
        self.assertEqual(report["keep"], ["1.10.1", "1.10.0"])
        self.assertEqual(len(report["removed"]), 2)
        current = store.inventory(self.root)
        self.assertEqual(len(current), 4)
        for name, row in rows.items():
            if name in report["removed"]:
                backup = self.backups / "ClassEcho-1.9.0" / name
                self.assertEqual(client.checksum(backup), row["sha"])
                self.assertFalse(backup.samefile(self.releases / backup.parent.name / name))
                self.assertTrue(backup.with_suffix(".files.txt").is_file())
                self.assertFalse((self.assets / row["sha"]).exists())
            else:
                self.assertEqual(row, current[name])
        self.assertEqual(self.publish(app, teacher)["removed"], [])
        self.assertEqual(self.calls.count("upload"), 2)
        self.assertEqual((unrelated / "app.js").read_bytes(), b"code")
        self.assertFalse(list(self.root.glob(".ce-publish-*")))
        self.assertFalse(list(self.backups.rglob(".incoming-*")))

    def test_simultaneous_pair_and_version_order(self):
        self.seed("1.26.9", "1.26.10", "1.27.0")
        report = self.publish(*self.build("2.0.0"))
        self.assertEqual(report["keep"], ["2.0.0", "1.27.0"])
        self.assertEqual(len(report["removed"]), 4)
        with self.assertRaisesRegex(ValueError, "Superseded"):
            self.publish(*self.build("1.26.10"))

    def test_tampered_local_backup_prevents_deletion(self):
        self.seed("1.0.0", "2.0.0")
        self.publish()
        p = next((self.backups / "ClassEcho-1.0.0").glob("*.zip"))
        p.write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "integrity"):
            self.publish(*self.build("3.0.0"))
        self.assertEqual(len(store.inventory(self.root)), 6)
        self.assertEqual(p.read_bytes(), b"bad")

    def test_missing_old_build_fetches_verified_backup(self):
        self.seed("1.0.0", "2.0.0", "3.0.0")
        name = "ClassEcho-1.0.0-x64.exe"
        (self.releases / "ClassEcho-1.0.0" / name).unlink()
        old = store.inventory(self.root)[name]
        self.publish()
        self.assertEqual(client.checksum(self.backups / "ClassEcho-1.0.0" / name), old["sha"])

    def test_broken_download_delays_retirement_then_sync_recovers(self):
        self.seed("1.0.0", "2.0.0")
        self.http.side_effect = TimeoutError("unavailable")
        with patch.object(client.time, "sleep"), self.assertRaisesRegex(OSError, "3 attempts"):
            self.publish(*self.build("3.0.0"))
        self.assertNotIn("retire", self.calls)
        self.assertEqual(len(store.inventory(self.root)), 6)
        self.http.side_effect = self.serve
        self.assertEqual(len(self.publish()["removed"]), 2)
        self.assertEqual(len(store.inventory(self.root)), 4)

    def test_retry_transient_connection_without_reupload(self):
        self.seed("1.0.0", "2.0.0", "3.0.0")
        def transient(req, timeout):
            if self.http.call_count == 1:
                raise TimeoutError("transient")
            return self.serve(req, timeout)
        self.http.side_effect = transient
        with patch.object(client.time, "sleep") as wait:
            report = self.publish()
        self.assertEqual(report["keep"], ["3.0.0", "2.0.0"])
        self.assertEqual(self.calls.count("retire"), 1)
        self.assertNotIn("upload", self.calls)
        wait.assert_called_once_with(1)

    def test_wrong_range_content_stops_cleanup(self):
        self.seed("1.0.0", "2.0.0", "3.0.0")
        self.http.side_effect = lambda req, timeout: Response(req.full_url, b"X" * 65536, 0, 65535)
        with self.assertRaisesRegex(ValueError, "Download check"):
            self.publish()
        self.assertNotIn("retire", self.calls)

    def test_changed_snapshot_or_wrong_plan_is_rejected(self):
        self.seed("1.0.0", "2.0.0", "3.0.0")
        rows = store.inventory(self.root)
        token = store.fingerprint(rows)
        with self.assertRaisesRegex(ValueError, "plan changed"):
            store.execute(self.root, {"action": "retire", "fingerprint": token,
                                      "names": ["ClassEcho-3.0.0-x64.exe"]})
        self.seed("4.0.0")
        with self.assertRaisesRegex(ValueError, "Publication changed"):
            store.execute(self.root, {"action": "retire", "fingerprint": token,
                                      "names": store.plan(rows)["remove"]})
        self.assertEqual(len(store.inventory(self.root)), 8)

    def test_truncation_disk_pressure_and_duplicate_name(self):
        self.seed("1.0.0", "2.0.0")
        rows = store.inventory(self.root)
        file = self.build("3.0.0")[0]
        spec = {"name": file.name, **client.local_package(file)}
        with self.assertRaisesRegex(ValueError, "corrupt"):
            self.call("upload", stream=io.BytesIO(b"short"), **spec)
        with patch.object(store, "RESERVE", 1 << 60), self.assertRaisesRegex(ValueError, "disk reserve"):
            self.call("upload", stream=io.BytesIO(), **spec)
        spec["name"] = "ClassEcho-1.0.0-x64.exe"
        with file.open("rb") as stream, self.assertRaisesRegex(ValueError, "different bytes"):
            self.call("upload", stream=stream, **spec)
        self.assertEqual(rows, store.inventory(self.root))
        self.assertFalse(list(self.root.glob(".ce-publish-*")))

    def test_protected_shared_and_linked_objects_rejected(self):
        self.seed("1.0.0")
        name, row = next(iter(store.inventory(self.root).items()))
        folder = self.assets / row["sha"]
        self.history.write_text(json.dumps({"schema": 1, "releases": [
            {"revision": "c" * 64, "directories": [row["sha"]]}]}))
        with self.assertRaisesRegex(ValueError, "protected"):
            self.publish()
        self.history.write_text('{"schema":1,"releases":[]}')
        extra = folder / "keep.txt"
        extra.touch()
        with self.assertRaisesRegex(ValueError, "Shared"):
            self.publish()
        extra.unlink()
        os.link(folder / name, self.root / "second")
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            self.publish()

    def test_server_corruption_cannot_displace_good_release(self):
        self.seed("1.0.0", "2.0.0", "3.0.0")
        name = "ClassEcho-3.0.0-x64.exe"
        file = self.assets / store.inventory(self.root)[name]["sha"] / name
        file.write_bytes(b"broken")
        with self.assertRaisesRegex(ValueError, "server checksum"):
            self.publish()
        self.assertNotIn("retire", self.calls)

    def test_partial_abandoned_release(self):
        self.seed("1.0.0", "1.1.0")
        self.publish(self.build("1.2.0")[0])
        self.assertEqual(len(store.inventory(self.root)), 5)
        self.publish(*self.build("1.3.0"))
        self.assertEqual(len(store.inventory(self.root)), 5)
        report = self.publish(*self.build("1.4.0"))
        self.assertEqual(report["pending"], [])
        self.assertEqual(len(report["removed"]), 3)
        self.assertEqual(len(store.inventory(self.root)), 4)

    def test_resume_if_interrupted_after_one_removal(self):
        self.seed("1.0.0", "2.0.0", "3.0.0")
        before = store.inventory(self.root)
        retired = store.plan(before)["remove"]
        unlink = Path.unlink

        def interrupted(path, *args, **kwargs):
            if path.name == retired[1] and path.parent.parent == self.assets:
                raise OSError("interrupted")
            return unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", interrupted), self.assertRaisesRegex(OSError, "interrupted"):
            self.publish()
        self.assertEqual(set(store.inventory(self.root)), set(before) - {retired[0]})
        for name in retired:
            self.assertEqual(client.checksum(self.backups / "ClassEcho-1.0.0" / name), before[name]["sha"])
        report = self.publish()
        self.assertEqual(report["removed"], retired[1:])
        self.assertEqual(store.inventory(self.root), {n: v for n, v in before.items() if n not in retired})

    def test_missing_archive_during_public_check_cancels_cleanup(self):
        self.seed("1.0.0", "2.0.0", "3.0.0")
        before = store.inventory(self.root)
        saved = self.backups / "ClassEcho-1.0.0" / "ClassEcho-1.0.0-x64.exe"

        def remove_backup(req, timeout):
            if saved.exists():
                saved.unlink()
            return self.serve(req, timeout)

        self.http.side_effect = remove_backup
        with self.assertRaisesRegex(ValueError, "Archive changed"):
            self.publish()
        self.assertEqual(store.inventory(self.root), before)
        self.assertNotIn("retire", self.calls)

    def test_only_canonical_package_names(self):
        for invalid in ("ClassEcho-1.2.0-x64.zip", "ClassEcho-Teacher-1.0.0-x64.exe",
                        "ClassEcho-1.02.0-x64.exe", "../ClassEcho-1.0.0-x64.exe",
                        "ClassEcho-1.29.0-beta-x64.exe"):
            with self.subTest(invalid), self.assertRaises(ValueError):
                store.version(invalid)

    def test_active_reader_blocks_retirement_on_host(self):
        with patch.object(sys, "argv", ["-", "[[3, 4]]"]), \
                patch.object(os, "geteuid", return_value=0, create=True), \
                patch("os.path.isdir", return_value=True), \
                patch("glob.iglob", return_value=["occupied"]), \
                patch("os.stat", return_value=os.stat_result((0, 4, 3, 0, 0, 0, 0, 0, 0, 0))), \
                patch("time.sleep") as wait:
            with self.assertRaisesRegex(RuntimeError, "Download in progress"):
                exec(client.READERS, {})
            self.assertEqual(wait.call_count, 3)
