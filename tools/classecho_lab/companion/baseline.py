"""Replay the CE and Web HTTP workload against isolated, synthetic application instances."""
import argparse
import hashlib
import http.client
import io
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import REPO, report_path, scratch_root
from tools.capacity_poll_postgres_probe import _network_guard
from tools.isolated_environment import guard_dotenv_loading, isolate_sqlite_environment


VARIANTS = ["V0","V1","V2","V2-actions","V3","V4","M6"]


def run(box, variant, revision):
    guard_dotenv_loading()
    isolate_sqlite_environment(box)
    _network_guard()
    if variant=="V0":
        src=box/"before"
        with zipfile.ZipFile(io.BytesIO(subprocess.check_output(["git","archive","--format=zip",revision,"classroom_app"],cwd=REPO))) as z:
            z.extractall(src)
        sys.path.insert(0,str(src))
        (src/"static").mkdir(exist_ok=True)
    os.environ.update(CLASSECHO_ENABLED="1", CLASSECHO_COMPANION_READ=str(int((variant not in ("V0","V1")))),
                      CLASSECHO_COMPANION_ACTIONS=str(int(variant=="V2-actions")),
                      CLASSECHO_COMPACT=str(int(variant in {"V3","V4","M6"})),
                      CLASSECHO_RESOURCES=str(int(variant in {"V4","M6"})),
                      CLASSECHO_LEARNING=str(int(variant=="M6")),
                      CLASSECHO_EVIDENCE="1", CLASSECHO_MP="1", CLASSECHO_LAN="0",SECRET_KEY="baseline-only")
    from classroom_app import database, config
    assert config.DB_ENGINE=="sqlite" and Path(config.DB_PATH).resolve().is_relative_to(box)
    assert Path(config.__file__).is_relative_to(box)==(variant=="V0")
    from classroom_app.app import app
    from classroom_app.dependencies import get_password_hash
    from classroom_app.services import classecho_runs as runs, classecho_identity as auth
    from classroom_app.schemas.classecho import Create
    from tools.classecho_lab.phase_b_fixture import device, seed_activity
    from tools.classecho_lab.companion.fixture import web
    from classroom_app.services.behavior_tracking_service import stop_behavior_write_pipeline

    # One isolated child per variant. Pin only the minute used by attendance
    # deduplication. Wall timers, credentials, commands and transport stay real.
    from classroom_app.services import login_attendance_access_service as observations
    from types import SimpleNamespace
    from unittest.mock import patch
    window = int(time.time() // 60) * 60 + 20
    clock = patch.object(observations, "time", SimpleNamespace(time=lambda: window, monotonic=time.monotonic))
    clock.start()  # This process runs exactly one variant.
    import uvicorn
    database.init_database()
    with database.get_db_connection() as c:
        seed_activity(c,get_password_hash("Lab-only-credential-93"))
        cookie=web(c,501,"student")
        owner=auth.bearer(c,device(c,actor=101)["token"])
        rid=runs.create(c,owner,Create(command_id=secrets.token_hex(16),offering=410,lesson=510,deadline=auth.now()+60))["run_id"]
    async def upstream(scope,receive,send):
        await app(dict(scope,scheme="https"),receive,send)

    rows=[]
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
        server=uvicorn.Server(uvicorn.Config(upstream,host="127.0.0.1",lifespan="off",log_level="error",access_log=False,proxy_headers=False,ws="none"))
        thread=threading.Thread(target=server.run,kwargs={"sockets":[sock]})
        thread.start()
        try:
            for _ in range(200):
                if server.started:break
                time.sleep(.025)
            assert server.started
            for lap in range(3):
                link=http.client.HTTPConnection("127.0.0.1",port,timeout=5)
                token=None
                stage="cold"
                etag = None
                delta = variant in {"V3","V4","M6"}
                def call(route,body=None,web=False):
                    nonlocal etag
                    headers={"Host":"guardianangel.net.cn","Accept-Encoding":"identity"}
                    conditional = delta and web and route.endswith("/snapshot")
                    if conditional and etag:
                        headers["If-None-Match"]=etag
                    if web:
                        headers["Cookie"]="access_token="+cookie
                        if body:headers.update({"Origin":"https://guardianangel.net.cn","X-ClassEcho-Intent":"locate-v1"})
                    elif token:headers["Authorization"]="Bearer "+token
                    payload=None
                    if body is not None:
                        payload=json.dumps(body,separators=(",",":")).encode()
                        headers["Content-Type"]="application/json"
                    path=route if route.startswith("/api/") else "/api/classecho/v1/"+route
                    method="GET" if payload is None else "POST"
                    tx=0
                    send=link.send
                    def measure(data):
                        nonlocal tx
                        tx+=len(data)
                        send(data)
                    link.send=measure
                    start=time.perf_counter()
                    try:
                        link.request(method,path,payload,headers)
                        r=link.getresponse()
                        content=r.read()
                    finally:link.send=send
                    elapsed=round(1000*(time.perf_counter()-start),3)
                    assert r.status==200 or (conditional and etag and r.status==304),(route.replace(rid,"{run}"),r.status)
                    # Parsed header reconstruction. Body length is exact, excludes chunk framing.
                    rx=len(f"HTTP/1.1 {r.status} {r.reason}\r\n\r\n")+sum(len(k)+len(v)+4 for k,v in r.getheaders())+len(content)
                    if conditional and r.status==200:
                        etag=r.getheader("ETag")
                    rows.append(dict(status=r.status,source="web" if web else "ce",round=lap,stage=stage,ms=elapsed,tx=tx,rx=rx,
                                     up=len(payload or b""),down=len(content),route=route.replace(rid,"{run}").split("&projection=")[0]))
                    return json.loads(content) if r.status!=304 else None
                try:
                    def poll():
                        call("/api/polls/classrooms/410/snapshot",web=True)
                    def catalog():
                        return call("lessons?day=2026-12-15")["items"][0]
                    def locate():
                        proof=secrets.token_hex(32)
                        data=dict(channel=secrets.token_hex(16),offering=410,lesson=510)
                        data["ticket"]=call("companion/prepare",{**data,"proof_digest":hashlib.sha256(proof.encode()).hexdigest()})["ticket"]
                        call("companion/approve",data,web=True)
                        assert call("companion/redeem",{**data,"proof":proof})["lesson"]==510
                    poll()
                    capabilities=call("capabilities").get("companion") or {}
                    assert bool(capabilities)==(variant not in ("V0","V1"))
                    assert bool(capabilities.get("actions"))==(variant=="V2-actions")
                    token=call("device-login/password",dict(identifier="S501",role="student",label="Lab",password="Lab-only-credential-93"))["token"]
                    item=catalog()
                    assert item["lesson"]==510
                    stage="no_extension"
                    poll()
                    assert catalog()["run_id"]==rid
                    stage="locate"
                    if (variant not in ("V0","V1")):locate()
                    assert catalog()["lesson"]==510
                    stage="enter"
                    run="runs/"+rid
                    cmd=dict(command_id=secrets.token_hex(16),epoch=item["epoch"],version=item["version"],deadline=auth.now()+80)
                    call(run+"/join",cmd)
                    stage="warm"
                    prev = None
                    for _ in range(3):
                        poll()
                        path = run+"?after=0"
                        if delta:
                            path = run+"?after="+str(prev["cursor_no"] if prev else 0)+"&compact=1"
                            if variant=="M6":
                                path+="&invitations=true&i=1"
                            if prev:
                                path+="&projection="+prev["projection"]
                        snap = call(path)
                        assert snap["run_id"]==rid
                        if delta and prev:
                            assert snap["same"]
                        prev=snap
                    stage="reconnect"
                    link.close()
                    poll()
                    assert call(run+"?after=0")["run_id"]==rid
                    call("device/logout",{})
                finally:link.close()
            with database.get_db_connection() as c:
                counts={table:c.execute("SELECT COUNT(*) FROM "+table).fetchone()[0] for table in
                        ["student_login_audit_logs","ce_members","ce_participants","ce_runs","ce_commands","login_attendance_access"]}
                actions=[list(x) for x in c.execute("SELECT source,action_kind,COUNT(*) FROM login_attendance_access GROUP BY source,action_kind ORDER BY 1,2")]
            return dict(variant=variant,rows=rows,counts=counts,actions=actions)
        finally:
            server.should_exit=True
            thread.join()
            stop_behavior_write_pipeline()


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("output",type=Path)
    p.add_argument("--revision",default="4846bc6c39a63777f2261d969beb7a1f9131dcaa")
    p.add_argument("--child",choices=VARIANTS)
    a=p.parse_args()
    out=report_path(a.output)
    out.mkdir(parents=True,exist_ok=True)
    if a.child:
        with tempfile.TemporaryDirectory(dir=scratch_root(),prefix="baseline-") as tmp:
            data=run(Path(tmp),a.child,a.revision)
        (out/(a.child+".json")).write_text(json.dumps(data,indent=2))
    else:
        evidence={}
        for v in VARIANTS:
            subprocess.run([sys.executable,__file__,str(out),"--child",v,"--revision",a.revision],check=True)
            data=json.loads((out/(v+".json")).read_text())
            if v=="V0":control=(data["counts"],data["actions"])
            assert control==(data["counts"],data["actions"]),data["counts"]
            evidence[v]={}
            for stage in sorted({r["stage"] for r in data["rows"]}):
                rows=[r for r in data["rows"] if r["stage"]==stage]
                evidence[v][stage]={"calls":len(rows),**{k:sum(r[k] for r in rows) for k in ["up","down","tx","rx"]}}
        (out/"report.json").write_text(json.dumps(dict(control=control,revision=a.revision,variants=evidence),indent=2))
        print(f"{len(VARIANTS)}x3 workload and access comparison passed")
