"""Offline native integration suites and a ClassEcho-only upgrade/restore rehearsal."""
import argparse
import ast
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path

from _paths import REPO, report_path, scratch_root
from tools.isolated_environment import guard_dotenv_loading, isolate_sqlite_environment
from tools.native_postgres_temp import OwnedPostgresRuntime
from tools.capacity_poll_postgres_probe import _network_guard

BASE = "db0eba732d3360da05ae7fb76dc92bf1bec09192"
SUITES = (
    "test_agent_authority_postgres.AgentAuthorityPostgresTests",
    "test_agent_download_authority_postgres",
    "test_agent_exam_postgres",
    "test_agent_signature_confirmation_postgres",
    "test_agent_child_admission_postgres.AgentChildAdmissionPostgresTests",
    "test_behavior_inbox_intake_postgres.BehaviorIntakePostgresTests",
    "test_behavior_inbox_health_postgres.BehaviorInboxHealthPostgresTests",
    "test_behavior_inbox_selection_postgres.BehaviorInboxSelectionPostgresTests",
    "test_login_attendance_appeal_postgres.AttendanceAppealPostgresTests",
    "test_submission_write_guard.NativePostgresSubmissionMutationGuardTests",
)


def old(c):
    src = subprocess.check_output(["git","show",BASE+":classroom_app/db/schema_classecho.py"], cwd=REPO)
    stmts = ast.literal_eval(next(n.iter for n in ast.walk(ast.parse(src)) if isinstance(n, ast.For)))
    for sql in stmts:
        assert sql.lstrip().startswith(("CREATE TABLE", "CREATE INDEX", "CREATE UNIQUE INDEX"))
        c.execute(sql)
    c.execute("INSERT INTO ce_limits VALUES ('legacy',7,123)")
    c.execute("""INSERT INTO ce_runs(run_id,offering,lesson,teacher,host,created,expires,status,epoch,
                 version,policy,policy_until,cursor_no,create_key,starter)
                 VALUES ('fixture',1,2,3,'device',10,20,'ended',1,1,'[]',0,1,'k','host')""")


def verify(c):
    assert tuple(c.execute("SELECT attempts,until_ts FROM ce_limits WHERE bucket='legacy'").fetchone()) == (7,123)
    assert tuple(c.execute("SELECT lesson,status FROM ce_runs WHERE run_id='fixture'").fetchone()) == (2,"ended")
    for name in ("ce_resource_grants","ce_lesson_links","ce_handoffs","ce_shared_teacher_web"):
        assert c.execute("SELECT COUNT(*) FROM "+name).fetchone()[0] == 0


def browser_race(kwargs, out):
    """Independent workers replay one signed page step. Use only the owned ce_empty DB."""
    from unittest.mock import patch
    from uuid import uuid4
    from fastapi import HTTPException
    from psycopg import connect
    from classroom_app.db.postgres import LanSharePostgresConnection, sqlite_compatible_dict_row
    from classroom_app.db.schema_classecho import ensure_classecho_schema
    from classroom_app.services import classecho_browser as pages
    from tools.classecho_lab.phase_b_fixture import device

    @contextmanager
    def db():
        with connect(**kwargs, dbname="ce_empty", row_factory=sqlite_compatible_dict_row) as c:
            c.execute("SET LOCAL statement_timeout='8s'")
            yield LanSharePostgresConnection(c)

    with db() as c:
        ensure_classecho_schema(c)
        c.execute("CREATE TABLE teachers(id INTEGER PRIMARY KEY,name TEXT,email TEXT,hashed_password TEXT,is_active INTEGER)")
        c.execute("INSERT INTO teachers VALUES(1,'lab','t@example.invalid','fixture',1)")
        token = device(c, public=True)["token"]
    question = pages.PageQuestion(chain=uuid4().hex, question="合成问题", page="https://example.org/", visible="合成资料")
    with patch.object(pages.auth, "get_db_connection", db), patch.dict(
            os.environ, CLASSECHO_ASSISTANT="1", CLASSECHO_BROWSER_AI="1"):
        actor = pages._admit(None, token, question, reserve=True)
        plan = pages.Plan(action="source")
        expiry = pages.auth.now()+180
        question.ticket = str(expiry)+"."+pages._signature(question, actor, expiry, [], plan)
        question.steps.append(pages.Observation(plan=plan, result="合成记录"))

        def attempt(_):
            try:
                pages._admit(None, token, question, reserve=True)
                return 200
            except HTTPException as error:
                return error.status_code

        with ThreadPoolExecutor(12) as pool:
            results = list(pool.map(attempt, range(24)))
        assert sorted(results) == [200]+[409]*23, results
        with db() as c:
            c.execute("UPDATE ce_devices SET revoked=1")
        assert attempt(None)==401
    (out/"browser.json").write_text(json.dumps({"accepted":1,"replayed":23,"revoked":401}),encoding="utf8")


def run(pg, box, out, browser_only=False):
    from psycopg import connect
    from classroom_app.db.schema_classecho import ensure_classecho_schema as migrate
    from classroom_app.db.postgres import LanSharePostgresConnection
    kwargs = dict(host="127.0.0.1",port=pg.port,user="rehearsal_admin",connect_timeout=5)
    with connect(**kwargs,dbname="postgres",autocommit=True) as c:
        loc,host,port=c.execute("SELECT current_setting('data_directory'),current_setting('listen_addresses'),current_setting('port')").fetchone()
        assert Path(loc).resolve()==pg.cluster and host=="127.0.0.1" and int(port)==pg.port
        for db in ("lanshare_assessment_rehearsal","lanshare_miniapp_phase1","ce_upgrade","ce_restore","ce_empty"):
            c.execute("CREATE DATABASE "+db+" TEMPLATE template0")
    if browser_only:
        browser_race(kwargs, out)
        return races(pg, out, ("test_ai_search_quota_postgres.SearchQuotaPostgresTest",))

    def init(db):
        with connect(**kwargs,dbname=db) as c:
            c.execute("SET LOCAL lock_timeout='10s'")
            migrate(LanSharePostgresConnection(c))
    with connect(**kwargs,dbname="ce_upgrade") as c:
        old(c)
    # Abort between migration and commit. Pre-release readers must still work.
    with connect(**kwargs,dbname="ce_upgrade") as c:
        before = c.execute("SELECT count(*) FROM pg_tables WHERE schemaname='public'").fetchone()
        migrate(LanSharePostgresConnection(c))
        c.rollback()
        assert c.execute("SELECT count(*) FROM pg_tables WHERE schemaname='public'").fetchone()==before
        assert c.execute("SELECT lesson FROM ce_runs WHERE run_id='fixture'").fetchone()[0]==2
    tables=[]
    for db in ("ce_empty","ce_upgrade"):
        with ThreadPoolExecutor(6) as pool:
            list(pool.map(init,[db]*6))
        with connect(**kwargs,dbname=db) as c:
            tables.append(c.execute("""SELECT tablename,indexname,indexdef FROM pg_indexes
                WHERE schemaname='public' ORDER BY 1,2""").fetchall())
            if db=="ce_upgrade":
                verify(c)
    assert tables[0] == tables[1] and tables[0]
    with closing(sqlite3.connect(box/"old.db")) as c:
        old(c)
        migrate(c)
        migrate(c)
        verify(c)
        assert c.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
        sqlite_indexes={row[0] for row in c.execute("SELECT name FROM sqlite_master WHERE type='index' AND sql IS NOT NULL")}
        assert sqlite_indexes == {row[1] for row in tables[0] if 'UNIQUE INDEX' not in row[2] or row[1] in sqlite_indexes}

    archive=out/"synthetic.dump"
    flags=["-h","127.0.0.1","-p",str(pg.port),"-U","rehearsal_admin","-w"]
    subprocess.run([pg.pg_ctl.with_name("pg_dump.exe"),*flags,"-Fc","-d","ce_upgrade","-f",archive],check=True)
    tic=time.monotonic()
    subprocess.run([pg.pg_ctl.with_name("pg_restore.exe"),*flags,"--single-transaction","-d","ce_restore",archive],check=True)
    with connect(**kwargs,dbname="ce_restore") as c:
        verify(c)
        assert tables[0]==c.execute("SELECT tablename,indexname,indexdef FROM pg_indexes WHERE schemaname='public' ORDER BY 1,2").fetchall()
    data=dict(base=BASE, indexes=len(tables[0]), parallel=6, aborted=True, sqlite=True, restored=True,
              restore_ms=round(1000*(time.monotonic()-tic)), sha256=hashlib.sha256(archive.read_bytes()).hexdigest())
    (out/"schema.json").write_text(json.dumps(data,indent=2))
    races(pg, out, SUITES)


def races(pg, out, suites):
    os.environ.update(ASSESSMENT_REHEARSAL_TEST_CLUSTER=str(pg.cluster), ASSESSMENT_REHEARSAL_TEST_PORT=str(pg.port),
        MP_PHASE1_POSTGRES_TEACHER_DSN=f"postgresql://rehearsal_admin@127.0.0.1:{pg.port}/lanshare_miniapp_phase1")
    sys.path.insert(1,str(REPO/'tests'))
    results={}
    with (out/"races.log").open("w",encoding="utf8") as log:
        for suite in suites:
            result=unittest.TextTestRunner(stream=log,verbosity=2).run(
                unittest.defaultTestLoader.loadTestsFromName("tests."+suite))
            results[suite]=dict(tests=result.testsRun,failed=len(result.failures),errors=len(result.errors),skipped=len(result.skipped))
            (out/"races.json").write_text(json.dumps(results,indent=2))
    print(results)
    assert all(not (r["failed"] or r["errors"] or r["skipped"]) for r in results.values())


if __name__ == "__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    p.add_argument("--browser-only", action="store_true")
    args=p.parse_args()
    out=report_path(args.out)
    out.mkdir(parents=True,exist_ok=False)
    guard_dotenv_loading()
    _network_guard()
    with tempfile.TemporaryDirectory(dir=scratch_root(), prefix="rehearse-") as td:
        box=Path(td).resolve()
        os.environ.update(TMP=str(box),TEMP=str(box),TMPDIR=str(box))
        tempfile.tempdir=str(box)
        isolate_sqlite_environment(box)
        with OwnedPostgresRuntime(out,prefix="m6-") as pg:
            pg.start()
            run(pg,box,out,args.browser_only)
