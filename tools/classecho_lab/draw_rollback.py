"""Restart and cross-version acceptance on one synthetic PostgreSQL. Uses a pinned old tree, never switches the workspace."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from assistant_postgres import (
    OwnedPostgresRuntime, _network_guard, check_connection, guard_dotenv_loading,
    isolate_sqlite_environment, report_path, require, scratch_root,
)

BASE = "db0eba732d3360da05ae7fb76dc92bf1bec09192"
PROBE = """
import sys, os
from uuid import uuid4
from tools.isolated_environment import guard_dotenv_loading
guard_dotenv_loading()
from tools.capacity_poll_postgres_probe import _network_guard
_network_guard()
from classroom_app import config
from classroom_app.services import classecho_identity as auth, classecho_runs as runs
from classroom_app.schemas.classecho import Create,Command
from classroom_app.db.schema_classecho import ensure_classecho_schema
from tools.classecho_lab.phase_b_fixture import seed, device

step=sys.argv[1]
assert config.DATABASE_URL == os.environ["DATABASE_URL"] and config.DB_ENGINE == 'postgres'
def command():
    return dict(command_id=uuid4().hex,deadline=auth.now()+90)
with auth.transaction() as c:
    if step=="old":
        seed(c,"synthetic-only")
        c.execute("ALTER TABLE assignments ADD COLUMN starts_at TEXT, ADD COLUMN auto_close INTEGER, ADD COLUMN late_submission_enabled INTEGER, ADD COLUMN late_submission_until TEXT")
        who=device(c)
        guest=device(c,"student",1)
        rid=runs.create(c,auth.bearer(c,who["token"]),Create(**command(),offering=11,lesson=51))["run_id"]
        runs.execute(c,auth.bearer(c,guest["token"]),rid,"join",Command(**command(),epoch=1,version=1))
        c.execute("CREATE TABLE lab_keys(t TEXT,s TEXT,r TEXT)")
        c.execute("INSERT INTO lab_keys VALUES (?,?,?)",(who["token"],guest["token"],rid))
    ensure_classecho_schema(c)
    t,s,rid=c.execute("SELECT * FROM lab_keys").fetchone().values()
    for token in (t,s):
        frame=runs.snapshot(c,auth.bearer(c,token),rid,0)
        assert frame["status"]=="live" and frame["run_id"]==rid
        assert "invite" not in frame and "question" not in frame
        assert bool(frame.get("draw_allowed"))==(step in ("upgrade", "restart"))
    if step=="back":
        assert c.execute("SELECT COUNT(*) FROM ce_draw_results WHERE confirmed=1").fetchone()[0]==1
        response=runs.execute(c,auth.bearer(c,t),rid,"end",Command(**command(),epoch=1,version=1))
        assert response["status"]=="ended"
if step in ("upgrade", "restart"):
    from classroom_app.services import classecho_draw as draw
    def act(op, **kw):
        return draw.execute(t, rid, dict(op=op, command_id=kw.pop("command_id", uuid4().hex),
                                        epoch=1, version=1, **kw))
    if step == "upgrade":
        opened = act("open", mode="oral")
        act("draw", round_id=opened["round_id"])
    else:
        # The original process did not deliver its reply to the teacher.
        with auth.transaction() as c:
            original = c.execute("SELECT command_id,round_id,result_id FROM ce_draw_results").fetchone()
        result = act("draw", command_id=original["command_id"], round_id=original["round_id"])["result"]
        assert result["result_id"] == original["result_id"] and result["answers"] == 0
        assert act("confirm", result_id=result["result_id"], revision=result["revision"])["result"]["answers"] == 1
        with auth.transaction() as c:
            for table in ("ce_draw_results", "ce_draw_deliveries"):
                assert c.execute("SELECT COUNT(*) FROM " + table).fetchone()[0] == 1
print("PASS",step)
"""


def main():
    from psycopg import connect
    guard_dotenv_loading()
    _network_guard()
    target = report_path(".codex-temp/evidence/ce-draw-rollback")
    with tempfile.TemporaryDirectory(dir=scratch_root(),prefix="ce-roll-") as temp:
        root = Path(temp)
        old = root / "prior"
        old.mkdir()
        isolate_sqlite_environment(root)
        with subprocess.Popen(["git","archive",BASE,"classroom_app","tools"], stdout=subprocess.PIPE) as arc:
            subprocess.run(["tar","-xf","-","-C",str(old)],stdin=arc.stdout,check=True)
            require(arc.wait() == 0, "Unable to extract rollback source")
        with OwnedPostgresRuntime(target, prefix="ce-rollback-") as pg:
            print("Evidence",pg.target,flush=True)
            pg.start()
            with connect(host="127.0.0.1", port=pg.port, user="rehearsal_admin", dbname="postgres",
                         sslmode="disable",connect_timeout=4) as con:
                check_connection(con,pg)
            env = {k:v for k,v in os.environ.items() if not k.startswith(("CLASSECHO_","PYTHONPATH"))}
            env.pop("PYTHONOPTIMIZE", None)
            env.update(DB_ENGINE="postgres", POSTGRES_BACKEND_READY="true",POSTGRES_POOL_ENABLED="false",
                       DATABASE_URL=f"postgresql://rehearsal_admin@127.0.0.1:{pg.port}/postgres",
                       CLASSECHO_ENABLED="1", SECRET_KEY="temporary-synthetic-rollback")
            for step,work in (("old",old), ("upgrade",Path.cwd()), ("restart",Path.cwd()), ("back",old)):
                flag="1" if step in ("upgrade", "restart") else "0"
                subprocess.run([sys.executable,"-B","-c",PROBE,step],cwd=work,
                               env=dict(env,CLASSECHO_ASSISTANT=flag,CLASSECHO_DRAW=flag),check=True,timeout=50)
            pg.write_evidence_json("result.json",dict(old_commit=BASE, upgraded=True, replayed_after_restart=True, restored=True, confirmed=1,
                                    business_data_used=False, old_can_end_existing_room=True))
    require(pg.cleanup_result["status"]=="removed","Cleanup incomplete")
    print("PASS rollback and cleanup")


if __name__=="__main__":
    main()
