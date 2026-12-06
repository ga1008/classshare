"""Run the PostgreSQL material export consumer without starting the web app."""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
import signal
import time


HEARTBEAT_PATH = Path("/tmp/lanshare-material-export-worker.heartbeat")
HEARTBEAT_INTERVAL = 15
HEARTBEAT_MAX_AGE = 45


def _healthy() -> bool:
    try:
        age = time.monotonic() - float(HEARTBEAT_PATH.read_text(encoding="ascii"))
    except (OSError, ValueError):
        return False
    return 0 <= age <= HEARTBEAT_MAX_AGE


def _probe_database() -> None:
    from .database import get_db_connection

    with get_db_connection() as conn:
        conn.execute("SELECT id FROM ai_jobs LIMIT 0")
        conn.execute("SELECT id FROM material_export_bundles LIMIT 0")


async def _heartbeat(stop: asyncio.Event) -> None:
    pending_path = HEARTBEAT_PATH.with_suffix(".tmp")
    try:
        while not stop.is_set():
            try:
                await asyncio.to_thread(_probe_database)
                if not stop.is_set():
                    pending_path.write_text(str(time.monotonic()), encoding="ascii")
                    pending_path.replace(HEARTBEAT_PATH)
            except Exception as exc:
                HEARTBEAT_PATH.unlink(missing_ok=True)
                print(f"[MATERIAL EXPORT WORKER] heartbeat failed: {type(exc).__name__}")
            try:
                await asyncio.wait_for(stop.wait(), timeout=HEARTBEAT_INTERVAL)
            except asyncio.TimeoutError:
                pass
    finally:
        pending_path.unlink(missing_ok=True)
        HEARTBEAT_PATH.unlink(missing_ok=True)


async def _run() -> None:
    from .config import MATERIAL_EXPORT_WORKER_EXTERNAL
    from .db.connection import get_configured_db_engine
    from .services.durable_process_job_worker import run_material_export_worker

    if not MATERIAL_EXPORT_WORKER_EXTERNAL or get_configured_db_engine() != "postgres":
        raise SystemExit("The material export worker requires the external consumer role and PostgreSQL.")

    HEARTBEAT_PATH.unlink(missing_ok=True)
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()

    def request_stop(_signal, _frame):
        loop.call_soon_threadsafe(stop.set)

    previous = [
        (signum, signal.signal(signum, request_stop))
        for signum in (signal.SIGTERM, signal.SIGINT)
    ]
    heartbeat = asyncio.create_task(_heartbeat(stop))
    try:
        # A signal stops new claims. An already claimed operation retains its
        # heartbeat until it finishes, including library work running in threads.
        await run_material_export_worker(stop)
    finally:
        stop.set()
        try:
            await heartbeat
        finally:
            for signum, handler in previous:
                signal.signal(signum, handler)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="check the local worker heartbeat")
    if parser.parse_args().check:
        return 0 if _healthy() else 1

    from .db.postgres import close_connection_pool

    try:
        asyncio.run(_run())
    finally:
        # Close DB resources after asyncio has joined its executor threads.
        close_connection_pool()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
