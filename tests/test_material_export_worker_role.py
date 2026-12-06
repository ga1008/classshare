from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

import yaml

from classroom_app import material_export_worker as entrypoint
from classroom_app.services import durable_process_job_worker as worker


class MaterialExportWorkerRoleTests(unittest.IsolatedAsyncioTestCase):
    async def _claim_filters(self, *, external: bool, dedicated: bool):
        stop = asyncio.Event()
        lane_count = 1 if dedicated else 3 if external else 4
        lanes = []

        def claim(**options):
            lanes.append(options)
            if len(lanes) == lane_count:
                stop.set()
            return []

        with (
            patch.object(worker, "MATERIAL_EXPORT_WORKER_EXTERNAL", external),
            patch.object(worker, "claim_due_ai_jobs", side_effect=claim),
            patch.object(worker, "claim_result_ready_ai_jobs", return_value=[]) as delivery,
        ):
            await asyncio.wait_for(worker._worker_loop(0, stop, material_export_only=dedicated), timeout=2)
        delivery.assert_called_once()
        return lanes, delivery.call_args.kwargs["task_types"]

    async def test_external_mode_excludes_export_from_app_execution_and_delivery(self):
        app_lanes, app_delivery = await self._claim_filters(external=True, dedicated=False)
        self.assertEqual([worker.BASE_TASK_TYPES, ("attendance_export",), ("attendance_parse",)],
                         [lane["task_types"] for lane in app_lanes])
        self.assertNotIn(worker.MATERIAL_EXPORT_TASK, app_delivery)

    async def test_embedded_and_dedicated_workers_use_the_same_export_lane(self):
        embedded, embedded_delivery = await self._claim_filters(external=False, dedicated=False)
        dedicated, dedicated_delivery = await self._claim_filters(external=True, dedicated=True)
        self.assertIn(worker.MATERIAL_EXPORT_TASK, embedded_delivery)
        self.assertEqual((worker.MATERIAL_EXPORT_TASK,), dedicated_delivery)
        self.assertEqual(embedded[-1]["concurrency_lock_key"], dedicated[0]["concurrency_lock_key"])
        self.assertEqual(1, dedicated[0]["max_running"])
        self.assertEqual(1, embedded[-1]["max_running"])

    async def test_stop_drains_claimed_export_without_claiming_again(self):
        stop, started, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def execute(_job):
            started.set()
            await finish.wait()

        with (
            patch.object(worker, "claim_result_ready_ai_jobs", return_value=[]) as delivery,
            patch.object(worker, "claim_due_ai_jobs", return_value=[{"id": 1}]) as claim,
            patch.object(worker, "_execute", AsyncMock(side_effect=execute)),
        ):
            task = asyncio.create_task(worker.run_material_export_worker(stop))
            try:
                await asyncio.wait_for(started.wait(), timeout=2)
                stop.set()
                self.assertFalse(task.done())
            finally:
                stop.set()
                finish.set()
                await asyncio.wait_for(task, timeout=2)
        delivery.assert_called_once()
        claim.assert_called_once()

    async def test_heartbeat_covers_db_probe_and_is_removed_on_shutdown(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        heartbeat_path = Path(directory) / "heartbeat"
        heartbeat_path.write_text(str(time.monotonic() - 60), encoding="ascii")
        stop = asyncio.Event()
        with patch.object(entrypoint, "HEARTBEAT_PATH", heartbeat_path):
            self.assertFalse(entrypoint._healthy())
            with patch.object(entrypoint, "_probe_database") as probe:
                heartbeat = asyncio.create_task(entrypoint._heartbeat(stop))
                try:
                    async with asyncio.timeout(2):
                        while not entrypoint._healthy():
                            await asyncio.sleep(0.01)
                finally:
                    stop.set()
                    await asyncio.wait_for(heartbeat, timeout=2)
            self.assertFalse(entrypoint._healthy())
        probe.assert_called_once()
        self.assertEqual([], list(Path(directory).iterdir()))

    def test_compose_enables_the_export_consumer_only_as_a_postgres_pair(self):
        root = Path(__file__).resolve().parents[1]
        main = yaml.safe_load((root / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
        postgres = yaml.safe_load((root / "docker-compose.postgres.yml").read_text(encoding="utf-8"))["services"]
        self.assertEqual("0", main["app"]["environment"]["MATERIAL_EXPORT_WORKER_EXTERNAL"])
        self.assertNotIn("material-export-worker", main)
        self.assertEqual("1", postgres["app"]["environment"]["MATERIAL_EXPORT_WORKER_EXTERNAL"])
        role = postgres["material-export-worker"]
        self.assertEqual("1", role["environment"]["MATERIAL_EXPORT_WORKER_EXTERNAL"])
        self.assertEqual("2", role["environment"]["POSTGRES_POOL_MAX"])
        self.assertEqual(["material-export-worker"], role["command"])
        self.assertEqual(["./data:/app/data", "./storage:/app/storage:ro"], role["volumes"])
        self.assertEqual({"app", "postgres"}, set(role["depends_on"]))
