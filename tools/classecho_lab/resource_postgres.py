"""Race M4 resource redemption and origin slots against a disposable PostgreSQL."""

import argparse
import hashlib
import json
import os
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from _paths import report_path, scratch_root

from tools.capacity_poll_postgres_probe import _network_guard
from tools.classecho_lab import resource_fixture as lab
from tools.isolated_environment import guard_dotenv_loading, isolate_sqlite_environment
from tools.native_postgres_temp import OwnedPostgresRuntime


def exercise(owned, box):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from psycopg import connect
    from psycopg_pool import ConnectionPool

    from classroom_app import dependencies
    from classroom_app.db.postgres import (
        LanSharePostgresConnection,
        sqlite_compatible_dict_row,
    )
    from classroom_app.db.schema_behavior_inbox import ensure_behavior_inbox_schema
    from classroom_app.db.schema_software_tools import ensure_software_tools_schema
    from classroom_app.routers import classecho
    from classroom_app.services import classecho_identity as auth
    from classroom_app.services import file_service
    from tools.classecho_lab.companion.fixture import web
    from tools.classecho_lab.phase_b_fixture import device, seed

    conn = {
        "host": "127.0.0.1",
        "port": owned.port,
        "user": "rehearsal_admin",
        "dbname": "postgres",
    }
    with connect(**conn) as raw:
        path, host, port = raw.execute(
            "SELECT current_setting('data_directory'),current_setting('listen_addresses'),current_setting('port')"
        ).fetchone()
        assert (
            Path(path).resolve() == owned.cluster
            and host == "127.0.0.1"
            and int(port) == owned.port
        )
    app = FastAPI()
    app.include_router(classecho.router)
    file_service.GLOBAL_FILES_DIR = box / "blobs"
    file_service.GLOBAL_FILES_LEGACY_DIRS = ()
    data = b"synthetic"
    sha = hashlib.sha256(data).hexdigest()
    path = file_service.global_file_write_path(sha)
    path.parent.mkdir(parents=True)
    path.write_bytes(data)
    with ConnectionPool(
        kwargs={**conn, "row_factory": sqlite_compatible_dict_row},
        min_size=8,
        max_size=8,
    ) as pool:

        def db():
            return LanSharePostgresConnection(pool.getconn(), pool=pool)

        with db() as c:
            seed(c, "lab")
            for table, cols in [
                ("students", "school_name college"),
                ("classes", "school_code school_name department college"),
                ("teachers", "school_code school_name college department"),
            ]:
                for col in cols.split():
                    c.execute(
                        f"ALTER TABLE {table} ADD COLUMN {col} TEXT DEFAULT 'test'"
                    )
            c.execute(
                "ALTER TABLE teachers ADD COLUMN is_super_admin INTEGER DEFAULT 0"
            )
            ensure_behavior_inbox_schema(c)
            ensure_software_tools_schema(c)
            c.execute(
                """INSERT INTO software_tools VALUES (?,1,?,?,'lesson.zip','Demo','1',
                      'Linux','demo','demo','public','a','b','c','d',0,0,1)""",
                (lab.TOOL, sha, len(data)),
            )
            actors = [(1, "teacher")] + [(i, "student") for i in range(1, 41)]
            people = [
                (device(c, role, i)["token"], web(c, i, role)) for i, role in actors
            ]
        with (
            patch.object(auth, "get_db_connection", db),
            patch.object(dependencies, "get_db_connection", db),
            TestClient(app, base_url=lab.ORIGIN) as client,
        ):

            def call(i, route, data, method="POST", codes=(200,)):
                r = client.request(
                    method,
                    lab.BASE + route,
                    json=data,
                    headers=lab.headers(people[i][0]),
                )
                assert r.status_code in codes, (route, r.status_code, r.text[:180])
                return r

            rid = call(0, "classroom-runs", lab.command(offering=11, lesson=51)).json()[
                "run_id"
            ]
            base = "runs/" + rid + "/"
            for i in range(1, 41):
                call(i, base + "join", lab.command(epoch=1, version=1))
            call(
                0,
                base + "policy",
                lab.command(
                    epoch=1, version=1, capabilities=["watch", "resource"], seconds=600
                ),
                "PATCH",
            )
            scope = {"run_id": rid, "epoch": 1, "version": 2}
            intent = lab.intent(client, people[1][1]).json()["intent"]

            def redeem(_):
                return call(
                    1, "resource-grants", dict(scope, intent=intent), codes=(200, 410)
                ).status_code

            def issue(i):
                k = lab.intent(client, people[i][1]).json()["intent"]
                return call(i, "resource-grants", dict(scope, intent=k)).json()[
                    "grant_id"
                ]

            def origin(pair):
                i, g = pair
                r = call(
                    i,
                    "resource-actions",
                    {"grant_id": g, "action": "origin"},
                    codes=(200, 429),
                )
                if r.status_code == 429:
                    assert int(r.headers["Retry-After"]) >= 3
                return r.status_code

            with ThreadPoolExecutor(20) as workers:
                grants = list(workers.map(redeem, range(12)))
                keys = list(workers.map(issue, range(1, 41)))
                slots = list(workers.map(origin, enumerate(keys, 1)))
            assert grants.count(200) == slots.count(200) == 1
            winner = slots.index(200)
            r = call(winner + 1, "resource-stream/" + keys[winner], None, "GET")
            assert r.content == data
            return {"redeem": grants, "origin": slots, "verified": True, "pool": 8}


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("report", type=Path)
    dest = report_path(p.parse_args().report)
    guard_dotenv_loading()
    _network_guard()
    with tempfile.TemporaryDirectory(dir=scratch_root(), prefix="resource-pg-") as root:
        isolate_sqlite_environment(Path(root))
        with OwnedPostgresRuntime(dest.parent, prefix="m4-pg-") as owned:
            owned.start()
            os.environ.update(
                lab.FLAGS,
                DB_ENGINE="postgres",
                POSTGRES_BACKEND_READY="true",
                POSTGRES_POOL_ENABLED="false",
                DATABASE_URL=f"postgresql://rehearsal_admin@127.0.0.1:{owned.port}/postgres",
                SECRET_KEY="local-resource-lab",
            )
            result = exercise(owned, Path(root))
    dest.write_text(json.dumps(result))
    print(result)
