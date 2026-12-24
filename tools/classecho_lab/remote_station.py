"""A synthetic phone on the isolated WPF desktop loopback fixture only."""

import asyncio
import secrets

from fastapi import Request
from starlette.concurrency import run_in_threadpool


def install(app):
    from classroom_app.database import get_db_connection
    from classroom_app.schemas.classecho import RemoteClaim
    from classroom_app.services import classecho_remote as remote
    from tools.classecho_lab.companion.fixture import web

    tasks = set()

    async def pump(phone):
        interrupt = secrets.token_hex(16)
        sent = False
        try:
            for _ in range(100):
                reply = await run_in_threadpool(phone.exchange, {"op": "sync"})
                if reply.get("online"):
                    if reply["seq"] == 0:
                        await run_in_threadpool(
                            phone.exchange,
                            {"op": "timer", "seq": 1, "id": secrets.token_hex(16), "value": ""},
                        )
                    elif reply["seq"] == 1 and reply.get("progress") == "done":
                        await run_in_threadpool(
                            phone.exchange,
                            {"op": "text", "seq": 2, "id": secrets.token_hex(16), "value": "核对手机输入"},
                        )
                    elif not sent and reply["seq"] == 2 and reply.get("private") is False:
                        assert not reply["draw"] and not reply["near"] and not reply.get("text")
                        await run_in_threadpool(phone.exchange, dict(op="interrupt", id=interrupt))
                        sent = True
                    if sent and reply.get("stopped") == interrupt and reply["seq"] == 2:
                        await run_in_threadpool(
                            phone.exchange, dict(op="timer", seq=3, id=secrets.token_hex(16), value="")
                        )
                    if reply["seq"] == 3 and reply.get("private") and reply.get("progress") == "done":
                        await run_in_threadpool(
                            phone.exchange,
                            dict(op="ask", seq=4, id=secrets.token_hex(16), value="刚才的问题"),
                        )
                    if reply["seq"] == 4 and reply.get("progress") == "done":
                        assert reply.get("text")
                        await run_in_threadpool(
                            phone.exchange,
                            dict(op="suggest", seq=5, id=secrets.token_hex(16), value="最长前缀"),
                        )
                    if reply["seq"] == 5 and reply.get("progress") == "done":
                        assert "10.2.2.3" in reply["text"]
                        await run_in_threadpool(
                            phone.exchange,
                            dict(op="ask", seq=6, id=secrets.token_hex(16), value="题目是路由前缀如何比较？"),
                        )
                    if reply["seq"] == 6 and reply.get("progress") == "done":
                        assert "前缀" in reply["text"]
                        await run_in_threadpool(phone.exchange, dict(op="ask", seq=7, id=secrets.token_hex(16), value="给提示"))
                    if reply["seq"] == 7 and reply.get("progress") == "done":
                        assert "允许查看" in reply["text"] and "掩码" not in reply["text"]
                        await asyncio.sleep(0.45)
                        await run_in_threadpool(phone.exchange, dict(op="hint", seq=8, id=secrets.token_hex(16), value=""))
                    if reply["seq"] == 8 and reply.get("progress") == "done":
                        assert "掩码" in reply["text"]
                        await run_in_threadpool(
                            phone.exchange, dict(op="text", seq=9, id=secrets.token_hex(16), value="候选已核对"),
                        )
                    if reply["seq"] == 9 and reply.get("progress") == "done":
                        return
                await asyncio.sleep(0.2)
            raise RuntimeError("station response timed out")
        finally:
            await run_in_threadpool(phone.leave)

    @app.post("/api/classecho/v1/lab-phone")
    async def claim(request: Request, body: RemoteClaim):
        with get_db_connection() as c:
            uid = c.execute("SELECT teacher FROM ce_remote_pairs WHERE state='open'").fetchone()[0]
            cookie = web(c, uid)
        host = request.headers["host"]
        assert host.startswith("127.0.0.1:")
        req = Request(
            dict(
                request.scope,
                headers=[
                    (b"host", host.encode()),
                    (b"origin", ("http://" + host).encode()),
                    (b"cookie", ("access_token=" + cookie).encode()),
                    (b"x-classecho-intent", b"remote-v1"),
                ],
            )
        )
        info = await run_in_threadpool(remote.claim, req, body)
        phone = remote.Link(info["run"], info, req)
        task = asyncio.create_task(pump(phone))
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        return {"state": "joined"}
