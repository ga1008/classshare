"""Build the real classroom page in an isolated root. All requests stay in this process or on loopback."""
import argparse
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent))
from _paths import REPO, report_path, scratch_root
from tools.isolated_environment import guard_dotenv_loading, isolate_sqlite_environment
from tools.capacity_poll_postgres_probe import _network_guard


def build(root, out):
    for name in ("package.json","tsconfig.json","vite.config.ts","postcss.config.js","tailwind.config.js",
                 "tools/build_static_assets.mjs","tools/ui/native_lq_print.mjs","tools/ui/measure_lq_entry.mjs","static/google_css.css",
                 "static/img/life_tips/manifest.json"):
        (root/name).parent.mkdir(exist_ok=True,parents=True)
        shutil.copyfile(REPO/name,root/name)
    for name in ("frontend/src","static/js","static/css","static/fonts","static/vendor","templates","classroom_app"):
        shutil.copytree(REPO/name, root/name, ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    with (out/"build.log").open("w", encoding="utf8") as log:
        subprocess.run(["npm.cmd","run","build"],cwd=root,stdout=log,stderr=subprocess.STDOUT,check=True)
    with (out/"lq-size.log").open("w", encoding="utf8") as log:
        subprocess.run(["npm.cmd","run","check:lq-size"],cwd=root,stdout=log,stderr=subprocess.STDOUT,check=True)
    shutil.copyfile(root/"static/assets/manifest.json",out/"manifest.json")


def serve(root,out):
    guard_dotenv_loading()
    isolate_sqlite_environment(root)
    _network_guard()
    sys.path.insert(0,str(root))
    os.environ.update(CLASSECHO_EDGE_EXTENSION_ID="d"*32, CLASSECHO_CHROME_EXTENSION_ID="e"*32)
    os.environ.update(CLASSECHO_ENABLED="1",CLASSECHO_COMPANION_READ="1",CLASSECHO_COMPANION_ACTIONS="1",CLASSECHO_LEARNING="1",CLASSECHO_EVIDENCE="1",
                      SECRET_KEY="test-only-synthetic",LANSHARE_VITE_DEV_SERVER="")
    import uvicorn
    from classroom_app import config, database
    assert config.DB_ENGINE=="sqlite" and Path(config.DB_PATH).resolve().is_relative_to(root)
    assert Path(config.__file__).resolve().is_relative_to(root)
    from classroom_app.app import app
    from classroom_app.routers.ui_parts import classroom
    from classroom_app.services.behavior_tracking_service import stop_behavior_write_pipeline
    from tools.classecho_lab.phase_b_fixture import seed_activity
    from tools.classecho_lab.companion.fixture import web
    database.init_database()
    with database.get_db_connection() as c:
        seed_activity(c,"fixture")
        cookies=[web(c,101),web(c,501,"student")]

    def test_link():
        from uuid import uuid4
        from classroom_app.schemas import classecho as m
        from classroom_app.services import classecho_identity as auth, classecho_learning as learning, classecho_runs as runs
        from tools.classecho_lab.phase_b_fixture import device
        with database.get_db_connection() as c:
            teacher=device(c,"teacher",101)["token"]
            student=device(c,"student",501)["token"]
            room=runs.create(c,auth.bearer(c,teacher),m.Create(command_id=uuid4().hex,offering=410,lesson=510,deadline=auth.now()+80))
            rid=room["run_id"]
            runs.execute(c,auth.bearer(c,student),rid,"join",m.Command(command_id=uuid4().hex,epoch=1,version=1,deadline=auth.now()+80))
        learning.remind(teacher,rid,m.LessonReminder(epoch=1,version=1,kind="discussion",request_id=uuid4().hex))
        with database.get_db_connection() as c:
            candidate=learning.invitations(c,auth.bearer(c,student),runs.row(c,rid))[0]
        return learning.visit(student,rid,m.LessonVisit(kind="discussion",ref=candidate["ref"],epoch=1,version=1))

    async def upstream(scope,receive,send):
        if scope["path"]=="/lab-invitation" and scope["method"]=="POST":
            from starlette.responses import JSONResponse
            from starlette.concurrency import run_in_threadpool
            return await JSONResponse(await run_in_threadpool(test_link))(scope,receive,send)
        headers=dict(scope["headers"])
        index=int(headers.pop(b"x-lab-user",b"0"))
        headers[b"host"]=b"guardianangel.net.cn"
        headers[b"cookie"]=("access_token="+cookies[index]).encode()
        await app(dict(scope,scheme="https",headers=list(headers.items())),receive,send)

    with socket.socket() as sock, patch.object(classroom,"maybe_enqueue_teacher_daily_checkin_sync",return_value=None):
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
        server=uvicorn.Server(uvicorn.Config(upstream,host="127.0.0.1",lifespan="off",access_log=False,
                                            log_level="error",ws="none",proxy_headers=False))
        thread=threading.Thread(target=server.run,kwargs={"sockets":[sock]})
        thread.start()
        try:
            for _ in range(200):
                if server.started:break
                time.sleep(.025)
            assert server.started
            subprocess.run(["node",HERE/"page.cjs",out,str(port)],cwd=REPO,timeout=100,check=True)
        finally:
            server.should_exit=True
            thread.join()
            stop_behavior_write_pipeline()


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    out=report_path(p.parse_args().out)
    out.mkdir(parents=True,exist_ok=False)
    with tempfile.TemporaryDirectory(dir=scratch_root(),prefix="page-") as tmp:
        build(Path(tmp),out)
        serve(Path(tmp),out)
