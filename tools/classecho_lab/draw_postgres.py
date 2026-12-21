"""R2 isolated PG + ASGI acceptance: real WS route, batched renewals, receipts, concurrency."""
import asyncio
import os
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from assistant_postgres import (
    BASE, OwnedPostgresRuntime, _network_guard, command, elapsed_ms, exercise, guard_dotenv_loading,
    headers, isolate_sqlite_environment, ledger, quantiles, report_path, require, scratch_root,
)


class Student:
    def __init__(self, app, room, token):
        self.app = app
        self.room = room
        self.token = token
        self.queue = asyncio.Queue()
        self.signal = asyncio.Event()
        self.ready = asyncio.Event()
        self.changes = self.renewals = 0
        self.task = asyncio.create_task(self.run())

    async def run(self):
        path = BASE + self.room["path"] + "/draw/hints"
        scope = dict(type="websocket", asgi={"version": "3.0"}, path=path, raw_path=path.encode(),
                     query_string=b"", scheme="wss", client=("127.0.0.1", 5021), server=("127.0.0.1", 443),
                     subprotocols=[], root_path="", state={},
                     headers=[(b"authorization", ("Bearer " + self.token).encode())])
        await self.queue.put({"type": "websocket.connect"})

        async def send(frame):
            if frame["type"] == "websocket.accept":
                await self.queue.put({"type": "websocket.receive", "text": "v1.1.1"})
            elif frame["type"] == "websocket.send":
                marker = frame.get("text")
                require(marker in (".", "r"), "Unexpected private signal payload")
                if marker == ".":
                    self.renewals += 1
                    await self.queue.put({"type": "websocket.receive", "text": "."})
                elif not self.ready.is_set():
                    self.ready.set()
                else:
                    self.changes += 1
                    self.signal.set()

        await self.app(scope, self.queue.get, send)

    async def stop(self):
        await self.queue.put({"type": "websocket.disconnect", "code": 1000})
        await self.task


async def scenario(client, db, rooms):
    from classroom_app.services import classecho_identity as auth, classecho_invitation_stream as stream
    from classroom_app.services.classecho_draw_pool import choose
    from classroom_app.routers.classecho import router

    clients = []
    output = {"groups": []}

    async def post(room, who, cmd, status=200):
        r = await client.post(BASE + room["path"] + "/draw", json=cmd, headers=headers(who))
        require(r.status_code == status, f"{cmd['op']} expected {status}, got {r.status_code}, {r.text[:120]}")
        if status == 200:
            require(r.headers["cache-control"] == "no-store", "Cacheable draw")
        return r.json()

    def body(op, **args):
        return dict(op=op, command_id=uuid4().hex, epoch=1, version=1, **args)

    async def join(room, token):
        r = await client.post(BASE + room["path"] + "/join", headers=headers(token), json=command(epoch=1, version=1))
        require(r.status_code == 200, "Join failed")

    async def start(room, size):
        result = await client.post(BASE + "classroom-runs", headers=headers(room["host"]),
                                   json=command(offering=room["offering"], lesson=room["lesson"]))
        room["rid"] = result.json()["run_id"]
        room["path"] = "runs/" + room["rid"]
        await asyncio.gather(*(join(room, t) for t in room["pupils"]))
        return await attach(room, size)

    async def attach(room, size):
        group = [Student(router, room, t) for t in room["pupils"][:size]]
        clients.extend(group)
        await asyncio.wait_for(asyncio.gather(*(s.ready.wait() for s in group)), timeout=16)
        return group

    async def invite(group, race=False):
        room = group[0].room
        teacher = room["host"]
        state = await post(room, teacher, body("status"))
        require(state["eligible"] == len(group), f"eligible {state['eligible']} expected {len(group)}")
        last = {"round_id": state["round_id"]} if state["round_id"] else {}
        opened = await post(room, teacher, body("open", mode="online", **last))
        require(opened["remaining"] == len(group), "Wrong candidate count")
        rid = opened["round_id"]
        q = "为什么选择最长前缀？"
        draw = body("draw", round_id=rid, question=q, relay=True)
        original = ledger(db)
        before = time.perf_counter()
        copies = 100 if race else 1
        calls = asyncio.gather(*(post(room, teacher, draw) for _ in range(copies)))
        pending = [asyncio.create_task(s.signal.wait()) for s in group]
        done, other = await asyncio.wait(pending, timeout=10, return_when=asyncio.FIRST_COMPLETED)
        for task in other:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        reached = elapsed_ms(before)
        replies = await calls
        require(len(done) == 1 and sum(s.signal.is_set() for s in group) == 1, "Missing or broadcast signal")
        require(len({r["result"]["result_id"] for r in replies}) == 1, "Retry drew another child")
        result = replies[0]["result"]
        ref = dict(result_id=result["result_id"], revision=result["revision"])
        target = next(s for s in group if s.signal.is_set())
        with db() as c:
            rows = c.execute("""SELECT i.envelope,d.digest FROM ce_draw_deliveries i JOIN ce_devices d
                                ON d.device_id=i.device_id WHERE i.result_id=?""", (ref["result_id"],)).fetchall()
            require(len(rows) == 1 and rows[0]["digest"] == auth.digest(target.token)
                    and q not in rows[0]["envelope"], "Wrong device or plaintext relay")
        visible = await asyncio.gather(*(post(room, s.token, body("fetch")) for s in group))
        for s, data in zip(group, visible):
            require(data["invite"]["question"] == q if s == target else data["invite"] is None, "Cross-device leak")
        for op in ("received", "shown", "more"):
            await post(room, target.token, body(op, **ref))
        ext = (await post(room, teacher, body("extend", **ref)))["result"]
        await post(room, target.token, body("skip", **ref), 409)
        ref["revision"] = ext["revision"]
        await post(room, target.token, body("ready", **ref))
        require((await post(room, teacher, body("status")))["result"]["answers"] == 0, "Ready counted")
        confirm = body("confirm", **ref)
        a, b = await asyncio.gather(*(post(room, teacher, confirm) for _ in range(2)))
        require(a["result"]["answers"] == b["result"]["answers"] == 1, "Wrong oral ledger")
        ref["revision"] = a["result"]["revision"]
        require((await post(room, teacher, body("correct", **ref)))["result"]["answers"] == 0, "Correction failed")
        require(ledger(db) == original, "Unexpected business writes")
        require(all(not s.task.done() for s in group), "Unexpected disconnect")
        return dict(size=len(group), identical_commands=copies, notified=1, signal_ms=round(reached, 2),
                    non_targets_checked=len(group)-1, extended=True, confirmed_and_corrected=True)

    async def snapshots(groups):
        async def each(s):
            start = time.perf_counter()
            r = await client.get(BASE + s.room["path"] + "?compact=true", headers=headers(s.token))
            require(r.status_code == 200 and "draw_result" not in r.text and "question" not in r.text, "Snapshot leak")
            return elapsed_ms(start)
        return quantiles(await asyncio.gather(*(each(s) for group in groups for s in group)))

    async def close(group):
        await asyncio.gather(*(s.stop() for s in group))
        for s in group:
            clients.remove(s)

    async def lost_reply(group):
        """Drop the HTTP result AND the first socket after a commit."""
        room, teacher = group[0].room, group[0].room["host"]
        before = ledger(db)
        rid = (await post(room, teacher, body("open", mode="online")))["round_id"]
        draft = body("draw", round_id=rid, question="第一步是什么", relay=True)
        await post(room, teacher, draft)
        jobs = [asyncio.create_task(s.signal.wait()) for s in group]
        _, pending = await asyncio.wait(jobs, timeout=4, return_when=asyncio.FIRST_COMPLETED)
        for job in pending:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        target, = [s for s in group if s.signal.is_set()]
        await close([target])
        group.remove(target)
        # Simulate loss of radio coverage and a new WebSocket in another worker.
        await asyncio.sleep(.45)
        replacement = Student(router, room, target.token)
        group.append(replacement)
        clients.append(replacement)
        await asyncio.wait_for(replacement.ready.wait(), timeout=4)
        await asyncio.sleep(.14)
        restored = (await post(room, target.token, body("fetch")))["invite"]
        require(restored and restored["question"] == draft["question"], "Lost private response")
        again = (await post(room, teacher, draft))["result"]
        require(again["result_id"] == restored["result_id"], "A dropped result caused another draw")
        ref = dict(result_id=restored["result_id"], revision=restored["revision"])
        for op in ("received", "shown", "skip"):
            frame = body(op, **ref)
            await post(room, target.token, frame)
            await asyncio.sleep(.28)
            await post(room, target.token, frame)
        retry = (await post(room, teacher, body("status", target=draft["command_id"])))["result"]
        require(retry["state"] == "skip" and retry["answers"] == 0 and retry["drawn"] == 1, "Skip replay")
        require(ledger(db) == before, "Retry changed a business ledger")
        return dict(reconnected=True, replayed_receipts=3, skipped=True, offline_ms=450, retry_ms=280)

    async def pilot_stop(groups):
        """One host loses the stop response during 200 concurrent snapshot reads."""
        room, others = rooms[0], rooms[1:5]
        before = ledger(db)
        prior = (await post(room, room["host"], body("status")))["round_id"]
        active = await post(room, room["host"], body("open", mode="online", round_id=prior))
        req = body("draw", round_id=active["round_id"], question="请说明思路", relay=True)
        await post(room, room["host"], req)
        stop = command(epoch=1, version=1)
        route = BASE + room["path"] + "/assistant/stop"

        async def retire(data):
            r = await client.post(route, headers=headers(room["host"]), json=data)
            require(r.status_code == 200 and r.headers["cache-control"] == "no-store", "Stop failed")
            return r.json()

        drops = {2, 38, 73, 106, 139, 197}
        async def read(s, i):
            start = time.perf_counter()
            for attempt in range(2):
                # Deterministic application-level delay, 512 kbps upstream,
                # 200 +/- 80 ms RTT and six dropped responses.
                rtt = .12 + ((i * 41 + attempt * 17) % 161) / 1000
                url = BASE + s.room["path"] + "?compact=true"
                await asyncio.sleep(rtt / 2 + (len(url)+140) / 64000)
                reply = await client.get(url, headers=headers(s.token))
                await asyncio.sleep(rtt / 2)
                require(reply.status_code == 200, "Student lost classroom")
                data = reply.json()
                require(data["run_id"] == s.room["rid"] and data["status"] == "live"
                        and "assistant_closed" not in data and "请说明思路" not in reply.text, "Private data leak")
                if s.room is not room:
                    require(data.get("draw_allowed"), "Another class was stopped")
                if i not in drops or attempt:
                    return elapsed_ms(start)

        burst = asyncio.gather(*(read(s, i) for i, s in enumerate(s for group in groups for s in group)))
        try:
            answers = await asyncio.gather(*(retire(stop if i % 2 else command(epoch=1, version=1))
                                             for i in range(12)))
            # Caller never receives the first successful result.
            recovered = await retire(stop)
            require(all(r == recovered for r in answers), "Conflicting closeout receipts")
            require(recovered["assistant_closed"]["revoked"] >= 1, "Missing revocation")
            await post(room, room["host"], req, 404)
            await post(room, groups[0][0].token, body("fetch"), 404)
        finally:
            samples = await burst
        await asyncio.wait_for(asyncio.gather(*(s.task for s in groups[0])), 8)
        require(all(not s.task.done() for g in groups[1:] for s in g), "Other classes lost subscriptions")
        for r in others:
            state = await post(r, r["host"], body("status"))
            require(state["reachable"] == 40, "Missing student after isolated shutdown")
        with db() as c:
            require(c.execute("SELECT COUNT(*) FROM ce_draw_presence WHERE run_id=?",
                              (room["rid"],)).fetchone()[0] == 0, "Stopped lease revived")
            require(c.execute("SELECT COUNT(*) FROM ce_draw_deliveries WHERE run_id=? AND envelope IS NOT NULL",
                              (room["rid"],)).fetchone()[0] == 0, "Retained private question")
        before["ce_commands"] += 1
        require(ledger(db) == before, "Unexpected classroom or attendance change")
        return dict(weak=quantiles(samples), dropped_responses=len(drops), concurrent_stops=len(answers),
                    stop_receipts=1, disconnected=40, unaffected=160, business_ledger_unchanged=True)

    try:
        os.environ.update(CLASSECHO_ASSISTANT_PILOT="1", CLASSECHO_ASSISTANT_PROFILES=",".join(
            str(r["offering"])+"=core" for r in rooms))
        for i, size in enumerate((2, 12, 40)):
            group = await start(rooms[i], size)
            output["groups"].append(await invite(group, size == 40))
            await close(group)
        weak_group = await start(rooms[3], 12)
        output["interrupted"] = await lost_reply(weak_group)
        await close(weak_group)
        await start(rooms[4], 0)
        dummy = [[type("Member", (), dict(token=t, room=r)) for t in r["pupils"]] for r in rooms[:5]]
        output["baseline"] = await snapshots(dummy)
        groups = await asyncio.gather(*(attach(r, 40) for r in rooms[:5]))
        await asyncio.sleep(5.6)
        require(all(s.renewals >= 2 and not s.task.done() for s in clients), "Missed heartbeat")
        output["active"] = await snapshots(groups)
        output["simultaneous"] = await asyncio.gather(*(invite(group) for group in groups))
        output["heartbeats"] = sum(s.renewals for s in clients)
        require(all(not s.task.done() for s in clients), "Broken connection")
        output["pilot"] = await pilot_stop(groups)
    finally:
        await asyncio.gather(*(s.stop() for s in clients))
    from classroom_app.services.scheduled_task_service import _sweep_draw_invitations
    _sweep_draw_invitations()
    require(not stream._rooms and not stream._connecting, "Subscription leak")
    with db() as c:
        require(c.execute("SELECT COUNT(*) FROM ce_draw_presence").fetchone()[0] == 0, "Presence leak")
        require(c.execute("SELECT COUNT(*) FROM ce_draw_deliveries WHERE envelope IS NOT NULL").fetchone()[0] == 0,
                "Completed invitation kept private text")
    peers = set(range(40))
    counts = [0] * 40
    for _ in range(10000):
        counts[choose(peers, set())] += 1
    output["first_pick_counts"] = counts
    output["deviation"] = max(abs(n - 250) for n in counts) / 250
    return output


def main():
    guard_dotenv_loading()
    _network_guard()
    target = report_path(".codex-temp/evidence/ce-draw-pg")
    with tempfile.TemporaryDirectory(dir=scratch_root(), prefix="ce-r2-") as scratch:
        isolate_sqlite_environment(Path(scratch))
        for key in list(os.environ):
            if key.startswith("CLASSECHO_"):
                os.environ.pop(key)
        with OwnedPostgresRuntime(target, prefix="ce-r2-") as pg:
            print("Evidence", pg.target, flush=True)
            pg.start()
            os.environ.update(DB_ENGINE="postgres", SECRET_KEY="isolated-classroom-draw-2026-test",
                              POSTGRES_BACKEND_READY="true", POSTGRES_POOL_ENABLED="false",
                              DATABASE_URL=f"postgresql://rehearsal_admin@127.0.0.1:{pg.port}/postgres",
                              CLASSECHO_ENABLED="1", CLASSECHO_ASSISTANT="1", CLASSECHO_DRAW="1", CLASSECHO_COMPACT="1")
            report = exercise(pg, scenario)
            pg.write_evidence_json("result.json", report)
    require(pg.cleanup_result["status"] == "removed", "Temporary PG cleanup")
    require(report["deviation"] <= .30, "Inspect first pick distribution")
    print("PASS", report["groups"], report["baseline"], report["active"], "cleanup=removed")


if __name__ == "__main__":
    main()
