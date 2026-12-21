"""Race two sets of teacher devices in an owned PostgreSQL on loopback only.

Run with python tools/classecho_lab/instant_postgres.py. No database input.
"""

import hashlib
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier, Event
from uuid import uuid4

from _paths import report_path
from tools.capacity_poll_postgres_probe import _network_guard
from tools.isolated_environment import guard_dotenv_loading, isolate_sqlite_environment
from tools.native_postgres_temp import OwnedPostgresRuntime


def foundation(owned):
    import psycopg

    with psycopg.connect(user="rehearsal_admin", host="127.0.0.1", port=owned.port,
                         dbname="postgres", connect_timeout=5) as db:
        folder, listener, port = db.execute(
            "SELECT current_setting('data_directory'),current_setting('listen_addresses'),current_setting('port')"
        ).fetchone()
        if (Path(folder).resolve(), listener, int(port)) != (owned.cluster, "127.0.0.1", owned.port):
            raise RuntimeError("Refusing an unverified cluster")
        from classroom_app.db.postgres_indexes import _build_in_memory_sqlite_schema
        from tools import db_postgres_export as exporter

        # Same synthetic foundation and runtime migrations as the weekly snapshot rehearsal.
        with closing(_build_in_memory_sqlite_schema()) as source:
            tables = exporter._table_names(source)
            for table in tables:
                db.execute(exporter._create_table_sql(table, exporter._columns(source, table),
                           type_overrides=exporter._foreign_key_type_overrides(source, table)))
            for builder in (exporter._unique_constraints, exporter._foreign_key_constraints):
                for table in tables:
                    for statement in builder(source, table):
                        db.execute(statement)
    from classroom_app.db import schema, schema_gongwen, schema_scheduler
    from classroom_app.db.connection import get_db_connection

    with get_db_connection() as c:
        schema_gongwen.ensure_gongwen_schema(c)
        schema_scheduler.ensure_scheduler_schema(c)
    schema.init_database()


def evidence_race(actor):
    from fastapi import HTTPException
    from classroom_app.schemas import classecho as model
    from classroom_app.services import classecho_evidence as evidence
    from classroom_app.services import classecho_identity as auth
    from classroom_app.services import classecho_instant as instant
    from classroom_app.services import classecho_minutes as minutes
    from tools.classecho_lab.phase_b_fixture import device

    with auth.transaction() as c:
        writer, reviewer, deleter = [device(c, actor=actor, public=public)["token"] for public in (True, False, False)]
        item, = instant.history(c, auth.bearer(c, reviewer), 0)["items"]
    rid, rec = item["run_id"], uuid4().hex
    segment = dict(seq=1, start_ms=0, end_ms=12000, origin="unknown", uncertain=True, prior=[],
                   body="如何确认课堂学习目标？请大家周五提交作业。")
    digest = hashlib.sha256((auth.canonical(segment)+"\n").encode()).hexdigest()
    with auth.transaction() as c:
        d = auth.bearer(c, writer, write=True)
        for kind, cmd in (
            ("register", model.Registration(run_id=rid, base_rev=0, request_id=uuid4().hex, storage_confirmed=True)),
            ("batches", model.Batch(request_id=uuid4().hex, rev=1, segments=[segment])),
            ("seal", model.Seal(request_id=uuid4().hex, rev=1, total=1, digest=digest, duration_ms=12000)),
        ):
            receipt = minutes.upload(c, d, rid, rec, kind, cmd)
            assert receipt == minutes.upload(c, d, rid, rec, kind, cmd)
        assert receipt["sealed"]
    with auth.transaction() as c:
        minutes.upload(c, auth.bearer(c, writer, write=True), rid, rec, "register",
                       model.Registration(run_id=rid, base_rev=1, request_id=uuid4().hex, storage_confirmed=True))
    with auth.transaction(False) as c:
        d = auth.bearer(c, reviewer)
        current, = instant.history(c, d, 0)["items"]
        assert (current["recordings"], current["drafts"]) == (1, 1)
        archive, = evidence.archive(c, d, 0, private_web=True, offering=item["offering"])["items"]
        assert archive["rev"] == 1 and archive["title"] == item["title"]
        assert evidence.timeline(c, d, rec, 0, 1, private_web=True)["segments"] == [segment]
        assert minutes.read(c, rec, 1)

    # One writer holds the instant lock. In the reverse ordering deletion
    # owns the lock and a delayed batch must not bring back the transcript.
    write_first = actor == 101
    locked = Event()
    start = Barrier(3, timeout=15)

    def race(operation):
        first = operation == ("upload" if write_first else "delete")
        if not first:
            assert locked.wait(15)
        try:
            with auth.transaction() as c:
                c.execute("SET LOCAL lock_timeout='8s'")
                c.execute("SET LOCAL statement_timeout='12s'")
                token = {"upload": writer, "delete": deleter, "withdraw": reviewer}[operation]
                d = auth.bearer(c, token, write=True)
                if not first:
                    start.wait()
                if operation == "upload":
                    result = minutes.upload(c, d, rid, rec, "batches",
                                            model.Batch(request_id=uuid4().hex, rev=2, segments=[segment]))
                elif operation == "delete":
                    result = instant.delete(c, d, rid, model.InstantDelete(
                        command_id=uuid4().hex, deadline=auth.now()+90,
                        epoch=item["epoch"], version=item["version"], confirmed=True))
                else:
                    result = evidence.withdraw(c, d, rec)
                if first:
                    locked.set()
                    start.wait()
                return result
        except HTTPException as exc:
            if operation != "upload" or write_first or exc.status_code != 410:
                raise
            return "gone"

    with ThreadPoolExecutor(3) as pool:
        uploaded, deleted, withdrawn = list(pool.map(race, ("upload", "delete", "withdraw")))
    assert deleted["deleted"] and withdrawn["withdrawn"]
    assert uploaded["watermark"] == 1 if write_first else uploaded == "gone"
    with auth.transaction(False) as c:
        for table in ("ce_instant_minutes", "ce_segments", "ce_sync_receipts", "ce_capture_context"):
            assert not c.execute(f"SELECT 1 FROM {table} WHERE recording_id=?", (rec,)).fetchone()
        assert c.execute("SELECT COUNT(*) FROM ce_evidence_audit WHERE recording_id=? AND action='withdraw'",
                         (rec,)).fetchone()[0] == 1


def exercise():
    from fastapi import HTTPException
    from classroom_app.schemas import classecho as model
    from classroom_app.services import classecho_identity as auth
    from classroom_app.services import classecho_instant as instant
    from classroom_app.services import classecho_runs as runs
    from tools.classecho_lab.phase_b_fixture import device

    n = 10
    with auth.transaction() as c:
        c.execute("""INSERT INTO teachers(id,name,email,hashed_password)
                     VALUES(101,'甲','a@example.invalid','fake'),(102,'乙','b@example.invalid','fake')""")
        teachers = [device(c, actor=101, public=True) for _ in range(n)]
        teachers += [device(c, actor=102) for _ in range(n)]
    gate = Barrier(len(teachers), timeout=30)
    common = uuid4().hex

    def worker(index):
        cmd = model.InstantCreate(command_id=common if index < n else uuid4().hex, deadline=auth.now()+90)
        gate.wait()
        try:
            with auth.transaction() as c:
                return instant.create(c, auth.bearer(c, teachers[index]["token"], write=True), cmd)
        except HTTPException as e:
            if e.status_code != 409:
                raise
            return None

    with ThreadPoolExecutor(len(teachers)) as pool:
        results = list(pool.map(worker, range(len(teachers))))
    assert len({item["run_id"] for item in results[:n]}) == 1
    assert sum(item["is_host"] for item in results[:n]) == 1
    assert sum(bool(item) for item in results[n:]) == 1
    selected = next(i for i in range(n) if not results[i]["is_host"])
    with auth.transaction() as c:
        assert c.execute("SELECT COUNT(*) FROM ce_instant_runs").fetchone()[0] == 2
        d = auth.bearer(c, teachers[selected]["token"], write=True)
        item, = instant.history(c, d, 0)["items"]
        rid = item["run_id"]
        for action in ("join", "recover", "end"):
            cmd = model.Command(command_id=uuid4().hex, deadline=auth.now()+90,
                                epoch=item["epoch"], version=item["version"])
            item = runs.execute(c, d, rid, action, cmd)
        assert item["status"] == "ended"
    for actor in (101, 102):
        evidence_race(actor)
    with auth.transaction(False) as c:
        for table in ("class_offerings", "class_offering_sessions", "classes", "courses", "class_offering_class_links"):
            assert not c.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone(), table
    return {"devices": 2*n, "teachers": 2, "run_count": 2, "idempotent_replays": n-1,
            "duplicate_open_conflicts": n-1, "recover_end_delete": True,
            "upload_archive_previous_revision": True, "upload_delete_withdraw_races": 2, "production": False}


if __name__ == "__main__":
    guard_dotenv_loading()
    _network_guard()
    with OwnedPostgresRuntime(report_path(".codex-temp/evidence/classecho"), prefix="instant-pg-") as owned:
        isolate_sqlite_environment(owned.runtime)
        owned.start()
        os.environ.update(DB_ENGINE="postgres", POSTGRES_BACKEND_READY="true", CLASSECHO_EVIDENCE="1",
                          CLASSECHO_ENABLED="1", CLASSECHO_INSTANT="1", SECRET_KEY=uuid4().hex,
                          DATABASE_URL=f"postgresql://rehearsal_admin@127.0.0.1:{owned.port}/postgres")
        foundation(owned)
        result = exercise()
        owned.write_evidence_json("result.json", result)
    print(result, owned.target, owned.cleanup_result)
