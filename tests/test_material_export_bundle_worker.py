from __future__ import annotations

import asyncio
import json
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException

from classroom_app.db.connection import LanShareSQLiteConnection
from classroom_app.routers.manage_parts import system_config
from classroom_app.db.schema_ai_jobs import ensure_ai_job_schema, reset_ai_job_schema_guard_for_tests
from classroom_app.db.schema_material_signatures import ensure_material_signature_schema
from classroom_app.services import ai_durable_job_service as jobs
from classroom_app.services import material_batch_service as batch
from classroom_app.services import material_bundle_staging as staging
from classroom_app.services import material_export_bundle_worker as worker
from classroom_app.services import material_signature_service as materials
from classroom_app.services import material_workflow_storage_service as storage
from classroom_app.services.signature_service import SignatureServiceError


class MaterialExportBundleWorkerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="signed-bundles-")))
        self.user = {"role": "teacher", "id": 11}
        self.docs = {"1": self._doc("1"), "2": self._doc("2"), "3": self._doc("3")}
        self.addCleanup(reset_ai_job_schema_guard_for_tests)
        reset_ai_job_schema_guard_for_tests()
        with self._connection() as conn:
            conn.executescript("""
                CREATE TABLE submissions (id INTEGER PRIMARY KEY, score REAL, feedback_md TEXT);
                CREATE TABLE signature_point_flows (id INTEGER PRIMARY KEY);
                CREATE TABLE signature_point_flow_items (id INTEGER PRIMARY KEY);
                CREATE TABLE signature_access_requests (
                    id INTEGER PRIMARY KEY, status TEXT, requested_at TEXT, requester_role TEXT, requester_id INTEGER
                );
            """)
            ensure_material_signature_schema(conn, engine="sqlite")
            ensure_ai_job_schema(conn, engine="sqlite")
        for module in (jobs, worker, storage):
            self.enterContext(patch.object(module, "get_db_connection", self._connection))
        self.enterContext(patch.object(materials, "DATA_DIR", self.root))
        self.enterContext(patch.object(batch, "load_material", side_effect=self._load_material))
        self.enterContext(patch.object(batch, "document_properties", side_effect=lambda conn, material: self.docs[material["material_id"]].copy()))
        self.enterContext(patch.object(worker, "load_material", side_effect=self._load_material))
        self.render = self.enterContext(patch.object(worker, "build_document_artifact", side_effect=self._render))

    def _connection(self):
        connection = sqlite3.connect(self.root / "fixture.db", factory=LanShareSQLiteConnection)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _doc(self, record_id):
        return {"material_type": "assessment_plan", "material_id": record_id, "document_type": "assessment_plan",
                "title": f"材料{record_id}", "material_revision": "revision-1", "content_fingerprint": "fingerprint-1",
                "updated_at": "2026-12-05 09:00:00", "complete": True, "properties": {}}

    def _load_material(self, conn, user, ref, *, write):
        doc = self.docs[ref["material_id"]]
        if doc.get("revoked"):
            raise SignatureServiceError(403, "无权操作这份材料。")
        return {**doc, "row": {"updated_at": doc["updated_at"]}, "owner_id": user["id"], "actor": user}

    def _render(self, conn, material, *, allow_incomplete, ensure_schema):
        self.assertFalse(ensure_schema)
        number = material["material_id"]
        return SimpleNamespace(filename=f"../考核{number}.docx", content=f"fixture {number}".encode())

    def _preflight(self, ids=("1",), key=None, user=None):
        payload = {"documents": [self.docs[record_id].copy() for record_id in ids], "idempotency_key": key}
        with self._connection() as conn:
            return batch.bundle_preflight(conn, user or self.user, payload)["id"]

    def _submit(self, bundle_id):
        with self._connection() as conn:
            return batch.submit_bundle(conn, self.user, bundle_id, True)

    def _record(self, bundle_id):
        with self._connection() as conn:
            return dict(conn.execute("SELECT * FROM material_export_bundles WHERE id=?", (bundle_id,)).fetchone())

    def _claim(self):
        return jobs.claim_due_ai_jobs(limit=1, worker_id="material-worker", lease_seconds=120)[0]

    def _execute(self, bundle_id, job):
        worker.process_export_bundle(bundle_id, job_id=job["id"], lease_token=job["lease_token"])

    def _start_process_writing_stage(self, bundle_id, job):
        # An actual second OS process owns an open staging file. Killing it
        # bypasses both the worker's finally path and the child's context exit.
        script = """
import sys, time
from pathlib import Path
from classroom_app.services import material_signature_service as materials
from classroom_app.services.material_bundle_staging import bundle_staging_lock, prepare_bundle_staging
data, bundle, job_id, attempt = sys.argv[1:]
materials.DATA_DIR = Path(data)
with bundle_staging_lock(bundle) as directory:
    with prepare_bundle_staging(directory, bundle, int(job_id), int(attempt)) as archive:
        with archive.open('wb') as output:
            output.write(b'partially generated ZIP')
            output.flush()
            (Path(data) / 'subprocess-ready').touch()
            time.sleep(60)
"""
        proc = subprocess.Popen([sys.executable, "-c", script, str(self.root), bundle_id, str(job["id"]), str(job["attempt_count"])],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(self._stop_process, proc)
        deadline = time.monotonic() + 10
        while not (self.root / "subprocess-ready").exists():
            self.assertIsNone(proc.poll(), "the staging fixture exited before opening its file")
            self.assertLess(time.monotonic(), deadline, "the staging fixture did not acquire its file")
            time.sleep(0.02)
        target = materials.bundle_artifact_target(bundle_id)
        stage = target.parent.parent / ".staging" / bundle_id / "output.zip"
        return proc, stage

    @staticmethod
    def _stop_process(proc):
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=5)

    def test_idempotency_preserves_scope_versions_and_single_queue_record(self):
        bundle_id = self._preflight(key="stable-click")
        self.assertEqual(bundle_id, self._preflight(key="stable-click"))
        self.assertNotEqual(bundle_id, self._preflight(key="stable-click", user={**self.user, "id": 12}))
        with self.assertRaises(SignatureServiceError) as conflicting:
            self._preflight(("2",), key="stable-click")
        self.assertEqual(409, conflicting.exception.status_code)
        self.docs["1"]["material_revision"] = "revision-2"
        with self.assertRaises(SignatureServiceError) as changed:
            self._preflight(key="stable-click")
        self.assertEqual(409, changed.exception.status_code)
        self.assertEqual("queued", self._submit(bundle_id)["status"])
        self.assertEqual("queued", self._submit(bundle_id)["status"])
        with self._connection() as conn:
            self.assertEqual(1, conn.execute("SELECT COUNT(*) FROM ai_jobs").fetchone()[0])
            with self.assertRaises(SignatureServiceError) as owner:
                batch.job_status(conn, {**self.user, "id": 12}, bundle_id, "bundle")
            self.assertEqual(404, owner.exception.status_code)

    def test_discard_releases_only_the_callers_unsubmitted_plan(self):
        abandoned = self._preflight(key="cancelled")
        with self._connection() as conn:
            self.assertFalse(batch.discard_bundle_preflight(conn, {**self.user, "id": 12}, abandoned)["discarded"])
            self.assertTrue(batch.discard_bundle_preflight(conn, self.user, abandoned)["discarded"])
            self.assertFalse(batch.discard_bundle_preflight(conn, self.user, abandoned)["discarded"])
        with self.assertRaises(SignatureServiceError) as late:
            self._submit(abandoned)
        self.assertEqual(410, late.exception.status_code)
        accepted = self._preflight(key="confirmed")
        self._submit(accepted)
        with self._connection() as conn:
            self.assertFalse(batch.discard_bundle_preflight(conn, self.user, accepted)["discarded"])
            self.assertEqual(1, conn.execute("SELECT COUNT(*) FROM ai_jobs").fetchone()[0])

    def test_admission_rejects_before_preflight_computation_and_keeps_confirmed_choice(self):
        first = self._preflight(key="one")
        second = self._preflight(key="two")
        third = self._preflight(key="three")
        fourth = self._preflight(key="four")
        with patch.object(batch, "selection_context") as expensive:
            with self.assertRaises(SignatureServiceError) as full:
                self._preflight(key="five")
            self.assertEqual(429, full.exception.status_code)
            expensive.assert_not_called()
        self._submit(first)
        self._submit(second)
        with self.assertRaises(SignatureServiceError) as busy:
            self._submit(third)
        self.assertEqual(429, busy.exception.status_code)
        self.assertEqual("preflight", self._record(third)["status"])
        self.assertEqual("preflight", self._record(fourth)["status"])

    def test_partial_zip_contains_only_confirmed_authorized_bytes_and_matching_manifest(self):
        bundle_id = self._preflight(("1", "2", "3"))
        self._submit(bundle_id)
        job = self._claim()
        self.docs["2"]["material_revision"] = "revision-2"
        self.docs["3"]["revoked"] = True
        self._execute(bundle_id, job)
        row = self._record(bundle_id)
        self.assertEqual("ready", row["status"])
        self.assertIn("部分文档", row["error_message"])
        meta = json.loads(row["artifact_json"])
        path = materials.artifact_path(meta)
        self.assertEqual([path], list(path.parent.iterdir()))
        results = json.loads(row["results_json"])
        self.assertEqual(["included", "failed", "failed"], [result["status"] for result in results])
        self.assertEqual(1, self.render.call_count)
        with zipfile.ZipFile(path) as archive:
            self.assertEqual([results[0]["filename"], "打包清单.json"], archive.namelist())
            self.assertEqual(b"fixture 1", archive.read(results[0]["filename"]))
            self.assertEqual(results, json.loads(archive.read("打包清单.json")))
        self._execute(bundle_id, job)
        self.assertEqual(1, self.render.call_count)

    def test_lost_attempt_cannot_publish_or_overwrite_reclaimed_attempt(self):
        bundle_id = self._preflight()
        self._submit(bundle_id)
        first = self._claim()
        successors = []
        render_document = worker._document_bytes

        def steal_after_render(*args, **kwargs):
            artifact = render_document(*args, **kwargs)
            with self._connection() as conn:
                conn.execute("UPDATE ai_jobs SET lease_expires_at = ? WHERE id = ?", ("2000-01-01T00:00:00", first["id"]))
            successors.append(self._claim())
            return artifact

        with patch.object(worker, "_document_bytes", side_effect=steal_after_render):
            with self.assertRaises(worker.MaterialExportLeaseLost):
                self._execute(bundle_id, first)
        target = materials.bundle_artifact_target(bundle_id)
        self.assertEqual([], list(target.parent.iterdir()))
        self.assertEqual("{}", self._record(bundle_id)["artifact_json"])
        self._execute(bundle_id, successors[0])
        with self._connection() as conn:
            worker.mark_export_bundle_failed(conn, bundle_id, "stale attempt", job_id=first["id"], attempt_count=first["attempt_count"])
        self.assertEqual("ready", self._record(bundle_id)["status"])
        self.assertTrue(target.is_file())

    def test_publish_failure_keeps_known_orphan_and_expiry_recovers_it(self):
        bundle_id = self._preflight()
        self._submit(bundle_id)
        job = self._claim()
        real_replace = worker.os.replace

        def interrupted_replace(src, dst):
            real_replace(src, dst)
            raise OSError("synthetic failure before database commit")

        with patch.object(worker.os, "replace", side_effect=interrupted_replace):
            with self.assertRaises(OSError):
                self._execute(bundle_id, job)
        target = materials.bundle_artifact_target(bundle_id)
        self.assertTrue(target.is_file())
        self.assertEqual("{}", self._record(bundle_id)["artifact_json"])
        with self._connection() as conn:
            conn.execute("UPDATE material_export_bundles SET expires_at = ? WHERE id = ?", ((datetime.now() - timedelta(hours=1)).isoformat(), bundle_id))
            self.assertEqual("expired", batch.job_status(conn, self.user, bundle_id, "bundle")["status"])
        storage.cleanup_expired_bundles()
        self.assertTrue(target.is_file(), "still-owned result must survive the expiry sweep")
        with self._connection() as conn:
            conn.execute("UPDATE ai_jobs SET status='dead_letter' WHERE id=?", (job["id"],))
            worker.mark_export_bundle_failed(conn, bundle_id, "terminal attempt", job_id=job["id"], attempt_count=job["attempt_count"])
        self.assertEqual("failed", self._record(bundle_id)["status"])
        self.assertEqual("expired material bundles=1", storage.cleanup_expired_bundles())
        self.assertEqual("expired", self._record(bundle_id)["status"])
        self.assertFalse(target.exists())

    def test_ready_archive_quota_blocks_submission_and_actual_oversize_publication(self):
        first = self._preflight(key="first")
        self._submit(first)
        job = self._claim()
        self._execute(first, job)
        size = json.loads(self._record(first)["artifact_json"])["size"]
        second = self._preflight(key="second")
        with patch.object(storage, "_READY_BUNDLE_LIMIT_BYTES", size):
            with self.assertRaises(SignatureServiceError) as full:
                self._submit(second)
            self.assertEqual(503, full.exception.status_code)
            self.assertEqual("preflight", self._record(second)["status"])
        with patch.object(storage, "_READY_BUNDLE_LIMIT_BYTES", size + 1):
            self._submit(second)
            with self.assertRaisesRegex(OSError, "成品存储已满"):
                self._execute(second, self._claim())
        self.assertEqual("{}", self._record(second)["artifact_json"])
        self.assertFalse(materials.bundle_artifact_target(second).exists())
        self.assertTrue(materials.bundle_artifact_target(first).is_file())

    def test_expired_claim_beyond_retry_budget_does_not_render_again(self):
        bundle_id = self._preflight()
        self._submit(bundle_id)
        job = self._claim()
        with self._connection() as conn:
            conn.execute("UPDATE ai_jobs SET attempt_count = max_attempts + 1 WHERE id = ?", (job["id"],))
        with self.assertRaisesRegex(RuntimeError, "达到重试上限"):
            self._execute(bundle_id, job)
        self.assertEqual("queued", self._record(bundle_id)["status"])
        self.render.assert_not_called()

    def test_reclaimed_worker_respects_live_process_and_removes_stage_after_kill(self):
        bundle_id = self._preflight()
        self._submit(bundle_id)
        first = self._claim()
        proc, stage = self._start_process_writing_stage(bundle_id, first)
        with self._connection() as conn:
            conn.execute("UPDATE ai_jobs SET lease_expires_at = '2000-01-01T00:00:00' WHERE id = ?", (first["id"],))
        successor = self._claim()
        self.assertGreater(successor["attempt_count"], first["attempt_count"])
        with self.assertRaises(staging.MaterialBundleStageBusy):
            self._execute(bundle_id, successor)
        self.assertTrue(stage.is_file())
        self.render.assert_not_called()
        self._stop_process(proc)
        self.assertTrue(stage.is_file(), "force-killing bypasses the child's normal cleanup")
        deadline = time.monotonic() + 5
        while True:
            try:
                self._execute(bundle_id, successor)
                break
            except staging.MaterialBundleStageBusy:
                # Windows can signal a terminated process before its filesystem
                # byte-range locks become available to another handle.
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.02)
        self.assertFalse(stage.parent.exists())
        self.assertEqual("ready", self._record(bundle_id)["status"])

    def test_expiry_cleanup_waits_for_canceled_process_then_reaps_its_abandoned_stage(self):
        bundle_id = self._preflight()
        self._submit(bundle_id)
        job = self._claim()
        proc, stage = self._start_process_writing_stage(bundle_id, job)
        with self._connection() as conn:
            conn.execute("UPDATE ai_jobs SET status = 'cancelled' WHERE id = ?", (job["id"],))
            conn.execute("UPDATE material_export_bundles SET expires_at = ? WHERE id = ?",
                         ((datetime.now() - timedelta(hours=1)).isoformat(), bundle_id))
        self.assertEqual("expired material bundles=0", storage.cleanup_expired_bundles())
        self.assertTrue(stage.is_file())
        self.assertNotEqual("expired", self._record(bundle_id)["status"])
        self._stop_process(proc)
        deadline = time.monotonic() + 5
        while storage.cleanup_expired_bundles() == "expired material bundles=0":
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)
        self.assertEqual("expired", self._record(bundle_id)["status"])
        self.assertFalse(stage.parent.exists())

    def test_stage_with_different_job_marker_keeps_unknown_files(self):
        bundle_id = self._preflight()
        self._submit(bundle_id)
        job = self._claim()
        with staging.bundle_staging_lock(bundle_id) as directory:
            directory.mkdir()
            (directory / f".lanshare-stage-v1-{bundle_id}-{job['id'] + 1}-1").mkdir()
            alien = directory / "output.zip"
            alien.write_bytes(b"different owner")
        with self.assertRaisesRegex(OSError, "归属|编号"):
            self._execute(bundle_id, job)
        self.assertEqual(b"different owner", alien.read_bytes())
        self.render.assert_not_called()

    def test_terminal_bundle_failure_and_job_transition_commit_together(self):
        bundle_id = self._preflight()
        self._submit(bundle_id)
        job = self._claim()

        def fail_bundle(conn):
            worker.mark_export_bundle_failed(conn, bundle_id, "terminal", job_id=job["id"], attempt_count=job["attempt_count"])

        def interrupt(conn):
            fail_bundle(conn)
            raise OSError("injected before committing the terminal transaction")

        with self.assertRaises(OSError):
            jobs.reschedule_ai_job(job, error_code="test", error_message="terminal", terminal=True,
                                   require_valid_lease=True, apply_terminal=interrupt)
        self.assertEqual("queued", self._record(bundle_id)["status"])
        with self._connection() as conn:
            self.assertEqual("running", conn.execute("SELECT status FROM ai_jobs WHERE id=?", (job["id"],)).fetchone()[0])
        self.assertEqual(jobs.JOB_DEAD_LETTER, jobs.reschedule_ai_job(
            job, error_code="test", error_message="terminal", terminal=True,
            require_valid_lease=True, apply_terminal=fail_bundle,
        ))
        self.assertEqual("failed", self._record(bundle_id)["status"])

    def test_admin_cancel_and_retry_obey_owner_and_global_budgets(self):
        cancelled = self._preflight(key="cancel")
        self._submit(cancelled)
        job = self._claim()
        with self._connection() as conn:
            jobs.cancel_ai_job_by_id(conn, job["id"])
        self.assertEqual("cancelled", self._record(cancelled)["status"])
        with self.assertRaises(worker.MaterialExportLeaseLost):
            self._execute(cancelled, job)

        for key in ("another-one", "another-two"):
            self._submit(self._preflight(key=key))
        for limits, expected in (((2, 32), 429), ((3, 2), 503)):
            with patch.object(batch, "_SUBMITTED_BUNDLE_LIMIT", limits):
                with self.assertRaises(SignatureServiceError) as busy, self._connection() as conn:
                    jobs.requeue_ai_job(conn, job["id"])
                self.assertEqual(expected, busy.exception.status_code)
            with self._connection() as conn:
                self.assertEqual("cancelled", conn.execute("SELECT status FROM ai_jobs WHERE id=?", (job["id"],)).fetchone()[0])
            self.assertEqual("cancelled", self._record(cancelled)["status"])

        with patch.object(batch, "_SUBMITTED_BUNDLE_LIMIT", (3, 32)), self._connection() as conn:
            self.assertEqual("queued", jobs.requeue_ai_job(conn, job["id"])["status"])
        self.assertEqual("queued", self._record(cancelled)["status"])

    def test_admin_cancel_cannot_overwrite_ready_bundle_or_reopen_expired_plan(self):
        bundle_id = self._preflight()
        self._submit(bundle_id)
        job = self._claim()
        self._execute(bundle_id, job)
        before = self._record(bundle_id)
        with self._connection() as conn:
            self.assertEqual("cancelled", jobs.cancel_ai_job_by_id(conn, job["id"])["status"])
        self.assertEqual(before, self._record(bundle_id))
        with self.assertRaises(SignatureServiceError) as ready, self._connection() as conn:
            jobs.requeue_ai_job(conn, job["id"])
        self.assertEqual(409, ready.exception.status_code)
        with self._connection() as conn:
            conn.execute("UPDATE material_export_bundles SET expires_at=? WHERE id=?",
                         ((datetime.now() - timedelta(hours=1)).isoformat(), bundle_id))
        with self.assertRaises(SignatureServiceError) as expired, self._connection() as conn:
            jobs.requeue_ai_job(conn, job["id"])
        self.assertEqual(410, expired.exception.status_code)

    def test_system_config_requeue_and_cancel_translate_signature_errors(self):
        bundle_id = self._preflight()
        self._submit(bundle_id)
        job = self._claim()
        self._execute(bundle_id, job)
        with self._connection() as conn:
            jobs.cancel_ai_job_by_id(conn, job["id"])
        admin = {"id": 11, "role": "teacher", "is_super_admin": True}
        with (
            patch.object(system_config, "get_db_connection", self._connection),
            patch.object(system_config, "_require_current_super_admin", return_value=None),
        ):
            with self.assertRaises(HTTPException) as ready_exc:
                asyncio.run(system_config.api_requeue_ai_job(job["id"], user=admin))
            self.assertEqual(409, ready_exc.exception.status_code)
            self.assertIn("当前打包状态", ready_exc.exception.detail)

            with self._connection() as conn:
                conn.execute("UPDATE material_export_bundles SET expires_at=? WHERE id=?",
                             ((datetime.now() - timedelta(hours=1)).isoformat(), bundle_id))
            with self.assertRaises(HTTPException) as expired_exc:
                asyncio.run(system_config.api_requeue_ai_job(job["id"], user=admin))
            self.assertEqual(410, expired_exc.exception.status_code)
            self.assertIn("已过期", expired_exc.exception.detail)

            with patch.object(
                system_config,
                "cancel_ai_job_by_id",
                side_effect=SignatureServiceError(503, "材料打包服务暂时繁忙"),
            ):
                with self.assertRaises(HTTPException) as cancel_exc:
                    asyncio.run(system_config.api_cancel_ai_job(job["id"], user=admin))
            self.assertEqual(503, cancel_exc.exception.status_code)
            self.assertIn("材料打包服务暂时繁忙", cancel_exc.exception.detail)
        with self._connection() as conn:
            self.assertEqual("cancelled", conn.execute("SELECT status FROM ai_jobs WHERE id=?", (job["id"],)).fetchone()[0])
