"""Windows loopback integration. Uses a private desktop and a disposable browser profile."""
import argparse
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import struct
import sys
import tempfile
import threading
import time
import winreg
import psutil
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent))
from _paths import REPO, report_path, scratch_root
from tools.capacity_poll_postgres_probe import _network_guard
from tools.isolated_environment import guard_dotenv_loading, isolate_sqlite_environment


def run(ce, out, box, actions=False, crashes=False, idle=False, quotes=False):
    os.environ["CE_TEST_QUOTES"]=str(int(quotes))
    guard_dotenv_loading()
    isolate_sqlite_environment(box)
    _network_guard()
    os.environ.update(TMP=str(box),TEMP=str(box),NO_PROXY="127.0.0.1",CLASSECHO_ENABLED="1",
                      CLASSECHO_COMPANION_READ="1",CLASSECHO_MP="1",CLASSECHO_EVIDENCE="1",
                      CLASSECHO_LAN="0",SECRET_KEY="isolated-locator-fixture",CLASSECHO_HOME=str(box/"empty"),
                      CLASSECHO_COMPANION_ACTIONS=str(int(actions)),CLASSECHO_LEARNING=str(int(actions)),CE_TEST_ACTIONS=str(int(actions)),
                      CE_TEST_IDLE=str(int(idle)),CE_TEST_CRASHES=str(int(crashes)),CLASSECHO_COMPACT="1")
    import uvicorn
    from classroom_app import config
    assert config.DB_ENGINE=="sqlite" and Path(config.DB_PATH).resolve().is_relative_to(box)
    from classroom_app.app import app
    from classroom_app.db.connection import get_db_connection
    from classroom_app.dependencies import get_password_hash
    from tools.classecho_lab.phase_b_fixture import seed
    from tools.classecho_lab.companion.fixture import web

    with get_db_connection() as c:
        seed(c,get_password_hash("Lab-only-credential-93"))
        cookie=web(c)
        if actions:
            from classroom_app.services import classecho_runs, classecho_identity, classecho_surface
            from classroom_app.dependencies import verify_token
            os.environ.update(CLASSECHO_CLASSROOM_SURFACE="1",CLASSECHO_ASSISTANT="1")
            for col in ("starts_at", "auto_close", "late_submission_enabled", "late_submission_until"):
                c.execute("ALTER TABLE assignments ADD COLUMN "+col+" TEXT")
            from classroom_app.schemas.classecho import Create
            from classroom_app.db.schema_behavior_inbox import ensure_behavior_inbox_schema
            from tools.classecho_lab.phase_b_fixture import device, seed_invitations
            seed_invitations(c)
            if quotes:
                os.environ.update(CLASSECHO_ASSISTANT_LESSON_OFFERINGS="11",CLASSECHO_ASSISTANT_REASONING="1")
                from classroom_app.services.material_search_schema import ensure_material_search_schema
                from classroom_app.services.material_text_extraction_service import EXTRACTOR_VERSION
                c.execute("ALTER TABLE class_offering_sessions ADD COLUMN learning_material_id INTEGER")
                c.execute("UPDATE class_offering_sessions SET learning_material_id=17 WHERE id=53")
                c.execute("""CREATE TABLE course_materials(id INTEGER PRIMARY KEY,teacher_id INTEGER,root_id INTEGER,
                             parent_id INTEGER,material_path TEXT,name TEXT,node_type TEXT,file_ext TEXT,file_hash TEXT,
                             preview_type TEXT,updated_at TEXT,file_size INTEGER)""")
                c.execute("""INSERT INTO course_materials VALUES
                             (17,1,17,NULL,'前缀匹配.md','前缀匹配.md','file','.md','fixture','markdown','2026-12-20',100)""")
                c.execute("""CREATE TABLE course_material_assignments(class_offering_id INTEGER,material_id INTEGER,
                             created_at TEXT,assigned_by_teacher_id INTEGER)""")
                ensure_material_search_schema(c)
                c.execute("""INSERT INTO material_search_documents
                             (material_id,teacher_id,file_hash,source_updated_at,extractor_version)
                             VALUES (17,1,'fixture','2026-12-20',?)""",(EXTRACTOR_VERSION,))
                c.execute("""INSERT INTO material_search_chunks(material_id,heading,page_number,locator_kind,text,text_lower)
                             VALUES (17,'路由',4,'slide','路由按最长前缀匹配','路由按最长前缀匹配')""")
            ensure_behavior_inbox_schema(c)
            student=web(c,1,"student")
            owner=classecho_identity.bearer(c,device(c)["token"])
            classecho_runs.create(c,owner,Create(command_id="1"*32,offering=11,lesson=51,deadline=classecho_identity.now()+60))
    out.mkdir(parents=True,exist_ok=False)
    if actions:
        (box/"binding.lab").write_text(classecho_surface.page_binding(verify_token(cookie),11))
    spec=importlib.util.spec_from_file_location("lab_compile",ce/"tests/run_smoke.py")
    helper=importlib.util.module_from_spec(spec)
    sys.dont_write_bytecode=True
    spec.loader.exec_module(helper)
    runner=ce/"tests/PrivateDesktop.cs"
    if idle:
        source=runner.read_text(encoding="utf-8-sig")
        assert "WaitForSingleObject(p.process, 150000)" in source
        runner=box/"IdleDesktop.cs"
        runner.write_text(source.replace("WaitForSingleObject(p.process, 150000)",
                                         "WaitForSingleObject(p.process, 1020000)"),encoding="utf8")
    helper.compile_cs(box/"private.exe",[runner])
    helper.compile_cs(box/"ClassEchoHost.exe",[ce/"bridge/Host.cs",ce/"src/CompanionWire.cs"],"/define:COMPANION_LAB")
    # The private test desktop cannot prove physical screen privacy. Keep the
    # real account / consent checks and supply the same display fixture as phase C.
    from tools.classecho_lab.room_fixture import desk_sources
    sources=desk_sources(ce,box) if quotes else sorted((ce/"src").glob("*.cs"))
    helper.compile_cs(box/"ClassEcho.exe",[*sources,HERE.parent/"ClassroomProbe.cs",HERE/"Probe.cs"],
                      "/main:ClassEcho.ClassroomProbe","/define:COMPANION_LAB","/resource:src/Theme.xaml,Theme.xaml","/target:winexe")
    install=box/"Register-Companion.ps1"
    shutil.copyfile(ce/"bridge"/install.name,install)
    ext=box/"extension"
    shutil.copytree(REPO/"extensions/classecho",ext)
    worker=ext/"worker.js"
    worker.write_text(worker.read_text(encoding="utf8").replace("cn.lanshare.classecho.v1","cn.lanshare.classecho.v1.lab")
        .replace("native.onMessage.addListener(m => {","native.onMessage.addListener(m => { stats.rx+=4+JSON.stringify(m).length;")
        .replace("host.postMessage({...m, id, channel:client.channel});",
                 "stats.sent++; stats.tx+=4+JSON.stringify({...m,id,channel:client.channel}).length;host.postMessage({...m,id,channel:client.channel});")
        .replace("host = native;","host = native; stats.connections++;")+
        "\nglobalThis.stats={connections:0,sent:0,tx:0,rx:0};",encoding="utf8")
    stats=[]
    async def measure(scope,receive,send):
        route=scope["path"].split("/")[-1]
        web_call = "/companion/" in scope["path"] and route in (
            "reserve","approve","status","cancel","lesson","archive","features","search","quote")
        if quotes and route=="features" and not web_call:
            import asyncio
            await asyncio.sleep(0.35)
        if web_call:
            # Synthetic upstream TLS terminator. Do not put cookies/tickets in browser logs.
            scope=dict(scope,scheme="https",headers=[(k,v) for k,v in scope["headers"] if k not in (b"host",b"cookie")]+
                       [(b"host",b"guardianangel.net.cn"),(b"cookie",("access_token="+(student if actions and (box/"student.lab").exists() else cookie)).encode())])
        row={"route":route,"source":"web" if web_call else "ce","up":0,"down":0}
        inject=actions and (box/(route+".drop")).exists()
        if inject:
            (box/(route+".drop")).unlink()
            row["lost_ack"]=True
        def size(headers):
            return sum(len(k)+len(v)+4 for k,v in headers)
        row["request_headers"]=size(scope["headers"])
        start=time.monotonic()
        async def record_request():
            event=await receive()
            row["up"]+=len(event.get("body",b""))
            return event
        async def record_response(event):
            if event["type"]=="http.response.start":
                row.update(status=event["status"],response_headers=size(event["headers"]))
            row["down"]+=len(event.get("body",b""))
            if not inject:
                await send(event)
        try:
            await app(scope,record_request,record_response)
            if inject:
                from starlette.responses import JSONResponse
                await JSONResponse({},status_code=500)(scope,receive,send)
        finally:
            row["ms"]=round(1000*(time.monotonic()-start),2)
            stats.append(row)

    keys=[r"Software\LanShare\ClassEcho\CompanionLabV1",r"Software\Google\Chrome\NativeMessagingHosts\cn.lanshare.classecho.v1.lab"]
    def absent():
        for key in keys:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER,key):
                    raise RuntimeError("Lab registration occupied")
            except FileNotFoundError:
                pass
    def register(*args):
        subprocess.run(["pwsh","-NoProfile","-File",install,"-Lab","-Browser","Chrome",*args],check=True)
    absent()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        origin="http://127.0.0.1:"+str(sock.getsockname()[1])
        server=uvicorn.Server(uvicorn.Config(measure,host="127.0.0.1",lifespan="off",access_log=False,log_level="error",ws="none",proxy_headers=False))
        thread=threading.Thread(target=server.run,kwargs={"sockets":[sock]})
        thread.start()
        proc=None
        try:
            for _ in range(200):
                if server.started:break
                time.sleep(.025)
            assert server.started
            register()
            register()
            other=box/"other"
            other.mkdir()
            shutil.copyfile(install,other/install.name)
            conflict=subprocess.run(["pwsh","-NoProfile","-File",other/install.name,"-Lab","-Browser","Chrome"],
                                    capture_output=True,timeout=10)
            assert conflict.returncode and b"different installation owns" in conflict.stderr
            (out/"registration.json").write_text('{"idempotent":true,"other_path_rejected":true}')
            binary=box/"ClassEchoHost.exe"
            allowed=json.loads((ext/"manifest.json").read_text(encoding="utf8"))
            assert allowed["permissions"]==["nativeMessaging"]
            origin_arg="chrome-extension://ccioefcgkmdfnmjnnldgfkbichmmpacd/"
            def invalid(data,caller=origin_arg):
                r=subprocess.run([binary,caller],input=data,stdout=subprocess.PIPE,cwd=box,timeout=5)
                assert not r.stdout
            invalid(b"","chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/")
            for bad in [b"",b"\x03",struct.pack("<I",65537),struct.pack("<I",4097),
                        struct.pack("<I",2)+b"\xff\xff",struct.pack("<I",2)+b"{}",struct.pack("<I",100)+b"{}"]:
                invalid(bad)
            (out/"frames.json").write_text('{"invalid":8,"reply_bytes":0}')
            proc=subprocess.Popen([box/"private.exe",box/"ClassEcho.exe"],env=dict(os.environ,CE_TEST_ORIGIN=origin),
                                  cwd=box,creationflags=subprocess.CREATE_NO_WINDOW)
            for _ in range(400):
                if (box/"ready.lab").exists() or proc.poll() is not None:break
                time.sleep(.05)
            if not (box/"ready.lab").exists():
                raise RuntimeError((box/"failed.txt").read_text(encoding="utf8") if (box/"failed.txt").exists() else "WPF start")
            samples=[]
            stop=threading.Event()
            stops=[]
            def measure_processes():
                while not stop.wait(.25):
                    for p in psutil.process_iter(["name"]):
                        if p.info["name"] not in ("ClassEchoHost.exe","ClassEcho.exe"):continue
                        try:
                            if Path(p.exe()).parent!=box:continue
                            samples.append([round(time.monotonic(),2),p.name(),p.pid,p.memory_info().private,
                                            round(sum(p.cpu_times()[:2]),3)])
                            # Only a lab host launched as a descendant of this harness from its fresh directory.
                            if (crashes and (box/"restart.lab").exists() and Path(p.exe())==binary
                                    and psutil.Process() in p.parents() and p.pid not in stops):
                                p.terminate()
                                p.wait(timeout=3)
                                stops.append(p.pid)
                                (box/"restart.lab").unlink()
                        except (psutil.NoSuchProcess,psutil.AccessDenied):pass
            monitor=threading.Thread(target=measure_processes)
            monitor.start()
            try:
                subprocess.run(["node",HERE/"browser.cjs",box,out,origin],cwd=REPO,check=True,timeout=980 if idle else 125)
            finally:
                stop.set()
                monitor.join()
                (out/"processes.json").write_text(json.dumps(samples))
            if idle:
                assert len({r[2] for r in samples if r[1]=="ClassEcho.exe"})==1
                assert samples[-1][0]-samples[0][0]>=900
                assert len([r for r in stats if r["route"]=="prepare"])==1
            if crashes:
                assert len(stops)==20
                assert len({row[2] for row in samples if row[1]=="ClassEcho.exe"})==1
                (out/"interruptions.json").write_text(json.dumps(dict(terminated=len(stops),wpf=1)))
            (box/"stop.lab").touch()
            if proc.wait(timeout=20): raise RuntimeError((box/"failed.txt").read_text(encoding="utf8"))
            for f in ["ok.txt","located.png","confirm.png"]+(["host.png","review.png","invited.png","surface.png"] if actions else [])+(["quote.png"] if quotes else []):
                shutil.copyfile(box/f,out/f)
            with get_db_connection() as c:
                counts={t:c.execute("SELECT count(*) FROM "+t).fetchone()[0] for t in
                        ["login_attendance_access","ce_runs","ce_commands","ce_members","ce_participants"]}
                if actions:
                    counts["audit"]=[r[0] for r in c.execute("SELECT login_method FROM student_login_audit_logs")]
                    counts["joins"]=c.execute("SELECT COUNT(*) FROM login_attendance_access WHERE action_kind='operation' AND auth_channel='classecho'").fetchone()[0]
                    counts["states"]=[list(r) for r in c.execute("SELECT action,state FROM ce_handoffs ORDER BY issued,action")]
                    counts["active_grants"]=c.execute("SELECT COUNT(*) FROM ce_devices WHERE stamp LIKE 'web1:%' AND revoked IS NULL").fetchone()[0]
            (out/"counts.json").write_text(json.dumps(counts))
            if actions:
                if quotes:
                    assert sum(r["route"]=="quote" and r["status"]==200 for r in stats)==1
                    assert not any(r["route"]=="ask" for r in stats)
                assert counts["ce_runs"]==3 and counts["ce_members"]==4 and counts["active_grants"]==0,counts
                assert not any(s.get("status",0)>=500 for s in stats if not s.get("lost_ack"))
                assert counts["audit"]==["classecho_web","classecho_web"]
                assert counts["joins"]==1 and len(counts["states"])==11
                assert counts["states"].count(["pause","cancelled"])==1
                assert sum(bool(s.get("lost_ack")) for s in stats)==3
            else:
                assert not any(counts.values()),counts
        finally:
            (box/"stop.lab").touch()
            if proc and proc.wait(timeout=155) and (box/"failed.txt").exists():
                print((box/"failed.txt").read_text(encoding="utf8"),flush=True)
            server.should_exit=True
            thread.join()
            from classroom_app.services.behavior_tracking_service import stop_behavior_write_pipeline
            stop_behavior_write_pipeline()
            (out/"http.json").write_text(json.dumps(stats,indent=2))
            if install.exists():
                register("-Remove")
            absent()


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("ce",type=Path)
    p.add_argument("output",type=Path)
    p.add_argument("--fallback",action="store_true")
    mode=p.add_mutually_exclusive_group()
    mode.add_argument("--actions",action="store_true")
    mode.add_argument("--quotes",action="store_true",help="Run the actions flow with a display fixture and a real lesson citation")
    mode.add_argument("--idle",action="store_true")
    mode.add_argument("--crashes",action="store_true")
    p.add_argument("--two-cpus",action="store_true")
    args=p.parse_args()
    if args.two_cpus:
        process=psutil.Process()
        process.cpu_affinity(process.cpu_affinity()[:2])
        assert len(process.cpu_affinity())==2
    with tempfile.TemporaryDirectory(dir=scratch_root(),prefix="companion-") as tmp:
        if args.fallback:
            out=report_path(args.output)
            out.mkdir(exist_ok=False,parents=True)
            ext=Path(tmp)/"extension"
            shutil.copytree(REPO/"extensions/classecho",ext)
            worker=ext/"worker.js"
            worker.write_text(worker.read_text(encoding="utf8").replace("cn.lanshare.classecho.v1","cn.lanshare.classecho.v1.absent"),encoding="utf8")
            subprocess.run(["node",HERE/"browser.cjs",tmp,out,"http://127.0.0.1:1","--fallback"],cwd=REPO,check=True)
        else:
            run(args.ce.resolve(strict=True),report_path(args.output),Path(tmp),args.actions or args.quotes,args.crashes,args.idle,args.quotes)
