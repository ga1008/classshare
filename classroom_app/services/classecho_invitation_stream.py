"""Private ClassEcho draw channel. Only a change bit and liveness, never questions.

A single room read per ASGI worker notices commits on other workers. Clients
must prove their UI is still pumping messages. Neither network waits nor
rendering hold a database connection. A reconnect fences the old socket.
"""
import asyncio
import re
import secrets
import time
from contextlib import suppress

from fastapi import HTTPException, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool

from . import classecho_assistant as assistant, classecho_draw as draw
from . import classecho_pilot as pilot
from . import classecho_identity as auth, classecho_learning as learning, classecho_runs as runs


def _ms():
    return time.time_ns() // 1_000_000


def _join(token, room, generation):
    rid, epoch, version = room
    with auth.transaction() as c:
        device = auth.bearer(c, token)
        if device["role"] != "student" or device["bound_run"] not in (None, rid):
            return None
        run = learning._live(c, device, rid, epoch, version)
        if not pilot.allowed(c, run, "draw") or assistant.exam_running(c, run["offering"]):
            return None
        node = device["device_id"]
        auth.limit(c, "draw_connect", node, 30)
        c.execute(
            """INSERT INTO ce_draw_presence(run_id,device_id,epoch,version,seen_ms,generation)
               VALUES (?,?,?,?,?,?) ON CONFLICT(run_id,device_id) DO UPDATE SET
               epoch=excluded.epoch,version=excluded.version,seen_ms=excluded.seen_ms,generation=excluded.generation""",
            (rid, node, epoch, version, _ms(), generation),
        )
        return node


def _leave(rid, generation):
    with auth.transaction() as c:
        c.execute("DELETE FROM ce_draw_presence WHERE run_id=? AND generation=?", (rid, generation))


def _room_state(room, renewed):
    rid, epoch, version = room
    with auth.transaction(bool(renewed)) as c:
        r = runs.row(c, rid, write=bool(renewed), shared=True)
        if (not pilot.allowed(c, r, "draw") or not auth.in_cohort("student", r["offering"]) or r["status"] != "live"
                or (r["epoch"], r["version"]) != (epoch, version) or r["expires"] <= auth.now()
                or not runs._host_valid(c, r) or assistant.exam_running(c, r["offering"])):
            return {}
        now = _ms()
        # Preserve receipt time even when the DB pool was saturated. One
        # conservative timestamp for a batch, never extend an old generation.
        if renewed:
            marks = ",".join("?" for _ in renewed)
            c.execute(
                f"""UPDATE ce_draw_presence SET seen_ms=? WHERE run_id=? AND epoch=? AND version=?
                    AND generation IN ({marks}) AND seen_ms>? AND seen_ms<=?""",
                (min(renewed.values()), *room, *renewed, now - 5000, min(renewed.values())),
            )
        rows = c.execute(
            """SELECT p.device_id,p.generation FROM ce_draw_presence p
               JOIN ce_devices d ON d.device_id=p.device_id
               JOIN ce_participants a ON a.device_id=p.device_id AND a.run_id=p.run_id
               WHERE p.run_id=? AND p.epoch=? AND p.version=? AND p.seen_ms>?
               AND a.departed IS NULL AND d.revoked IS NULL AND d.expires>? AND d.role='student'""",
            (*room, now - 5000, auth.now()),
        ).fetchall()
        active = {r["device_id"]: r["generation"] for r in rows}
        views = {g: None for g in active.values()}
        for d in c.execute(
            """SELECT device_id,result_id,revision FROM ce_draw_deliveries
               WHERE run_id=? AND epoch=? AND version=? AND expires_ms>?
                 AND state IN ('pending','received','shown','more')""", (*room, now)
        ).fetchall():
            if d["device_id"] in active:
                views[active[d["device_id"]]] = (d["result_id"], d["revision"])
        return views


class _Room:
    def __init__(self):
        self.members = set()
        self.renewed = {}
        self.job = None
        self.next_read = 0

    async def read(self, room):
        loop = asyncio.get_running_loop()
        if self.job is None or (self.job.done() and loop.time() >= self.next_read):
            self.next_read = loop.time() + .42
            batch, self.renewed = self.renewed, {}
            self.job = asyncio.create_task(run_in_threadpool(_room_state, room, batch))
        return await asyncio.shield(self.job)


_rooms = {}
_connecting = set()


async def serve(ws, rid):
    header = ws.headers.get("authorization", "")
    if (not draw.enabled() or ws.headers.get("origin") or ws.query_params
            or not re.fullmatch(r"Bearer ce1_[A-Za-z0-9_-]{43}", header)
            or len(_connecting) >= 256 or len(_rooms) >= 256):
        await ws.close(code=1008)
        return
    gen = secrets.token_hex(16)
    _connecting.add(gen)
    joined = group = key = None
    loop = asyncio.get_running_loop()
    try:
        await ws.accept()
        intro = await asyncio.wait_for(ws.receive_text(), 4)
        if not re.fullmatch(r"v1\.[1-9]\d{0,8}\.[1-9]\d{0,8}", intro, re.ASCII):
            return
        _, e, v = intro.split(".")
        room = (rid, int(e), int(v))
        key = loop, room
        joined = await run_in_threadpool(_join, header[7:], room, gen)
        if not joined:
            return
        group = _rooms.setdefault(key, _Room())
        if len(group.members) >= 128:
            return
        group.members.add(gen)
        _connecting.discard(gen)
        # The initial fetch uses fresh HTTPS authorization. A shared snapshot
        # that predates this join must not count as a disconnection.
        await asyncio.wait_for(ws.send_text("r"), 1)
        previous = None
        deadline = loop.time() + 1.5
        inbox = asyncio.create_task(ws.receive())
        try:
            while draw.enabled():
                await asyncio.wait({inbox}, timeout=.5)
                if inbox.done():
                    break
                state = await group.read(room)
                if gen not in state:
                    if loop.time() < deadline and previous is None:
                        continue
                    break
                if state[gen] != previous:
                    previous = state[gen]
                    await asyncio.wait_for(ws.send_text("r"), 1)
                if loop.time() < deadline:
                    continue
                await asyncio.wait_for(ws.send_text("."), 1)
                answer = await asyncio.wait_for(inbox, 2)
                if answer.get("text") != ".":
                    break
                group.renewed[gen] = _ms()
                deadline = loop.time() + 1.5
                inbox = asyncio.create_task(ws.receive())
        finally:
            inbox.cancel()
            with suppress(Exception, asyncio.CancelledError):
                await inbox
    except (HTTPException, WebSocketDisconnect, asyncio.TimeoutError, RuntimeError, OSError, KeyError):
        pass
    finally:
        _connecting.discard(gen)
        if group:
            group.members.discard(gen)
            group.renewed.pop(gen, None)
            if not group.members:
                _rooms.pop(key, None)
        with suppress(Exception):
            await ws.close(code=1000)
        if joined:
            with suppress(Exception):
                await run_in_threadpool(_leave, rid, gen)
