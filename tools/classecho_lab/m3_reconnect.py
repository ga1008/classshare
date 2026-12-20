"""Compile the desktop scheduler, then replay its real delays into synthetic PG."""
import json
import os
import subprocess
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def probe(ce, root):
    compiler=Path(os.environ["SystemRoot"])/"Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    binary=root/"CompactProbe.exe"
    subprocess.run([compiler,"/nologo","/codepage:65001","/target:exe","/r:System.Web.Extensions.dll",
                    "/out:"+str(binary),Path(__file__).with_name("CompactProbe.cs"),
                    *(ce/"src"/name for name in ("ClassroomApi.cs","ClassroomSessionCoordinator.cs","CompactProjection.cs"))],check=True)
    calls=Counter()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass

        def do_GET(self):
            name=self.path.split("?")[0].split("/")[-1]
            calls[name]+=1
            visit=calls[name]
            code=200 if name in {"demo","private"} else int(name)
            if visit in (1,5):
                time.sleep(.1)
            stamp=int(time.time())
            data=dict(server_time=stamp,lease_until=stamp+60,projection="a"*32,version=1,run_id="demo",status="live",
                      host_valid=True,allow_join=True,epoch=1,cursor_no=2,reset=False)
            if name=="private":
                assert "invitations=true&i=1" in self.path
                step=(visit-1)%4
                data.update(run_id=name, projection=("a" if step<2 else "b")*32)
                if step==0:
                    assert "projection=" not in self.path
                    data.update(invitations=[dict(kind="remind")])
                elif step==1:
                    data.update(same=True)
                elif step==2:
                    data.update(reset=True)
                else:
                    data.update(same=True,invitations=[])
                if visit<=4:
                    time.sleep(.2)
            elif visit==1:
                data["targets"]=[{"label":"synthetic"}]
            elif visit in (2,3):
                data.update(same=True,projection=("a" if visit==2 else "b")*32)
            elif visit==4:
                data.update(reset=True,version=2)
                assert self.path.endswith("?after=0")
            raw=json.dumps(data).encode() if code==200 else b""
            self.send_response(code)
            self.send_header("Content-Type","application/json")
            self.send_header("Content-Length",str(len(raw)))
            if code==429:
                self.send_header("Retry-After","40")
            if code==503:
                self.send_header("Retry-After",formatdate(time.time()+40,usegmt=True))
            self.end_headers()
            self.wfile.write(raw)

    with ThreadingHTTPServer(("127.0.0.1",0),Handler) as server:
        runner=threading.Thread(target=server.serve_forever)
        runner.start()
        try:
            delays=json.loads(subprocess.check_output([binary,"http://127.0.0.1:"+str(server.server_port)],timeout=30))
        finally:
            server.shutdown()
            runner.join()
    assert calls=={"demo":5,"private":200,"429":1,"503":1,"304":1,"403":1},calls
    return dict(wire=calls,delays=delays)


def exercise(db, students, rid, sample):
    from classroom_app.services import classecho_identity as auth, classecho_runs as runs
    rounds=[]
    for delays in sample["delays"]:
        started=time.monotonic()

        def refresh(i):
            with db() as c:
                user=auth.bearer(c,students[i])
                state=runs.snapshot(c,user,rid,0,compact=True)
                assert state["host_valid"] and state.get("projection") and not state.get("targets")
            return round(time.monotonic()-started,3)

        with ThreadPoolExecutor(24) as pool:
            sent=[]
            jobs=[]
            for i in sorted(range(len(students)),key=delays.__getitem__):
                time.sleep(max(0,started+delays[i]-time.monotonic()))
                sent.append(time.monotonic()-started)
                jobs.append(pool.submit(refresh,i))
            done=sorted(job.result() for job in jobs)
        counts=Counter(int(t) for t in sent)
        backlog=[sum(x<=s for x in sent)-sum(x<=s for x in done) for s in range(1,int(done[-1])+2)]
        assert len(done)==200 and done[189]<30 and max(counts.values())<200 and backlog[-1]==0
        rounds.append(dict(per_second=counts,p95_sec=done[189],last_sec=done[-1],backlog=backlog,success=len(done)))
    return dict(**sample,rounds=rounds)



def compare(connect, kwargs, race, nodes, pulse):
    """Same run, credentials and full authorization. Sample locks separately from pool wait."""
    from unittest.mock import patch
    import os

    with patch.dict(os.environ,CLASSECHO_LAN_HINTS="0"):
        warm=race(list(nodes),lambda c,i:pulse(c,i,compact=True))
        tags={i:r["projection"] for i,(r,_,_) in zip(nodes,warm)}
        summary={}
        with connect(**kwargs,autocommit=True) as monitor:
            for compact in (False,True):
                waiting=[]
                stop=threading.Event()

                def sample():
                    while not stop.wait(.02):
                        waiting.append(monitor.execute(
                            "SELECT COUNT(*) FROM pg_stat_activity WHERE wait_event_type='Lock' AND datname=current_database()"
                        ).fetchone()[0])

                def task(c,i):
                    opts={"compact":True,"projection":tags[i]} if compact else {}
                    return pulse(c,i,**opts)

                batch=[]
                watcher=threading.Thread(target=sample)
                watcher.start()
                start=time.process_time()
                try:
                    for _ in range(5):
                        batch.extend(race(list(nodes),task))
                    used=time.process_time()-start
                finally:
                    stop.set()
                    watcher.join()
                assert len(batch)==205 and all(isinstance(r,dict) and bool(r.get("same"))==compact for r,_,_ in batch)
                summary["compact" if compact else "legacy"]=dict(
                    p95_ms=sorted(t for _,t,_ in batch)[194], pool_wait_p95=sorted(t for _,_,t in batch)[194],
                    client_and_service_cpu_ms=round(used*1000,2),lock_samples=len(waiting),
                    peak_lock_waiters=max(waiting,default=0),
                    body_bytes=sum(len(json.dumps(r,separators=(",",":"),ensure_ascii=False).encode()) for r,_,_ in batch))
        return summary
