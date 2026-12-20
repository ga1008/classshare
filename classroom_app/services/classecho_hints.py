"""Optional private invalidation. Never transports a grant, roster or task.

A bounded, single-flight read per active room / ASGI worker sees commits from
all workers. No database connection is held during network waits. Each socket
compares only its own view, skipping intermediate versions under backpressure.
"""
import asyncio
import hashlib
import hmac
import re
import secrets
from contextlib import suppress

from fastapi import HTTPException, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool

from . import classecho_identity as auth, classecho_lan as lan, classecho_runs as runs


def enabled():
    return auth.enabled("ENABLED") and lan.hints_available()


def authenticate(rid, nonce, response):
    if not re.fullmatch(r"[0-9a-f]{32}\.[0-9]{10}\.[0-9a-f]{64}", response):
        return None
    node, issued, proof = response.split(".")
    if not 0 <= auth.now() - int(issued) <= 10:
        return None
    with auth.transaction(False) as c:
        r = runs.row(c, rid)
        key = lan.hint_key(r, node, int(issued))
        expected = hmac.new(key.encode(), nonce.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, proof):
            return None
        device = c.execute("""SELECT d.* FROM ce_lan_nodes n JOIN ce_devices d ON n.device_id=d.device_id
            WHERE n.run_id=? AND n.node=? AND n.expires>? AND d.revoked IS NULL AND d.expires>?""",
            (rid, node, auth.now(), auth.now())).fetchone()
        if not device:
            return None
        d = dict(device)
        d["user"] = auth.validate(c, d)
        runs._scope(c, d, r["offering"], r["lesson"])
        return node, r["epoch"], r["version"]


def room_views(rid, epoch, version):
    with auth.transaction(False) as c:
        r = runs.row(c, rid)
        now = auth.now()
        if (not enabled() or r["status"] != "live" or min(r["expires"], r["policy_until"]) <= now
                or (r["epoch"], r["version"]) != (epoch, version) or not runs._host_valid(c, r)):
            return {}
        nodes = lan._nodes(c, r)
        host = next((k for k, v in nodes.items() if v["device_id"] == r["host"]), None)
        if not host:
            return {}
        views = {n: [] for n in nodes}
        views[host].append(tuple(nodes))
        edges = c.execute("""SELECT j.job,j.kind,j.phase,j.binding,j.source,e.edge,e.state,e.sender,e.receiver
            FROM ce_lan_jobs j JOIN ce_lan_edges e ON j.job=e.job
            WHERE j.run_id=? AND j.host=? AND j.phase NOT IN ('stopped','closed') AND j.expires>?
            AND e.state<>'stopped' ORDER BY e.edge""", (rid, host, now)).fetchall()
        for edge in edges:
            if edge["source"] not in nodes or not lan._pair(c, r, edge, edge, nodes):
                continue
            # Keep the same pre-consent visibility as the HTTPS projection.
            for n in {host, edge["sender"], edge["receiver"]}:
                if lan.edge_visible(edge, n, host):
                    views[n].append((edge["edge"], edge["state"], edge["phase"]))
        return views


class Room:
    def __init__(self):
        self.listeners = set()
        self.task = None
        self.next_read = 0

    async def read(self, room):
        loop = asyncio.get_running_loop()
        if not self.task or (self.task.done() and loop.time() >= self.next_read):
            self.next_read = loop.time() + 0.55
            self.task = asyncio.create_task(run_in_threadpool(room_views, *room))
        return await asyncio.shield(self.task)


# Accessed only on the owning event loop. One outstanding send per connection.
_rooms = {}
_connecting = set()


async def serve(ws, rid):
    loop = asyncio.get_running_loop()
    if (not enabled() or len(_connecting) >= 96 or len(_rooms) >= 256
            or ws.headers.get("origin") or ws.query_params):
        await ws.close(code=1008)
        return
    _connecting.add(ws)
    group = node = key = reader = None
    try:
        await ws.accept()
        nonce = secrets.token_hex(24)
        await ws.send_text(nonce)
        response = await asyncio.wait_for(ws.receive_text(), 4)
        identity = await run_in_threadpool(authenticate, rid, nonce, response)
        if not identity:
            return
        name, epoch, version = identity
        room = (rid, epoch, version)
        key = (loop, room)
        group = _rooms.setdefault(key, Room())
        if name in group.listeners or len(group.listeners) >= lan.MAX_STUDENTS + 1:
            return
        node = name
        group.listeners.add(node)
        _connecting.discard(ws)
        reader = asyncio.create_task(ws.receive())
        previous, seq, heartbeat = None, 0, 0
        while not reader.done() and enabled():
            views = await group.read(room)
            if node not in views:
                break
            changed = previous != views[node]
            if changed or loop.time() >= heartbeat:
                previous = views[node]
                seq += int(changed)
                await asyncio.wait_for(ws.send_text("r" + str(seq) if changed else "."), 1)
                heartbeat = loop.time() + 4
            await asyncio.wait({reader}, timeout=0.6)
    except (HTTPException, WebSocketDisconnect, TimeoutError, OSError, RuntimeError, KeyError):
        pass
    finally:
        _connecting.discard(ws)
        if node:
            group.listeners.discard(node)
            if not group.listeners:
                _rooms.pop(key, None)
        if reader:
            reader.cancel()
            with suppress(asyncio.CancelledError, RuntimeError, WebSocketDisconnect):
                await reader
        with suppress(RuntimeError, WebSocketDisconnect, OSError):
            await ws.close(code=1008)
