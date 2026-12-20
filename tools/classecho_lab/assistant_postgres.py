"""R1b synthetic classroom races. Starts and removes its own loopback PostgreSQL.

Run with python tools/classecho_lab/assistant_postgres.py. No external DSN or
data path is accepted. Uses the production ASGI router, a bounded local pool
and deterministic application-level latency, bandwidth and response loss.
"""

import asyncio
import json
import math
import os
import random
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from _paths import report_path, scratch_root

from tools.capacity_poll_postgres_probe import _network_guard
from tools.classecho_lab.phase_b_fixture import device, seed
from tools.classecho_lab.resource_fixture import BASE, command, headers
from tools.isolated_environment import guard_dotenv_loading, isolate_sqlite_environment
from tools.native_postgres_temp import OwnedPostgresRuntime

ROOMS, STUDENTS, POOL = 5, 40, 12
NETWORK_SEED = 20261220


def require(condition, label):
    if not condition:
        raise RuntimeError(label)


def check_connection(raw, pg):
    row = raw.execute(
        """SELECT current_setting('data_directory') AS directory,current_setting('listen_addresses') AS listen,
                  inet_server_port(),host(inet_server_addr()),current_user,current_database(),
                  current_setting('server_version')"""
    ).fetchone()
    directory, listen, port, address, user, database, version = (row[i] for i in range(7))
    require(Path(directory).resolve(strict=True) == pg.cluster, "Unexpected cluster directory")
    require(listen == address == "127.0.0.1" and port == pg.port and port != 5432, "Unexpected address")
    require(user == "rehearsal_admin" and database == "postgres", "Unexpected cluster identity")
    return version


def fixtures(c):
    from classroom_app.db.schema_session_knowledge_trees import ensure_session_knowledge_tree_schema
    from classroom_app.db.schema_session_learning_materials import ensure_session_learning_materials_schema
    from classroom_app.services import classecho_identity as auth
    from classroom_app.services.material_search_schema import ensure_material_search_schema
    from classroom_app.services.material_text_extraction_service import EXTRACTOR_VERSION
    from classroom_app.services.session_knowledge_tree_service import source_fingerprint

    seed(c, "synthetic-only")
    # Add the lesson/assignment projections absent from the lean phase B lab.
    for sql in (
        "ALTER TABLE class_offerings ADD COLUMN home_learning_material_id BIGINT",
        "ALTER TABLE class_offering_sessions ADD COLUMN learning_material_id BIGINT",
        """ALTER TABLE assignments ADD COLUMN starts_at TEXT, ADD COLUMN auto_close INTEGER,
           ADD COLUMN late_submission_enabled INTEGER, ADD COLUMN late_submission_until TEXT""",
        """CREATE TABLE course_materials (id BIGINT PRIMARY KEY,teacher_id INTEGER,root_id BIGINT,parent_id BIGINT,
           name TEXT,material_path TEXT,node_type TEXT,preview_type TEXT,file_hash TEXT,updated_at TEXT)""",
        """CREATE TABLE course_material_assignments (material_id BIGINT,class_offering_id INTEGER,
           created_at TEXT,assigned_by_teacher_id INTEGER,publication_mode TEXT)""",
        """CREATE TABLE material_ai_import_records (package_material_id BIGINT,source_material_id BIGINT,
           parsed_material_id BIGINT,document_group TEXT)""",
    ):
        c.execute(sql)
    ensure_session_learning_materials_schema(c)
    ensure_session_knowledge_tree_schema(c)
    ensure_material_search_schema(c)
    rooms = []
    # A sixth empty room isolates the per-account rate-limit race.
    for room in range(ROOMS + 1):
        teacher, offering, lesson = 100 + room, 200 + room, 300 + room
        c.execute("INSERT INTO teachers VALUES(?,?,?,1,'fixture')",
                  (teacher, f"host-{room}", f"h{room}@example.invalid"))
        c.execute("INSERT INTO classes VALUES(?,?,?)", (teacher, f"room-{room}", teacher))
        c.execute("INSERT INTO class_offerings(id,teacher_id,class_id,course_id) VALUES(?,?,?,1)",
                  (offering, teacher, teacher))
        ids = [1000 + room * 100 + i for i in range(12)]
        c.execute("""INSERT INTO class_offering_sessions(id,class_offering_id,order_index,title,session_date,
                     learning_material_id) VALUES(?,?,1,?,'2026-12-20',?)""",
                  (lesson, offering, f"课程 {room}", ids[0]))
        for i, mid in enumerate(ids):
            name, digest = f"课程{room} 网络实验第{i}步.md", auth.digest(str(mid))
            c.execute("""INSERT INTO course_materials
                         VALUES(?,?,?,NULL,?,?,'file','markdown',?,'2026-12-20')""",
                      (mid, teacher, mid, name, name, digest))
            c.execute("""INSERT INTO class_offering_learning_materials
                         (class_offering_id,session_id,material_id,sort_order,ai_blurb_status,ai_blurb)
                         VALUES(?,?,?,?,'ready','检查转发表')""", (offering, lesson, mid, i))
            c.execute("""INSERT INTO material_search_documents
                         (material_id,teacher_id,file_hash,source_updated_at,extractor_version)
                         VALUES(?,?,?,'2026-12-20',?)""", (mid, teacher, digest, EXTRACTOR_VERSION))
            c.execute("""INSERT INTO material_search_chunks(material_id,locator_kind,page_number,heading,text)
                         VALUES(?,'slide',?,'最长前缀匹配','NEVER_SHARE')""", (mid, i + 1))
        tree = {"nodes": [{"label": f"概念{room}-{i}", "detail": "NEVER_SHARE"} for i in range(24)]}
        c.execute("""INSERT INTO session_knowledge_trees
                     (id,session_id,class_offering_id,teacher_id,status,source_fingerprint,tree_json)
                     VALUES(?,?,?,?,'ready',?,?)""",
                  (str(room), lesson, offering, teacher, source_fingerprint(c, ids), json.dumps(tree)))
        pupils = []
        if room < ROOMS:
            for sid in range(1 + room * STUDENTS, 1 + (room + 1) * STUDENTS):
                c.execute("UPDATE students SET class_id=?,name='NEVER_SHARE' WHERE id=?", (teacher, sid))
                pupils.append(device(c, "student", sid, public=True)["token"])
        host = device(c, "teacher", teacher, public=True)
        rooms.append(dict(host=host["token"], device=host["device_id"], offering=offering,
                          lesson=lesson, pupils=pupils, room=room, material_ids=ids))
    return rooms


def elapsed_ms(start):
    return 1000 * (time.perf_counter() - start)


def quantiles(values):
    values = sorted(values)
    return {
        "samples": len(values),
        **{f"p{p}_ms": round(values[math.ceil(len(values) * p / 100) - 1], 2) for p in (50, 95, 99)},
        "max_ms": round(values[-1], 2),
    }


def ledger(db):
    tables = ("ce_events", "ce_commands", "ce_participants", "ce_recordings", "ce_lesson_reminders",
              "login_attendance_access", "student_login_audit_logs", "submissions", "session_knowledge_trees")
    with db() as c:
        return {name: c.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0] for name in tables}


async def run(client, db, rooms):
    from classroom_app.services import classecho_identity as auth

    async def call(token, route, *, body=None, expected=(200,)):
        response = await client.request("GET" if body is None else "POST", BASE + route,
                                        headers=headers(token), json=body)
        require(response.status_code in expected, f"Unexpected status {response.status_code}, expected {expected}")
        require("NEVER_SHARE" not in response.text, "Unexpected sensitive field")
        if response.is_success:
            require(response.headers.get("cache-control") == "no-store", "Cacheable response")
        return response

    async def opened(room):
        response = await call(room["host"], "classroom-runs",
                              body=command(offering=room["offering"], lesson=room["lesson"]))
        room["rid"] = response.json()["run_id"]
        room["path"] = "runs/" + room["rid"]
        room["context"] = room["path"] + "/assistant/context?epoch=1&version=1"

    async def join(room, pupil):
        await call(pupil, room["path"] + "/join", body=command(epoch=1, version=1))
        frame = (await call(pupil, room["path"] + "?compact=true")).json()
        require(frame["offering"] == room["offering"] and not frame["is_host"], "Wrong student binding")
        return room, pupil, room["path"] + "?compact=true&projection=" + frame["projection"]

    await asyncio.gather(*(opened(room) for room in rooms))
    pupils = await asyncio.gather(*(join(r, p) for r in rooms for p in r["pupils"]))
    for room in rooms[:ROOMS]:
        snapshot = (await call(room["host"], room["path"])).json()
        require(snapshot["members"] == STUDENTS and snapshot["is_host"], "Wrong student count")
    counters = ledger(db)

    async def read(room, pupil, route):
        response = await call(pupil or room["host"], route)
        frame = response.json()
        require(frame["run_id"] == room["rid"] and frame["epoch"] == frame["version"] == 1, "Wrong frame")
        if pupil:
            require(frame["same"] and "materials" not in frame and "topics" not in frame, "Snapshot leak")
        else:
            require((frame["offering"], frame["lesson"]) == (room["offering"], room["lesson"])
                    and [m["id"] for m in frame["materials"]] == room["material_ids"]
                    and all(m["source"] == "heading" for m in frame["materials"])
                    and frame["topics"] == [f"概念{room['room']}-{i}" for i in range(24)]
                    and 0 < frame["expires_at_ms"] - frame["server_time_ms"] <= 60000, "Cross-room projection")
            require(room.setdefault("revision", frame["source_version"]) == frame["source_version"],
                    "Unstable version for unchanged bindings")
        return len(response.content)

    randomizer = random.Random(NETWORK_SEED)
    output = {"students": len(pupils), "rooms": ROOMS, "students_per_room": STUDENTS, "pool": POOL}
    for count in (1, ROOMS):
        items = pupils[:count * STUDENTS]
        hosts = [(room, None, room["context"]) for room in rooms[:count]]
        samples = {"baseline": [], "mixed": [], "context": []}
        await asyncio.gather(*(read(*item) for item in items + hosts))

        async def timed(item, group):
            start = time.perf_counter()
            await read(*item)
            samples["context" if item[1] is None else group].append(elapsed_ms(start))

        # Alternate order to avoid consistently charging warm-up to one group.
        for sequence in range(4):
            for group in (("baseline", "mixed") if sequence % 2 == 0 else ("mixed", "baseline")):
                batch = items + (hosts if group == "mixed" else [])
                randomizer.shuffle(batch)
                await asyncio.gather(*(timed(item, group) for item in batch))
        stats = {key: quantiles(values) for key, values in samples.items()}
        stats["student_p95_change_pct"] = round(
            (stats["mixed"]["p95_ms"] / stats["baseline"]["p95_ms"] - 1) * 100, 2
        )
        output[f"rooms_{count}"] = stats
        print("rooms", count, stats, flush=True)

    # Deterministic weak links. Delay outside the request so no connection is
    # held while a reply is in flight. One shared 7 Mbps server downlink.
    rates = {"student": [], "teacher": []}
    total_bytes = 0
    sent = 0
    uplink = asyncio.Lock()
    available_at = 0
    lost = set(randomizer.sample(range(820), 24))
    lost.add(200)  # exercise at least one lost host reply

    async def weak(item, index):
        nonlocal available_at, total_bytes, sent
        start = time.perf_counter()
        for attempt in range(2):
            rtt = randomizer.uniform(.120, .280)
            await asyncio.sleep(rtt / 2 + 512 * 8 / 512000)
            size = await read(*item)
            sent += 1
            total_bytes += size
            async with uplink:
                available_at = max(time.perf_counter(), available_at) + (size + 256) * 8 / 7_000_000
                queue_delay = available_at - time.perf_counter()
            await asyncio.sleep(rtt / 2 + max(0, queue_delay))
            if index not in lost or attempt:
                rates["teacher" if item[1] is None else "student"].append(elapsed_ms(start))
                return
            await asyncio.sleep(randomizer.uniform(.08, .20))

    batch = pupils + hosts
    for index in range(4):
        await asyncio.gather(*(weak(item, index * len(batch) + i) for i, item in enumerate(batch)))
    require(sent == len(batch) * 4 + len(lost), "Retry mismatch")
    output["weak"] = {
        "simulation": "ASGI retries, 120–280ms RTT, 512kbps/client up, 7Mbps shared down",
        "seed": NETWORK_SEED, "lost_replies": len(lost), "sent": sent, "payload_bytes": total_bytes,
        **{key: quantiles(values) for key, values in rates.items()},
    }

    async def denied(token, room, expected):
        await call(token, room["context"], expected=(expected,))

    await asyncio.gather(*(denied(token, room, 403) for room, token, _ in pupils))
    await asyncio.gather(*(denied(rooms[(i + 1) % ROOMS]["host"], room, 403)
                           for i, room in enumerate(rooms[:ROOMS])))
    await denied("no-account", rooms[0], 401)
    await call(rooms[0]["host"], rooms[0]["context"].replace("version=1", "version=2"), expected=(409,))
    output["rejected"] = {"student": len(pupils), "wrong_host": ROOMS, "bad_token": 1, "stale_frame": 1}

    # Freeze only the rate-bucket second for the duration of one burst.
    burst = rooms[-1]
    with patch.object(auth, "now", return_value=auth.now()):
        replies = await asyncio.gather(*(call(burst["host"], burst["context"], expected=(200, 429))
                                         for _ in range(40)))
    accepted = sum(r.status_code == 200 for r in replies)
    require(accepted == 24 and all(1 <= int(r.headers["Retry-After"]) <= 60
                                  for r in replies if r.status_code == 429), "Rate limit race")
    await read(*hosts[1])
    output["rate_limit"] = {"accepted": accepted, "rejected": 40 - accepted, "other_teacher_ok": True}
    require(ledger(db) == counters, "Read changed a classroom ledger")
    output["unchanged_ledger"] = counters

    # A stale retry after an instructor/device loses authority must never
    # restore material access from the prior source_version.
    with db() as c:
        c.execute("UPDATE ce_devices SET revoked=? WHERE device_id=?", (auth.now(), rooms[0]["device"]))
        c.execute("""INSERT INTO assignments(id,class_offering_id,exam_paper_id,availability_mode,status,
                     assessment_kind,due_at) VALUES(1,?,'fixture','countdown','published','final','2099-12-20')""",
                  (rooms[1]["offering"],))
    await denied(rooms[0]["host"], rooms[0], 401)
    await denied(rooms[1]["host"], rooms[1], 403)
    await read(*hosts[2])
    output["rejected"].update(revoked=1, exam=1)
    require(ledger(db) == counters, "Rejected attempts changed a classroom ledger")
    return output


def exercise(owned, scenario=run):
    from psycopg import connect
    from psycopg_pool import ConnectionPool

    options = dict(host="127.0.0.1", hostaddr="127.0.0.1", port=owned.port, dbname="postgres",
                   user="rehearsal_admin", connect_timeout=4, sslmode="disable")
    with connect(**options) as raw:
        version = check_connection(raw, owned)

    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from classroom_app import config
    from classroom_app.db.postgres import LanSharePostgresConnection, sqlite_compatible_dict_row
    from classroom_app.routers import classecho
    from classroom_app.services import classecho_identity as auth

    require(config.DB_ENGINE == "postgres" and config.DATABASE_URL == os.environ["DATABASE_URL"],
            "Unexpected configured database")

    def verify(raw):
        check_connection(raw, owned)
        raw.execute("SET statement_timeout='10s'")
        raw.execute("SET lock_timeout='5s'")
        raw.commit()

    app = FastAPI()
    app.include_router(classecho.router)

    async def exercise_asgi():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1",
                               trust_env=False) as client:
            return await scenario(client, db, rooms)

    with ConnectionPool(kwargs={**options, "row_factory": sqlite_compatible_dict_row},
                        min_size=POOL, max_size=POOL, configure=verify) as pool:
        pool.wait()

        def db():
            return LanSharePostgresConnection(pool.getconn(), pool=pool)

        with patch.object(auth, "get_db_connection", db):
            with db() as c:
                rooms = fixtures(c)
            result = asyncio.run(exercise_asgi())
        result["pool_stats"] = pool.get_stats()
    result.update(postgres=version, verified_loopback=True, business_data_used=False, transport="ASGI")
    return result


def main():
    guard_dotenv_loading()
    _network_guard()
    output = report_path(".codex-temp/evidence/ce-assistant-pg")
    with tempfile.TemporaryDirectory(dir=scratch_root(), prefix="ce-r1b-") as root:
        isolate_sqlite_environment(Path(root))
        for key in list(os.environ):
            if key.startswith("CLASSECHO_"):
                os.environ.pop(key)
        with OwnedPostgresRuntime(output, prefix="ce-r1b-") as owned:
            print("Evidence", owned.target, flush=True)
            owned.start()
            os.environ.update(
                DB_ENGINE="postgres", SECRET_KEY="synthetic-r1b", POSTGRES_BACKEND_READY="true",
                DATABASE_URL=f"postgresql://rehearsal_admin@127.0.0.1:{owned.port}/postgres",
                POSTGRES_POOL_ENABLED="false", CLASSECHO_ENABLED="1", CLASSECHO_ASSISTANT="1",
                CLASSECHO_COMPACT="1",
            )
            result = exercise(owned)
            owned.write_evidence_json("result.json", result)
    require(owned.cleanup_result["status"] == "removed", "Cleanup failed")
    print("Verified", result["weak"], "cleanup=removed")


if __name__ == "__main__":
    main()
