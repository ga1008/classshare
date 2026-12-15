"""Isolated contracts for the Linux host controller; never connect to production."""
import gzip
from pathlib import Path
import tempfile
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import tarfile

OPS = Path(__file__).resolve().parents[1] / "deployment" / "ops"
with patch.object(sys, "path", [str(OPS)] + sys.path):
    import snapshots
    import catalog
    import manager
    import postgres
    import release


class Operations(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cat = catalog.Catalog(self.home / "ops", self.home / "releases")
        snapshots.save(self.cat.files.info, {})
        self.src = snapshots.private(self.home / "data")
        (self.src / "file").write_text("constant")
        self.enterContext(patch("snapshots.capacity"))
        self.enterContext(patch("catalog.capacity"))
        self.enterContext(patch("catalog.guard_deletions"))
        self.enterContext(patch("postgres.rehearse", return_value={"tables": 3}))

    def point(self, n, kind="release", pending=False):
        ts = f"20261012-1130{n:02d}"
        tx = ts + ("-daily" if kind == "daily" else "-0123456789ab")
        d = None if kind == "daily" else self.cat.releases / ("deploy" + str(n)) / "cutover"
        row = self.cat.new(tx, ts, kind, d)
        (self.src / "x").write_bytes(bytes([n]))
        self.cat.capture(row, {"data": self.src})
        for k, p in self.cat.paths(row).items():
            if k in ("code", "journal"):
                p.write_text("fixture")
                row["receipts"][k] = catalog.descriptor(p)
            if k == "db":
                p.write_bytes(gzip.compress(b"-- PostgreSQL database dump\n" + b"-"*512 +
                                            b"-- PostgreSQL database dump complete\n"))
        self.cat.seal(row, "test")
        row["phase"] = "pending"
        if not pending:
            self.cat.prove(row)
        return row

    def test_global_registry_independent_quotas_pins_and_shared_blobs(self):
        rows = [self.point(i) for i in range(4)]
        daily = [self.point(i+4, "daily") for i in range(3)]
        (self.cat.location(rows[0]).parent / "release.sha256").touch()
        orphan = self.cat.location(rows[1]) / "unknown.sql.gz"
        orphan.touch()
        self.assertEqual(self.cat.plan(), [rows[1]["id"], daily[0]["id"]])
        with patch("catalog.unlink_exact", side_effect=lambda p, _: p.unlink()):
            self.assertEqual(len(self.cat.rotate()), 2)
        self.assertTrue(orphan.exists())
        self.assertEqual(len(self.cat.records), 5)
        for r in self.cat.records.values():
            self.cat.validate(r)

    def test_no_rotation_when_restore_failed(self):
        rows = [self.point(i) for i in range(3)]
        r = self.point(4, pending=True)
        with patch("postgres.rehearse", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.cat.prove(r)
        with self.assertRaises(RuntimeError):
            self.cat.rotate()
        self.assertTrue(self.cat.paths(rows[0])["code"].exists())

    def test_corrupt_retained_backup_prevents_retirement(self):
        rows = [self.point(i) for i in range(3)]
        self.cat.paths(rows[2])["db"].write_bytes(b"not a backup")
        with self.assertRaises(RuntimeError):
            self.cat.rotate()
        self.assertTrue(self.cat.paths(rows[0])["code"].exists())

    def test_no_live_directory_in_catalog(self):
        with self.assertRaises(RuntimeError):
            self.cat.new("20261012-113000-0123456789ab", "20261012-113000", "release", self.src)
        for name in ["data/student", "../docker.env", "/target", "tools/cert-new-1/key",
                     "tools/guardianangel.net.cn_nginx/tls", "x/../ok", "doc/online-data-backups/db.sql"]:
            with self.subTest(name=name), self.assertRaises(RuntimeError):
                release.destination(self.home, name)

    def test_corrupt_object_and_unsafe_restore(self):
        r = self.point(1)
        with self.assertRaises(RuntimeError):
            self.cat.restore(r["id"], self.src)
        m = self.cat.manifest(r)
        v = m["data/file"][2]
        self.cat.files.blob(v).write_bytes(gzip.compress(b"wrong"))
        with self.assertRaises(RuntimeError):
            self.cat.validate(r)
        m["../escape"] = m.pop("data")
        with self.assertRaises((RuntimeError, KeyError)):
            self.cat.files.verify(m)

    def test_baseline_and_mutations_restore_exactly(self):
        base = self.home / "base.tar.gz"
        with tarfile.open(base, "w:gz") as t:
            t.add(self.src / "file", arcname="data/file")
        self.cat.files.info.unlink()
        self.cat.files.init(base, snapshots.sha(base))
        r = self.point(1)
        self.assertEqual(self.cat.manifest(r)["data/file"][0], "base")
        (self.src / "file").rename(self.src / "renamed")
        r2 = self.point(2)
        for i, row in enumerate((r, r2)):
            target = self.home / ("copy" + str(i))
            self.cat.restore(row["id"], target)
            names = {p.name for p in (target / "files/data").iterdir()}
            self.assertEqual(names, {"x", "renamed" if i else "file"})
        base.write_bytes(b"corrupt")
        with self.assertRaises(RuntimeError):
            self.cat.validate(r)

    def test_skip_raw_postgres_and_change_detection(self):
        for name in ["postgres", "postgres-backups", "tmp"]:
            (self.src / name).mkdir()
            (self.src / name / "forbidden").touch()
        m = self.cat.manifest(self.point(1))
        self.assertEqual(set(m), {"data", "data/file", "data/x"})
        (self.src / "file").write_text("modified")
        self.assertNotEqual(m["data/file"][2], self.cat.manifest(self.point(2))["data/file"][2])

    def test_failed_write_is_atomic(self):
        f = self.home / "important"
        f.write_bytes(b"original")
        with self.assertRaises(OSError):
            snapshots.atomic(f, lambda out: (_ for _ in ()).throw(OSError("full")))
        self.assertEqual(f.read_bytes(), b"original")

    def test_failure_after_migration_is_manual(self):
        row = self.point(4)
        row["phase"] = "migrating"
        with patch("release.docker") as dock:
            release.recover(self.cat, row)
            dock.assert_not_called()
        self.assertEqual(row["phase"], "intervention")
        with self.assertRaises(RuntimeError):
            self.point(5)

    def test_missing_backup_disk_pressure_and_alerts(self):
        v = {"free": 0, "level": "critical"}
        self.assertIn("daily-missing-or-stale", manager.alert_state([], 0, v, "")["flags"])
        rows = [{"phase": "intervention", "kind":"release"}]
        self.assertIn("migration-review-required",manager.alert_state(rows,0,v,"")["flags"])
        with patch("snapshots.disk",return_value=v), self.assertRaises(RuntimeError):
            original_capacity(self.home, 1000)

    def test_refuse_incomplete_sql(self):
        p = self.home / "bad.gz"
        p.write_bytes(gzip.compress(b"-- PostgreSQL database dump\n" + b"." * 400))
        with self.assertRaises(RuntimeError):
            postgres.validate_sql(p)

    def test_failed_rollback_and_candidate_replacement_are_not_hidden(self):
        rows = [self.point(i) for i in range(3)]
        with patch("catalog.unlink_exact", side_effect=PermissionError), self.assertRaises(PermissionError):
            self.cat.rotate()
        self.assertIn("retiring", self.cat.state)
        self.cat.paths(rows[0])["db"].write_bytes(b"replaced")
        with self.assertRaises(RuntimeError):
            self.cat.rotate()


    def test_real_thresholds_and_inode_pressure(self):
        for used, expected in ((74,"ok"),(75,"warning"),(85,"high"),(90,"critical")):
            v = SimpleNamespace(f_blocks=100, f_bfree=100-used, f_frsize=snapshots.GIB,
                                f_files=100, f_favail=100)
            with self.subTest(used=used), patch("snapshots.shutil.disk_usage",
                     return_value=(100*snapshots.GIB, used*snapshots.GIB, (100-used)*snapshots.GIB)), \
                 patch("snapshots.os.statvfs", create=True, return_value=v):
                self.assertEqual(snapshots.disk(self.home)["level"], expected)
                v.f_favail = 2
                self.assertEqual(snapshots.disk(self.home)["level"], "critical")

    def test_deployment_requires_a_recent_rehearsal(self):
        with patch("manager.capacity"), patch("manager.health"), patch("manager.disk"), \
             patch("manager.ROOT", self.cat.root), patch("manager.RELEASES", self.cat.root):
            with self.assertRaisesRegex(RuntimeError, "daily"):
                manager.preflight(self.cat, 100)
            self.point(1, "daily")
            manager.preflight(self.cat, 100)

    def test_cached_baseline_is_not_a_substitute_for_content_validation(self):
        self.cat.files.info.unlink()
        with tarfile.open(self.home / "original.tgz", "w:gz") as t:
            t.add(self.src / "file", arcname="data/file")
        archive = self.home / "original.tgz"
        self.cat.files.init(archive, snapshots.sha(archive))
        self.cat.files.index.write_bytes(b"{}")
        with self.assertRaises(RuntimeError):
            self.cat.files.baseline(full=True)

    def test_buildx_has_private_writable_state_with_home_protected(self):
        unit = (OPS / "lanshare-backup@.service").read_text(encoding="utf-8").splitlines()
        self.assertIn("ProtectHome=true", unit)
        self.assertIn("RuntimeDirectory=lanshare-backup-%i", unit)
        self.assertIn("RuntimeDirectoryMode=0700", unit)
        self.assertIn("Environment=DOCKER_CONFIG=/run/lanshare-backup-%i", unit)

    def test_cache_cleanup_cannot_delete_tags_or_volumes(self):
        with patch("manager.exclusive"), patch("manager.disk", return_value={"level":"high"}), \
             patch("postgres.docker") as docker:
            manager.clean_cache()
            docker.assert_called_once_with("builder", "prune", "-af", "--keep-storage=0B", timeout=600)

    def test_image_retirement_requires_exact_tag_and_identity(self):
        tag = "lanshare-app:rollback-20261201-000001-app"
        self.cat.state["retired"] = [{"tags": {tag:"old"}}]
        with patch("manager.exclusive"), patch("postgres.docker", return_value=tag+" new") as docker:
            manager.clean_tags(self.cat)
            self.assertEqual(docker.call_count, 1)
        with patch("manager.exclusive"), patch("postgres.docker", side_effect=[tag+" old", "running"]) as docker:
            manager.clean_tags(self.cat)
            self.assertEqual(docker.call_count, 2)
        with patch("manager.exclusive"), patch("postgres.docker", side_effect=[tag+" old", "", ""]) as docker:
            manager.clean_tags(self.cat)
            docker.assert_called_with("image", "rm", tag)

    def test_no_access_to_live_environment_at_export(self):
        r = self.point(1)
        with patch("catalog.APP", self.src):
            with self.assertRaises(RuntimeError):
                self.cat.restore(r["id"], self.src / "must-not-exist")
        self.assertFalse((self.src / "must-not-exist").exists())


original_capacity = snapshots.capacity
