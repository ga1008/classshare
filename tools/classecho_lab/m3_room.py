"""E05/E06 real time, loopback only. Two independent ASGI workers and four
isolated lessons in a disposable SQLite database. No screen or bearer captured."""
import argparse
import asyncio
import hashlib
import hmac
import json
import math
import multiprocessing
import os
import random
import socket
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
from uuid import uuid4

from _paths import report_path, scratch_root
from tools.isolated_environment import guard_dotenv_loading, isolate_sqlite_environment
from tools.capacity_poll_postgres_probe import _network_guard


def init(box):
    guard_dotenv_loading()
    isolate_sqlite_environment(box)
    _network_guard()
    os.environ.update(CLASSECHO_ENABLED="1", CLASSECHO_COMPACT="1", CLASSECHO_LAN_HINTS="1",
                      CLASSECHO_LAN="1", CLASSECHO_LAN_CIDRS="127.0.0.0/24", SECRET_KEY="loopback-m3-only")
    from classroom_app.services import classecho_identity as auth
    from classroom_app.db.connection import LanShareSQLiteConnection

    def db():
        c = sqlite3.connect(box/"room.db", timeout=12, factory=LanShareSQLiteConnection)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        return c

    auth.get_db_connection = db
    return db


def worker(box, pipe, done):
    init(box)
    from fastapi import FastAPI
    import uvicorn
    from classroom_app.routers import classecho
    app = FastAPI()
    app.include_router(classecho.router)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", lifespan="off", access_log=False,
            ws_ping_interval=None, log_level="error", proxy_headers=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]})
        thread.start()
        try:
            while not server.started and thread.is_alive() and not done.is_set():
                time.sleep(.02)
            pipe.send(sock.getsockname()[1])
            done.wait(1500)
        finally:
            server.should_exit = True
            thread.join()


def seed_rooms(db, private=False):
    from classroom_app.services import classecho_identity as a, classecho_runs as runs, classecho_lan as lan
    from classroom_app.schemas import classecho as m
    from tools.classecho_lab.phase_b_fixture import seed, device

    def cmd():
        return dict(command_id=uuid4().hex, deadline=a.now()+90)

    with db() as c:
        c.execute("PRAGMA journal_mode=WAL")
        seed(c, "fixture")
        rooms = []
        for mode in range(4):
            lesson = 100+mode
            c.execute("INSERT INTO class_offering_sessions VALUES(?,11,?,'Lab','2026-12-18','scheduled')", (lesson,lesson))
            tokens = [device(c)["token"]] + [device(c, "student", mode*40+i)["token"] for i in range(1,41)]
            host = a.bearer(c, tokens[0])
            rid = runs.create(c, host, m.Create(**cmd(),offering=11,lesson=lesson))["run_id"]
            for token in tokens[1:]:
                runs.execute(c, a.bearer(c,token), rid, "join", m.Command(**cmd(),epoch=1,version=1),
                             join_network={"ip":"192.0.2.100","source":"direct"})
            runs.execute(c,host,rid,"policy",m.Policy(**cmd(),epoch=1,version=1,capabilities=["watch","share_request"] if private else ["watch"],seconds=1800))
            clients = []
            for i, token in enumerate(tokens):
                body = dict(epoch=1,version=2,address="127.0.0.1",port=20000+i,pin=f"{i:064x}")
                body["node"] = lan.pulse(c, a.bearer(c,token),rid,m.LanPulse(**body))["node"]
                clients.append((token,body))
            if mode >= 2:
                lan.command(c,host,rid,m.LanCommand(**cmd(),epoch=1,version=2,node=clients[0][1]["node"],action="present"))
            rooms.append((rid,clients))
        return rooms


async def private_change(room, ports, out):
    """A change committed on worker 0 wakes only the affected student on worker 1."""
    from contextlib import AsyncExitStack
    import aiohttp
    from websockets.asyncio.client import connect

    rid, clients = room
    base = "/api/classecho/v1/runs/"+rid+"/lan/"
    async with aiohttp.ClientSession(trust_env=False) as session, AsyncExitStack() as stack:
        async def post(i, endpoint, payload):
            headers = {"Authorization":"Bearer "+clients[i][0]}
            async with session.post(f"http://127.0.0.1:{ports[0]}"+base+endpoint,
                                    json=payload, headers=headers, allow_redirects=False) as res:
                assert res.status == 200, res.status
                return await res.json()

        sockets = []
        for i in (1,2):
            full = await post(i,"pulse",dict(clients[i][1],compact=True,want_hint=True))
            conn = await stack.enter_async_context(connect(f"ws://127.0.0.1:{ports[1]}"+base+"hints",proxy=None))
            nonce = await conn.recv()
            proof = hmac.new(full["hint_key"].encode(),nonce.encode(),hashlib.sha256).hexdigest()
            await conn.send(f"{full['node']}.{full['server_time']}.{proof}")
            assert await asyncio.wait_for(conn.recv(),3)=="r1"
            sockets.append(conn)
        async def action(i, name, **body):
            return await post(i,"command",dict(command_id=uuid4().hex,epoch=1,version=2,
                              deadline=int(time.time())+60,node=clients[i][1]["node"],action=name,**body))
        t=time.monotonic()
        job=(await action(0,"present",source=clients[1][1]["node"]))["job"]
        assert await asyncio.wait_for(sockets[0].recv(),3)=="r2"
        invited=round(1000*(time.monotonic()-t))
        try:
            await asyncio.wait_for(sockets[1].recv(),.9)
            raise AssertionError("private invitation exposed")
        except TimeoutError:
            pass
        before=await post(2,"pulse",dict(clients[2][1],compact=True))
        assert not before["items"]
        await action(1,"ready",job=job)
        await action(0,"show",job=job)
        assert await asyncio.wait_for(sockets[1].recv(),3)=="r2"
        # Ignore the invalidation and refresh using the pre-show fingerprint.
        after=await post(2,"pulse",dict(clients[2][1],compact=True,projection=before["projection"]))
        assert len(after["items"])==1 and after["items"][0]["secret"]
        await action(0,"stop",job=job)
        final=await post(2,"pulse",dict(clients[2][1],compact=True,projection=after["projection"]))
        assert not final["items"]
        out.write_text(json.dumps(dict(workers=2,invitation_ms=invited,preconsent_delivery=0,
                       audience_after_show=True,ignored_hint_repaired=True,stop=True),indent=2))


async def run(rooms,ports,seconds,out,*,http_only=False,force=False):
    import aiohttp
    from websockets.asyncio.client import connect
    clock = time.monotonic
    start = clock()
    names = ["wait_old","wait_new","live_old","live_new"]
    traces = {name: [] for name in names}
    totals = {name: dict(http=0,ws=0,beats=0,hints=0,connections=0,min_margin=18) for name in names}

    async def device(mode,i,rid,token,body,session):
        name = names[mode]
        stats = totals[name]
        compact, live = mode % 2, mode >= 2
        rng = random.Random(mode*100+i)
        base = "/api/classecho/v1/runs/"+rid+"/lan/"
        endpoint = f"http://127.0.0.1:{ports[0]}"+base+"pulse"
        wsurl = f"ws://127.0.0.1:{ports[1]}"+base+"hints"
        previous, deadline, edges, ws = None, None, set(), None
        awake = asyncio.Event()

        async def hints(key,issued):
            async with connect(wsurl,compression=None,ping_interval=None,proxy=None,close_timeout=2) as conn:
                stats["connections"] += 1
                stats["ws"] += len(conn.request.serialize()) + len(conn.response.serialize()) + 12
                challenge = await conn.recv()
                proof = hmac.new(key.encode(),challenge.encode(),hashlib.sha256).hexdigest()
                frame = f"{body['node']}.{issued}.{proof}"
                stats["ws"] += len(challenge)+len(frame)+8
                await conn.send(frame)
                async for msg in conn:
                    stats["ws"] += len(msg)+2
                    if msg == ".":
                        stats["beats"] += 1
                    else:
                        assert msg.startswith("r")
                        stats["hints"] += 1
                        awake.set()
                raise AssertionError("premature socket close")

        try:
            await asyncio.sleep(rng.random()*.6)
            while clock()-start < seconds:
                if ws and ws.done():
                    await ws
                args = body.copy()
                if compact and (force or not http_only or not i or edges):
                    args.update(compact=True)
                    if previous:
                        args["projection"] = previous
                    if not ws and not http_only:
                        args["want_hint"] = True
                encoded = json.dumps(args,separators=(",",":")).encode()
                t = clock()
                async with session.post(endpoint,data=encoded,allow_redirects=False,
                        headers={"Authorization":"Bearer "+token,"Content-Type":"application/json","Accept-Encoding":"identity"}) as res:
                    raw = await res.read()
                    assert res.status==200,(name,i,res.status)
                    size = len(encoded)+len(raw)+len("POST "+base+"pulse HTTP/1.1\r\n\r\nHTTP/1.1 200 OK\r\n\r\n")
                    size += sum(4+len(k)+len(v) for k,v in res.request_info.headers.items())
                    size += sum(4+len(k)+len(v) for k,v in res.raw_headers)
                    stats["http"] += size
                    data = json.loads(raw)
                now = clock()
                if deadline:
                    stats["min_margin"] = min(stats["min_margin"],round(deadline-now,3))
                    assert now < deadline,(name,i,"lapse")
                if data.get("same"):
                    assert previous and previous==data["projection"] and edges==set(data["deadlines"])
                    expiry = list(data["deadlines"].values())
                else:
                    edges = {item["edge"] for item in data["items"]}
                    assert len(edges)==(0 if not live else (1 if i else 40))
                    expiry = [item["expires"] for item in data["items"]]
                previous = data.get("projection")
                deadline = t+min([data["expires"],*expiry])-data["server_time"]
                traces[name].append([round(t-start,3),i,round((now-t)*1000,2),size,len(raw)])
                if compact and not ws and not http_only:
                    ws = asyncio.create_task(hints(data["hint_key"],data["server_time"]))
                interval = rng.uniform(4,5.2) if live else rng.uniform(1.45,1.9)
                if ws and previous and "hint_key" not in data:
                    interval = rng.uniform(6,8) if i else rng.uniform(4,5)
                delay = max(1,min(interval,deadline-now-4))
                try:
                    await asyncio.wait_for(awake.wait(), min(seconds+start-clock(),math.ceil(delay*8)/8))
                    awake.clear()
                except TimeoutError:
                    pass
        finally:
            if ws:
                ws.cancel()
                try:
                    await ws
                except asyncio.CancelledError:
                    pass

    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=200),trust_env=False) as session:
        async with asyncio.TaskGroup() as group:
            for mode,(rid,clients) in enumerate(rooms):
                for i,(token,body) in enumerate(clients):
                    group.create_task(device(mode,i,rid,token,body,session))
            while clock()-start < seconds:
                await asyncio.sleep(min(15,seconds+start-clock()))
                print(round(clock()-start), [len(x) for x in traces.values()],flush=True)
    for n in names:
        s=totals[n]
        s.update(requests=len(traces[n]),bytes=s["http"]+s["ws"],
                 p95_ms=sorted(x[2] for x in traces[n])[math.ceil(.95*len(traces[n]))-1])
    for n in ["wait","live"]:
        new, old = totals[n+"_new"],totals[n+"_old"]
        if not http_only:
            assert new["connections"]==41 and new["hints"]>=41
        totals[n+"_reduction"] = {k:round(100*(1-new[k]/old[k]),2) for k in ("requests","bytes")}
    out.with_suffix(".rows.json").write_text(json.dumps(traces))
    out.write_text(json.dumps(dict(seconds=seconds,workers=2,http_only=http_only,force=force,totals=totals),indent=2))
    print(totals)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("out",type=Path)
    parser.add_argument("--seconds",type=int,default=1200)
    parser.add_argument("--private-change",action="store_true")
    parser.add_argument("--http-only",action="store_true",help="Disable the optional private channel")
    parser.add_argument("--force-compact",action="store_true",help="Measure the extra cost even for an empty student view")
    args=parser.parse_args()
    assert 6<=args.seconds<=1200
    out=report_path(args.out)
    with tempfile.TemporaryDirectory(dir=scratch_root(),prefix="m3-rooms-") as tmp:
        box=Path(tmp)
        done=multiprocessing.Event()
        pairs=[multiprocessing.Pipe(False) for _ in range(2)]
        children=[]
        try:
            for _,sender in pairs:
                p=multiprocessing.Process(target=worker,args=(box,sender,done))
                p.start()
                children.append(p)
            ports=[r.recv() for r,_ in pairs if r.poll(45)]
            assert len(ports)==2
            db=init(box)
            rooms=seed_rooms(db,args.private_change)
            if args.private_change:
                asyncio.run(private_change(rooms[1],ports,out))
            else:
                asyncio.run(run(rooms,ports,args.seconds,out,http_only=args.http_only,force=args.force_compact))
        finally:
            done.set()
            for p in children:
                p.join()
