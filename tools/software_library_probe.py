"""Opt-in loopback probes. Uses disposable storage, synthetic identities and the built web UI."""

import argparse
import hashlib
import json
import os
import socket
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def seed(conn):
    for teacher in [101, 102, 103]:
        school = "local" if teacher != 103 else "remote"
        conn.execute("""INSERT INTO teachers(id,name,email,hashed_password,school_code,school_name,college,department,is_super_admin)
            VALUES(?,?,?,'fake',?,'合成学校','甲学院','计算机系',0)""",
            (teacher, f"教师{teacher}", f"demo{teacher}@example.invalid", school))
    for index, (school, college, department) in enumerate([
            ("local", "甲学院", "计算机系"), ("local", "甲学院", "计算机系"), ("local", "甲学院", "其他系"),
            ("local", "乙学院", "其他系"), ("remote", "甲学院", "计算机系")], 1):
        conn.execute("INSERT INTO classes(id,name,created_by_teacher_id,school_code) VALUES(?,?,?,?)",
                     (index, f"示范班{index}", 103 if index == 5 else 101, school))
        conn.execute("""INSERT INTO students(id,name,class_id,student_id_number,school_code,college,department)
                        VALUES(?,?,?,?,?,?,?)""", (index, f"学生{index}", index, f"s{index}", school, college, department))


def browser(out, box):
    import asyncio
    import uvicorn
    from fastapi import Request
    from classroom_app import config
    from classroom_app.app import app
    from classroom_app.database import init_database, get_db_connection
    from classroom_app.dependencies import get_current_user
    from classroom_app.services import file_service

    assert config.DB_ENGINE == "sqlite" and Path(config.DB_PATH).resolve().is_relative_to(box)
    assert all(p.resolve().is_relative_to(box) for p in [config.CHUNKED_UPLOADS_DIR, file_service.GLOBAL_FILES_DIR])
    file_service.GLOBAL_FILES_LEGACY_DIRS = ()
    init_database()
    with get_db_connection() as c:
        seed(c)

    def synthetic(request: Request):
        who = int(request.headers["x-test-person"])
        assert who in {1, 2, 101, 102}
        return {"id": who, "role": "teacher" if who >= 100 else "student", "name": f"合成用户{who}"}

    with patch.dict(app.dependency_overrides, {get_current_user: synthetic}), socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, proxy_headers=False,
                                              lifespan="off", access_log=False, log_level="error", ws="none", timeout_graceful_shutdown=3))
        def serve():
            with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
                runner.run(server.serve(sockets=[sock]))

        thread = threading.Thread(target=serve)
        thread.start()
        try:
            for _ in range(150):
                if server.started:
                    break
                time.sleep(.1)
            assert server.started
            subprocess.run(["node", str(Path(__file__).with_suffix(".cjs")), f"http://127.0.0.1:{port}", str(out)],
                           cwd=ROOT, check=True, timeout=160)
        finally:
            server.should_exit = True
            thread.join(30)
            assert not thread.is_alive()


def postgres(out, box, owned):
    from psycopg import connect
    from psycopg_pool import ConnectionPool
    from classroom_app.db.postgres import LanSharePostgresConnection, sqlite_compatible_dict_row
    from classroom_app.db.schema_software_tools import ensure_software_tools_schema
    from classroom_app.services import file_service as fs, software_library as lib, software_uploads as up
    from classroom_app.schemas.software_tools import Prepare, Publish
    from classroom_app import config

    kwargs = dict(host="127.0.0.1", port=owned.port, user="rehearsal_admin", dbname="postgres")
    with connect(**kwargs) as raw:
        path, host, port = raw.execute(
            "SELECT current_setting('data_directory'),current_setting('listen_addresses'),current_setting('port')"
        ).fetchone()
        assert Path(path).resolve() == owned.cluster and host == "127.0.0.1" and int(port) == owned.port
    assert config.DB_ENGINE == "postgres" and all(
        p.resolve().is_relative_to(box) for p in [config.CHUNKED_UPLOADS_DIR, fs.GLOBAL_FILES_DIR])
    fs.GLOBAL_FILES_LEGACY_DIRS = ()
    with ConnectionPool(kwargs={**kwargs, "row_factory": sqlite_compatible_dict_row}, min_size=6, max_size=10) as pool:
        def db():
            return LanSharePostgresConnection(pool.getconn(), pool=pool)

        with db() as c:
            c.execute("""CREATE TABLE teachers(id BIGINT PRIMARY KEY, name TEXT,email TEXT,hashed_password TEXT,
                         school_code TEXT,school_name TEXT,college TEXT,department TEXT,is_super_admin INTEGER,is_active INTEGER)""")
            c.execute("""CREATE TABLE classes(id BIGINT PRIMARY KEY,name TEXT,created_by_teacher_id BIGINT,
                         school_code TEXT,school_name TEXT,department TEXT,college TEXT)""")
            c.execute("""CREATE TABLE students(id BIGINT PRIMARY KEY,name TEXT,class_id BIGINT,student_id_number TEXT,
                         school_code TEXT,college TEXT,department TEXT,school_name TEXT,enrollment_status TEXT)""")
            c.execute("CREATE TABLE class_offerings(id BIGINT,class_id BIGINT,teacher_id BIGINT)")
            c.execute("CREATE TABLE class_offering_class_links(offering_id BIGINT,class_id BIGINT)")
            seed(c)
            ensure_software_tools_schema(c)
            ensure_software_tools_schema(c)

        payload = b"demo" * 1024 * 300
        digest = hashlib.sha256(payload).hexdigest()

        def prepare(actor):
            code = up.challenge(actor)["challenge"]
            return up.prepare(actor, Prepare(filename="test.zip", size=len(payload), digest=digest,
                                            challenge=code, proof=hashlib.sha256(code.encode()+payload).hexdigest()))

        def publish(actor, ticket):
            return lib.publish(actor, Publish(upload_id=ticket, name="demo", version="2.0", platform="Linux",
                                              introduction="Synthetic", scope_level="class", class_ids=[1, 2]))["id"]

        def reader(i):
            with db() as c:
                user = {"role": "student", "id": 1 + i % 2}
                rows = lib.catalog(c, user, q="demo")["items"]
                assert len(rows) == 2
                return lib.get_tool(c, user, rows[0]["id"])["file_hash"]

        with patch.object(up, "get_db_connection", db), patch.object(lib, "get_db_connection", db), \
                ThreadPoolExecutor(max_workers=16) as workers:
            ticket = prepare(101)["upload_id"]
            up.append(101, ticket, 0, payload)
            assert up.complete(101, ticket)["ready"]
            ids = list(workers.map(lambda _: publish(101, ticket), range(16)))
            assert set(ids) == {ticket}
            duplicate = prepare(102)
            assert duplicate["reused"]
            other = publish(102, duplicate["upload_id"])
            assert other != ticket
            begin = time.monotonic()
            assert list(workers.map(reader, range(120))) == [digest] * 120
            seconds = round(time.monotonic() - begin, 3)
            lib.change(101, ticket, 1, None)
            with db() as c:
                assert fs.count_global_file_references(c, digest) == 1
                assert lib.get_tool(c, {"role": "teacher", "id": 102}, other)["owned"]
    stats = dict(production=False, pg_pool=10, readers=16, reads=120, seconds=seconds, publish_replays=16, copies=2,
                 remaining_after_removal=1)
    (out / "postgres.json").write_text(json.dumps(stats, indent=2))
    print(stats)


def main():
    from tools.capacity_poll_postgres_probe import _network_guard
    from tools.isolated_environment import guard_dotenv_loading, isolate_sqlite_environment
    from tools.temp_path_safety import resolve_temp_child

    parser = argparse.ArgumentParser()
    parser.add_argument("out")
    parser.add_argument("--postgres", action="store_true")
    args = parser.parse_args()
    evidence = ROOT / ".codex-temp/evidence"
    out = resolve_temp_child(args.out, repo_root=ROOT, temp_root=evidence, default=evidence)
    out.mkdir(exist_ok=True, parents=True)
    scratch = ROOT / ".codex-temp/scratch"
    scratch.mkdir(exist_ok=True, parents=True)
    guard_dotenv_loading()
    _network_guard()
    with tempfile.TemporaryDirectory(dir=scratch, prefix="software-") as tmp:
        box = Path(tmp).resolve()
        isolate_sqlite_environment(box)
        os.environ.update(SECRET_KEY="synthetic-lab-only", TEMP=tmp, TMP=tmp, NO_PROXY="127.0.0.1")
        if args.postgres:
            from tools.native_postgres_temp import OwnedPostgresRuntime
            with OwnedPostgresRuntime(out, prefix="tools-pg-") as owned:
                owned.start()
                os.environ.update(DB_ENGINE="postgres", POSTGRES_BACKEND_READY="true",
                                  DATABASE_URL=f"postgresql://rehearsal_admin@127.0.0.1:{owned.port}/postgres")
                postgres(out, box, owned)
        else:
            browser(out, box)


if __name__ == "__main__":
    main()
