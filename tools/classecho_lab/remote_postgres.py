"""Two separate server processes, one disposable loopback cluster. No web or device secret in evidence."""

import multiprocessing as mp
import os
import secrets
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import assistant_postgres as lab


def host_process(port, cluster, pipe):
    lab.guard_dotenv_loading()
    lab._network_guard()
    from psycopg import connect

    from classroom_app.db.postgres import (
        LanSharePostgresConnection,
        sqlite_compatible_dict_row,
    )
    from classroom_app.services import classecho_identity as auth
    from classroom_app.services import classecho_remote as remote

    def db():
        raw = connect(
            host="127.0.0.1",
            port=port,
            dbname="postgres",
            user="rehearsal_admin",
            connect_timeout=4,
            sslmode="disable",
            row_factory=sqlite_compatible_dict_row,
        )
        lab.check_connection(raw, SimpleNamespace(port=port, cluster=cluster))
        return LanSharePostgresConnection(raw)

    with patch.object(auth, "get_db_connection", db):
        rid, hello = pipe.recv()
        link = remote.Link(rid, hello)
        try:
            while True:
                msg = pipe.recv()
                if not msg:
                    break
                pipe.send(link.exchange(msg))
        finally:
            link.leave()
            pipe.close()


def verify_restored(owned):
    """Restore only a synthetic snapshot inside this process-owned temporary cluster."""
    import subprocess
    from psycopg import connect
    from classroom_app.db.postgres import LanSharePostgresConnection, sqlite_compatible_dict_row
    from classroom_app.services.classecho_recovery import revoke_restored_grants

    options=dict(host="127.0.0.1",hostaddr="127.0.0.1",port=owned.port,user="rehearsal_admin",
                 connect_timeout=4,sslmode="disable",row_factory=sqlite_compatible_dict_row)
    with connect(dbname="postgres",autocommit=True,**options) as admin:
        lab.check_connection(admin,owned)
        admin.execute("CREATE DATABASE ce_restored")
    addr=["-h","127.0.0.1","-p",str(owned.port),"-U","rehearsal_admin","-w"]
    archive=owned.target/"classroom-synthetic.dump"
    env={k:v for k,v in os.environ.items() if not k.upper().startswith("PG")}
    subprocess.run([owned.pg_ctl.with_name("pg_dump.exe"),*addr,"-Fc","-d","postgres","-f",archive],env=env,check=True,timeout=45)
    subprocess.run([owned.pg_ctl.with_name("pg_restore.exe"),*addr,"--single-transaction","-d","ce_restored",archive],env=env,check=True,timeout=45)
    with connect(dbname="ce_restored",**options) as raw:
        state=raw.execute("SELECT current_setting('data_directory'),current_database(),inet_server_port()").fetchone()
        assert Path(state[0]).resolve()==owned.cluster and state[1]=="ce_restored" and state[2]==owned.port
        c=LanSharePostgresConnection(raw)
        assert c.execute("SELECT COUNT(*) FROM ce_remote_pairs WHERE state='active'").fetchone()[0]==1
        before=c.execute("SELECT COUNT(*) FROM ce_remote_commands").fetchone()[0]
        counts=revoke_restored_grants(c)
        assert counts["pairs"]==1 and counts["devices"] and counts["shared_web"]==1
        assert revoke_restored_grants(c)["pairs"]==0
        assert not c.execute("SELECT 1 FROM ce_remote_pairs WHERE state<>'revoked' OR proof IS NOT NULL OR slot<>''").fetchone()
        assert c.execute("SELECT COUNT(*) FROM ce_remote_commands").fetchone()[0]==before
        assert c.execute("SELECT 1 FROM user_sessions WHERE session_user_key='teacher:100'").fetchone()
        assert not c.execute("SELECT 1 FROM user_sessions WHERE session_user_key='teacher:101'").fetchone()
        return counts


async def trial(owned, client, db, rooms):
    from starlette.requests import Request

    from classroom_app.db.schema_classecho import ensure_classecho_schema
    from classroom_app.services import classecho_remote as remote
    from tools.classecho_lab.companion.fixture import web

    with db() as c:
        ensure_classecho_schema(c)
        ensure_classecho_schema(c)
        cookie = web(c, 100)
    room = rooms[0]
    h = lab.headers(room["host"])
    result = await client.post(
        lab.BASE + "classroom-runs",
        headers=h,
        json=lab.command(offering=room["offering"], lesson=room["lesson"]),
    )
    rid = result.json()["run_id"]
    frame = {"epoch": 1, "version": 1}
    path = lab.BASE + "runs/" + rid + "/remote/pairs"
    response = await client.post(path, headers=h, json=frame)
    assert response.status_code == 200, response.text[:90]
    pair = response.json()
    web_headers = {
        "origin": "http://127.0.0.1",
        "x-classecho-intent": "remote-v1",
        "cookie": "access_token=" + cookie,
    }
    response = await client.post(lab.BASE + "remote/claim", headers=web_headers, json={"code": pair["code"]})
    assert response.status_code == 200, response.text[:90]
    claimed = response.json()
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "scheme": "http",
            "path": "/",
            "query_string": b"",
            "headers": [(k.encode(), v.encode()) for k, v in dict(web_headers, host="127.0.0.1").items()],
        }
    )
    phone = remote.Link(rid, claimed, request)
    tick = {"op": "sync"}
    pids = []
    ctx = mp.get_context("spawn")
    for run in range(2):
        pipe, other = ctx.Pipe()
        child = ctx.Process(target=host_process, args=(owned.port, owned.cluster, other))
        child.start()
        pids.append(child.pid)
        other.close()

        def host(msg=tick, pipe=pipe):
            pipe.send({"private": True, **msg})
            assert pipe.poll(15)
            return pipe.recv()

        try:
            pipe.send((rid, {"pair": pair["pair"], "token": room["host"]}))
            hello = host()
            if not run:
                assert phone.exchange(tick)["state"] == "claimed"
                assert host()["check"] == claimed["check"]
                r = await client.post(
                    path + "/" + pair["pair"] + "/confirm",
                    json=dict(frame, check=claimed["check"]),
                    headers=h,
                )
                assert r.status_code == 200
                assert phone.exchange(tick)["online"] and host()["online"]
                key = secrets.token_hex(16)
                start = time.perf_counter()
                assert phone.exchange({"op": "timer", "seq": 1, "id": key, "value": ""})["progress"] == "sent"
                assert host()["dispatch"]
                interrupt = secrets.token_hex(16)
                assert phone.exchange({"op": "interrupt", "id": interrupt})["interrupt"] == interrupt
                assert host()["interrupt"] == interrupt
                host({"op": "sync", "private": False, "stopped": interrupt})
                verified = phone.exchange(tick)
                assert verified["stopped"] == interrupt and not verified["private"] and not verified["draw"]
                assert phone.exchange(
                    {"op": "ask", "value": "question", "seq": 2, "id": secrets.token_hex(16)}
                )["denied"]
                assert not host().get("dispatch")
                host({"op": "ack", "state": "done", "id": key})
                assert phone.exchange(tick)["progress"] == "done"
                ms = round((time.perf_counter() - start) * 1000, 1)
                assert (
                    phone.exchange({"op": "stop", "seq": 2, "id": secrets.token_hex(16), "value": ""})[
                        "progress"
                    ]
                    == "sent"
                )
            else:
                assert not hello.get("dispatch") and hello["progress"] == "unknown"
                assert not host().get("dispatch")
        finally:
            if child.is_alive():
                try:
                    pipe.send(None)
                except OSError:
                    pass
            pipe.close()
            child.join(10)
            if child.is_alive():
                child.terminate()
                child.join()
            assert child.exitcode == 0
    phone.leave()
    with db() as c:
        web(c,101)
        sid=c.execute("SELECT session_id FROM user_sessions WHERE session_user_key='teacher:101'").fetchone()[0]
        remote.auth.mark_shared_web(c,dict(public_device=1,role="teacher",actor=101),remote.auth.digest(sid))
    restored=verify_restored(owned)
    with db() as c:
        c.execute("SET LOCAL enable_seqscan=off")
        plans = {}
        for name, sql, args in [
            ("mode", "SELECT private_mode FROM ce_remote_controls WHERE pair_id=?", (pair["pair"],)),
            ("poll", "SELECT revision FROM ce_remote_pairs WHERE pair_id=?", (pair["pair"],)),
            ("room", "SELECT pair_id FROM ce_remote_pairs WHERE run_id=? AND state='active'", (rid,)),
            (
                "receipt",
                "SELECT state FROM ce_remote_commands WHERE pair_id=? AND sequence=1",
                (pair["pair"],),
            ),
            (
                "ttl",
                "SELECT pair_id FROM ce_remote_pairs WHERE purge<=? ORDER BY purge LIMIT 100",
                (remote.auth.now(),),
            ),
        ]:
            plan = [row[0] for row in c.execute("EXPLAIN " + sql, args).fetchall()]
            assert "Index" in str(plan)
            plans[name] = plan
        remote.sweep(c, remote.auth.now() + 200000)
        assert not c.execute("SELECT 1 FROM ce_remote_pairs").fetchone()
    return {
        "restore":restored,
        "phone_pid": os.getpid(),
        "host_pids": pids,
        "command_ms": ms,
        "duplicate_dispatch": False,
        "old_link_replayed": False,
        "plans": plans,
        "retention": True,
    }


def main():
    lab.guard_dotenv_loading()
    lab._network_guard()
    with tempfile.TemporaryDirectory(dir=lab.scratch_root(), prefix="ce-phone-") as root:
        lab.isolate_sqlite_environment(Path(root))
        for name in list(os.environ):
            if name.startswith("CLASSECHO_"):
                os.environ.pop(name)
        with lab.OwnedPostgresRuntime(
            lab.report_path(".codex-temp/evidence/ce-phone-pg"), prefix="ce-phone-"
        ) as owned:
            owned.start()
            os.environ.update(
                DB_ENGINE="postgres",
                SECRET_KEY="synthetic-lesson",
                POSTGRES_BACKEND_READY="true",
                DATABASE_URL=f"postgresql://rehearsal_admin@127.0.0.1:{owned.port}/postgres",
                POSTGRES_POOL_ENABLED="false",
                CLASSECHO_ENABLED="1",
                CLASSECHO_ASSISTANT="1",
                CLASSECHO_COMPACT="1",
                CLASSECHO_ASSISTANT_LESSON_OFFERINGS="200,201,202,203,204",
                CLASSECHO_TEACHER_REMOTE="1",
            )
            result = lab.exercise(owned, lambda client, db, rooms: trial(owned, client, db, rooms))
            owned.write_evidence_json("result.json", result)
            print(owned.target, result)
    assert owned.cleanup_result["status"] == "removed"


if __name__ == "__main__":
    main()
