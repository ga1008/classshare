"""Build the real classroom page in an isolated root. All requests stay in this process or on loopback."""
import argparse
import json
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


def quiz_view(root,out,session):
    import importlib.util
    ce=Path("E:/Projects/ClassEcho")
    spec=importlib.util.spec_from_file_location("ce_builder",REPO/"tools/classecho_chromium/build.py")
    builder=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    box=root/"quiz-probe"
    box.mkdir()
    builder.compile_app(ce,box,box,True,browser_trial=True)
    (box/"session.json").write_text(json.dumps(dict(session,access="local-only")),encoding="utf8")
    private=box/"private.exe"
    subprocess.run([builder.FW/"csc.exe","/nologo","/platform:x64",f"/out:{private}",ce/"tests/PrivateDesktop.cs"],check=True)
    installed=Path(os.environ["LOCALAPPDATA"])/"Programs/ClassEchoStudy/current"
    try:
        subprocess.run([private,box/"ClassEcho.exe"],cwd=box,timeout=175,creationflags=subprocess.CREATE_NO_WINDOW,check=True,
            env=dict(os.environ,CE_QUIZ_TEST="1",TEMP=str(box),TMP=str(box),CE_TRIAL_BASE=str(installed),
                WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS='--disable-background-networking --no-proxy-server --host-resolver-rules="MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"'))
    finally:
        for path in [*box.glob("*.png"),box/"trial.log"]:
            if path.is_file():shutil.copyfile(path,out/path.name)
        # The fixed WebView2 runtime flushes its profile after the WPF window exits.
        time.sleep(1)
        for attempt in range(120):
            try:
                shutil.rmtree(box/"station")
                break
            except FileNotFoundError:break
            except OSError as error:
                if attempt==119 or getattr(error,"winerror",None) not in (5,32,145):raise
                time.sleep(.15)
    print("PASS private WebView2, native draft, edited question, publish, answer and change")


def serve(root,out,surface_only=False,quiz_only=False,webview=False,phone=False):
    guard_dotenv_loading()
    isolate_sqlite_environment(root)
    _network_guard()
    sys.path.insert(0,str(root))
    os.environ.update(CLASSECHO_EDGE_EXTENSION_ID="d"*32, CLASSECHO_CHROME_EXTENSION_ID="e"*32)
    os.environ.update(CLASSECHO_ENABLED="1",CLASSECHO_ASSISTANT_LESSON_OFFERINGS="410",CLASSECHO_CLASSROOM_SURFACE="1",CLASSECHO_ASSISTANT="1",CLASSECHO_COMPANION_READ="1",CLASSECHO_COMPANION_ACTIONS="1",CLASSECHO_LEARNING="1",CLASSECHO_EVIDENCE="1",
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
        from classroom_app.dependencies import get_password_hash
        seed_activity(c,get_password_hash("Lab-only-credential-93"))
        c.execute("UPDATE teachers SET hashed_password=? WHERE id=101",(get_password_hash("Lab-only-credential-93"),))
        cookies=[web(c,101),web(c,501,"student")]
        if webview:
            from classroom_app import dependencies as dep
            from classroom_app.services import classecho_identity as auth
            token=dep.decode_token_payload(cookies[0])
            token["session_user_key"]=dep.classroom_session_key(101)
            c.execute("UPDATE user_sessions SET session_user_key=? WHERE session_id=?",(token["session_user_key"],token["session_id"]))
            auth.mark_shared_web(c,dict(role="teacher",public_device=True,actor=101),auth.digest(token["session_id"]))
            cookies[0]=dep.jwt.encode(token,dep.SECRET_KEY,algorithm=dep.ALGORITHM)

    if phone:
        os.environ.update(CLASSECHO_TEACHER_REMOTE="1",CLASSECHO_DRAW="1",CLASSECHO_TEACHER_NEAR_MIC="1", CLASSECHO_NEAR_HOSTS="lab.invalid")
    if quiz_only:
        os.environ.update(CLASSECHO_TEACHER_REMOTE="1",CLASSECHO_QUIZ_DRAFTS="1", CLASSECHO_LESSON_REVIEW="1",
                          CLASSECHO_QUIZ_GENERATION="1",CLASSECHO_INSIGHTS="1")
        from classroom_app.services import classecho_quiz_jobs as quiz_jobs
        from classroom_app.services import ai_durable_job_service as durable, durable_process_job_worker as worker
        quiz_jobs.advertise()
    host = {}

    def test_link():
        from uuid import uuid4
        from classroom_app.schemas import classecho as m
        from classroom_app.services import classecho_identity as auth, classecho_learning as learning, classecho_runs as runs
        from tools.classecho_lab.phase_b_fixture import device
        with database.get_db_connection() as c:
            session=device(c,"teacher",101,public=webview)
            teacher=session["token"]
            student=device(c,"student",501)["token"]
            room=runs.create(c,auth.bearer(c,teacher),m.Create(command_id=uuid4().hex,offering=410,lesson=510,deadline=auth.now()+80))
            rid=room["run_id"]
            host.update(token=teacher, run_id=rid)
            runs.execute(c,auth.bearer(c,student),rid,"join",m.Command(command_id=uuid4().hex,epoch=1,version=1,deadline=auth.now()+80))
        if phone:return session
        if webview:
            from classroom_app.services import classecho_quiz
            classecho_quiz.submit(teacher,rid,m.QuizNew(command_id=uuid4().hex,epoch=1,version=1,reviewed=True,
                quiz=m.QuizContent(title="最长前缀匹配",prompt="从课声送来",options=["较短前缀","较长前缀"],correct=1)))
            return session
        learning.remind(teacher,rid,m.LessonReminder(epoch=1,version=1,kind="discussion",request_id=uuid4().hex))
        with database.get_db_connection() as c:
            candidate=learning.invitations(c,auth.bearer(c,student),runs.row(c,rid))[0]
        return learning.visit(student,rid,m.LessonVisit(kind="discussion",ref=candidate["ref"],epoch=1,version=1))

    student_view=False
    async def upstream(scope,receive,send):
        nonlocal student_view
        if phone:
            headers=dict(scope["headers"])
            if headers.pop(b"x-lab-detached",b"")!=b"1" and b"ce_phone=" not in headers.get(b"cookie",b""):
                headers[b"cookie"]=("access_token="+cookies[0]).encode()
            return await app(dict(scope,headers=list(headers.items())),receive,send)
        if scope["type"]=="websocket":
            # The unrelated discussion socket has no peers in this single-window HTTP fixture.
            await receive()
            await send({"type":"websocket.accept"})
            while (await receive())["type"]!="websocket.disconnect":
                pass
            return
        if quiz_only and scope["path"]=="/lab-end" and scope["method"]=="POST":
            from starlette.responses import JSONResponse
            from classroom_app.services import classecho_runs as runs
            with database.get_db_connection() as c:
                runs._transition(c,dict(c.execute("SELECT * FROM ce_runs WHERE run_id=?",(host["run_id"],)).fetchone()),"ended",status="ended")
            return await JSONResponse({"ended":True})(scope,receive,send)
        if webview and scope["path"]=="/":
            from starlette.responses import HTMLResponse
            return await HTMLResponse("<meta charset=utf-8><title>合成课堂</title>")(scope,receive,send)
        if quiz_only and scope["path"]=="/lab-generate" and scope["method"]=="POST":
            import httpx
            from starlette.responses import JSONResponse
            async def fake(*a, **kw):
                assert kw["priority"]=="P1"
                return httpx.Response(200, request=httpx.Request("POST","https://mock.invalid"),json={
                    "status":"success","response_json":dict(title="路由选择",prompt="优先匹配哪条路由？",
                    options=["前缀更短的","前缀更长的"],correct=1,quote="最长前缀匹配")})
            with patch.object(quiz_jobs,"ai_gateway_post",fake):
                job,=durable.claim_due_ai_jobs(task_types=(quiz_jobs.TASK,))
                await worker._execute(job)
                delivery,=durable.claim_result_ready_ai_jobs(task_types=(quiz_jobs.TASK,))
                await worker._finish_result_ready(delivery)
            return await JSONResponse({"applied":True})(scope,receive,send)
        if scope["path"]=="/lab-invitation" and scope["method"]=="POST":
            from starlette.responses import JSONResponse
            from starlette.concurrency import run_in_threadpool
            return await JSONResponse(await run_in_threadpool(test_link))(scope,receive,send)
        if scope["path"].startswith("/lab-host/") and scope["method"]=="POST":
            from starlette.requests import Request
            from starlette.responses import JSONResponse
            from starlette.concurrency import run_in_threadpool
            from classroom_app.schemas import classecho as model
            from classroom_app.services import classecho_surface as surface
            op=scope["path"].split("/")[-1]
            fn,schema={"prepare":(surface.prepare,model.SurfaceHello),
                       "redeem":(surface.redeem,model.SurfaceRedeem),
                       "return":(surface.request_return,model.SurfaceReturn)}[op]
            data=await Request(scope,receive).json()
            if op=="return":
                data.update(run_id=host["run_id"],epoch=1,version=1)
            result=await run_in_threadpool(fn,host["token"],schema(**data))
            if "quote" in result:
                assert result["quote"]["text"]=="路由按最长前缀匹配" and result["quote"]["page"]==4
            return await JSONResponse({"state":result["state"]})(scope,receive,send)
        headers=dict(scope["headers"])
        index=int(headers.pop(b"x-lab-user",b"0"))
        if webview:
            if b"lab_student=1" in scope.get("query_string",b""):student_view=True
            index=int(student_view)
            if headers.get(b"origin")==b"http://127.0.0.1:17436":
                headers[b"origin"]=b"https://guardianangel.net.cn"
            if headers.get(b"referer",b"").startswith(b"http://127.0.0.1:17436/"):
                headers[b"referer"]=b"https://guardianangel.net.cn/classroom/410"
        headers[b"host"]=b"guardianangel.net.cn"
        headers[b"cookie"]=("access_token="+cookies[index]).encode()
        routed=dict(scope,scheme="https",headers=list(headers.items()))
        if webview and scope["method"]=="POST" and scope["path"].endswith("/publish"):
            # Commit in the real router, then lose the response at the test proxy.
            from starlette.responses import JSONResponse
            async def intercept(message):
                if message["type"]=="http.response.start":
                    assert message["status"]==200
            await app(routed,receive,intercept)
            return await JSONResponse({"detail":"发布回执未送达"},status_code=503)(scope,receive,send)
        await app(routed,receive,send)

    with socket.socket() as sock, patch.object(classroom,"maybe_enqueue_teacher_daily_checkin_sync",return_value=None):
        sock.bind(("127.0.0.1",17436 if webview else 0))
        port=sock.getsockname()[1]
        server=uvicorn.Server(uvicorn.Config(upstream,host="127.0.0.1",lifespan="off",access_log=False,timeout_keep_alive=3 if webview else 120,timeout_graceful_shutdown=5,backlog=512,
                                            log_level="error",ws="websockets" if webview or phone else "none",proxy_headers=False))
        def run_service():
            if webview and os.name=="nt":
                import asyncio
                with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
                    runner.run(server.serve(sockets=[sock]))
            else:
                server.run(sockets=[sock])
        thread=threading.Thread(target=run_service)
        thread.start()
        try:
            for _ in range(200):
                if server.started:break
                time.sleep(.025)
            assert server.started
            if phone:
                test_link()
                subprocess.run(["node",HERE/"remote.cjs",out,str(port)],input=json.dumps(host),text=True,cwd=REPO,timeout=150,check=True)
                return
            if webview:
                quiz_view(root,out,test_link())
                return
            if quiz_only:
                test_link()
                subprocess.run(["node",HERE/"quiz.cjs",out,str(port)],cwd=REPO,timeout=220,check=True)
                return
            if surface_only:
                test_link()
            else:
                subprocess.run(["node",HERE/"page.cjs",out,str(port)],cwd=REPO,timeout=150,check=True)
            from classroom_app.services.classroom_interaction_service import create_activity
            with database.get_db_connection() as c:
                from classroom_app.services.material_search_schema import ensure_material_search_schema
                from classroom_app.services.material_text_extraction_service import EXTRACTOR_VERSION
                ensure_material_search_schema(c)
                c.execute("""INSERT INTO course_materials
                    (id,teacher_id,root_id,material_path,name,node_type,file_ext,file_hash,preview_type,updated_at)
                    VALUES (7700,101,7700,'路由.md','路由.md','file','.md','testhash','markdown','2026-12-19')""")
                c.execute("UPDATE class_offering_sessions SET learning_material_id=7700 WHERE id=510")
                c.execute("""INSERT INTO material_search_documents
                    (material_id,teacher_id,file_hash,source_updated_at,extractor_version)
                    VALUES (7700,101,'testhash','2026-12-19',?)""",(EXTRACTOR_VERSION,))
                # The only hit is beyond the initial window, in an unbroken line.
                passage = "环境准备。" * 112 + "路由按最长前缀匹配"
                c.execute("""INSERT INTO material_search_chunks(material_id,heading,page_number,locator_kind,text,text_lower)
                    VALUES (7700,'路由',4,'slide',?,?)""", (passage, passage.lower()))
                create_activity(c,410,{"id":101,"role":"teacher","name":"Lab"},{
                    "kind":"quiz","title":"线路检查","prompt":"已连接到本次合成课堂吗？",
                    "options":[{"label":"可以","is_correct":True},{"label":"需要帮助"}]})
            subprocess.run(["node",HERE/"surface.cjs",out,str(port)],cwd=REPO,timeout=360,check=True)
            results=json.loads((out/"surfaces.json").read_text(encoding="utf8"))
            passed={item["name"] for item in results if item["pass"] and item["studentAnswered"]}
            if not {"chromium","chrome","msedge","mobile"}.issubset(passed) or len(results)!=len(passed):
                raise RuntimeError("Incomplete browser matrix: "+str(sorted(passed)))
        finally:
            server.should_exit=True
            thread.join()
            stop_behavior_write_pipeline()


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    p.add_argument("--phone",action="store_true")
    p.add_argument("--quiz-only",action="store_true")
    p.add_argument("--quiz-webview",action="store_true")
    p.add_argument("--surface-only",action="store_true")
    args=p.parse_args()
    out=report_path(args.out)
    out.mkdir(parents=True,exist_ok=False)
    with tempfile.TemporaryDirectory(dir=scratch_root(),prefix="page-") as tmp:
        build(Path(tmp),out)
        serve(Path(tmp),out,args.surface_only,args.quiz_only or args.quiz_webview,args.quiz_webview,args.phone)
