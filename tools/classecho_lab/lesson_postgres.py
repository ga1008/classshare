"""Owned loopback PostgreSQL. Independent processes race on the production reservation."""

import asyncio
import concurrent.futures
import multiprocessing
import os
import secrets
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import assistant_postgres as lab


def reserve(port, cluster, token, rid, data):
    lab.guard_dotenv_loading()
    lab._network_guard()
    from fastapi import HTTPException
    from psycopg import connect

    from classroom_app.db.postgres import (
        LanSharePostgresConnection,
        sqlite_compatible_dict_row,
    )
    from classroom_app.schemas.classecho import LessonAsk
    from classroom_app.services import classecho_identity as auth
    from classroom_app.services import classecho_reasoning as ai

    def db():
        conn = connect(
            host="127.0.0.1",
            port=port,
            dbname="postgres",
            user="rehearsal_admin",
            row_factory=sqlite_compatible_dict_row,
            sslmode="disable",
        )
        lab.check_connection(conn, SimpleNamespace(port=port, cluster=cluster))
        conn.commit()
        return LanSharePostgresConnection(conn)

    with patch.object(auth, "get_db_connection", db):
        try:
            facts, ticket = ai._reserve(token, rid, LessonAsk.model_validate(data))
            outcome = "admitted" if ticket else facts["state"]
        except HTTPException as e:
            outcome = str(e.status_code)
    return os.getpid(), outcome


async def mixed(client, db, rooms, first, template):
    import time

    import httpx

    from classroom_app.services import classecho_identity as auth
    from classroom_app.services import classecho_pilot as pilot
    from classroom_app.services import classecho_reasoning as ai

    rooms = rooms[:5]
    rooms[0]["rid"] = first
    for room in rooms[1:]:
        result = await client.post(
            lab.BASE + "classroom-runs",
            headers=lab.headers(room["host"]),
            json=lab.command(offering=room["offering"], lesson=room["lesson"]),
        )
        room["rid"] = result.json()["run_id"]

    async def join(room, token):
        url = lab.BASE + "runs/" + room["rid"]
        h = lab.headers(token)
        result = await client.post(url + "/join", headers=h, json=lab.command(epoch=1, version=1))
        assert result.status_code == 200
        snap = (await client.get(url + "?compact=true", headers=h)).json()
        return url + "?compact=true&projection=" + snap["projection"], h

    members = await asyncio.gather(*(join(r, p) for r in rooms for p in r["pupils"]))
    assert len(members) == 200
    before = lab.ledger(db)

    async def read(url, h):
        start = time.perf_counter()
        reply = await client.get(url, headers=h)
        assert reply.status_code == 200 and "NEVER_SHARE" not in reply.text
        return lab.elapsed_ms(start)

    calls = []

    async def mock(*args, **kw):
        calls.append(kw["logical_call_id"])
        await asyncio.sleep(0.6)
        return httpx.Response(
            200,
            request=httpx.Request("POST", "http://127.0.0.1"),
            json={
                "status": "success",
                "response_json": {
                    "kind": "hint",
                    "text": "路由要比较哪些条件？",
                    "evidence_refs": ["E1"],
                    "clarification": "",
                    "next_action": "none",
                },
            },
        )

    async def ask(r):
        reply = await client.post(
            lab.BASE + "runs/" + r["rid"] + "/assistant/ask",
            headers=lab.headers(r["host"]),
            json=dict(template, request_id=secrets.token_hex(16)),
        )
        assert reply.status_code == 200 and reply.json()["available"], reply.text

    await asyncio.gather(*(read(u, h) for u, h in members))
    samples = {"baseline": [], "asking": []}
    with patch.object(ai, "ai_gateway_post", mock):
        for repetition in range(4):
            for group in ("baseline", "asking") if repetition % 2 == 0 else ("asking", "baseline"):
                jobs = [asyncio.create_task(ask(r)) for r in rooms] if group == "asking" else []
                samples[group].extend(await asyncio.gather(*(read(u, h) for u, h in members)))
                await asyncio.gather(*jobs)
    assert len(set(calls)) == 20 and before == lab.ledger(db)
    with db() as c:
        pilot.sweep_lessons(c, auth.now())
        assert c.execute("SELECT COUNT(*) FROM ce_assistant_requests").fetchone()[0] == 21
    result = {k: lab.quantiles(v) for k, v in samples.items()}
    return dict(
        result,
        ledger_unchanged=True,
        students=len(members),
        mock_calls=len(calls),
        change_pct=round(100 * (result["asking"]["p95_ms"] / result["baseline"]["p95_ms"] - 1), 2),
    )


async def trial(client, db, rooms, owned):
    from classroom_app.services import classecho_reasoning as ai

    room = rooms[0]
    token = room["host"]
    headers = lab.headers(token)
    result = await client.post(
        lab.BASE + "classroom-runs",
        headers=headers,
        json=lab.command(offering=room["offering"], lesson=room["lesson"]),
    )
    rid = result.json()["run_id"]
    data = {
        "epoch": 1,
        "version": 1,
        "request_id": secrets.token_hex(16),
        "reviewed": True,
        "anchor_ms": 9,
        "intent": "hint",
        "question": "怎样提问",
        "clips": [{"kind": "marker", "text": "怎样判断路由？", "revision": "a" * 32}],
    }
    scope = "runs/" + rid + "/assistant/"
    with db() as c:
        text = "实验准备。" * 130 + "路由按最长前缀匹配。"
        c.execute(
            "UPDATE material_search_chunks SET text=?,text_lower=? WHERE material_id=1000", (text, text)
        )
    quotes = await client.post(
        lab.BASE + scope + "search", headers=headers, json={"epoch": 1, "version": 1, "query": "不是 TCP，改问最长前缀"}
    )
    assert quotes.json()["quotes"][0]["page"] == 1
    assert "路由按最长前缀匹配" in quotes.json()["quotes"][0]["text"]
    data["citations"] = [quotes.json()["quotes"][0]["citation"]]

    def race(pool, body):
        return [pool.submit(reserve, owned.port, owned.cluster, token, rid, body) for _ in range(6)]

    with concurrent.futures.ProcessPoolExecutor(3, mp_context=multiprocessing.get_context("spawn")) as pool:
        batch = race(pool, data)
        other = race(pool, dict(data, request_id=secrets.token_hex(16)))
        values = [f.result(timeout=45) for f in batch + other]
    outcomes = [kind for _, kind in values]
    assert len({pid for pid, _ in values}) >= 2, values
    assert (
        outcomes.count("admitted") == 1 and outcomes.count("pending") == 5 and outcomes.count("409") == 6
    ), values
    with db() as c:
        row = c.execute("SELECT * FROM ce_assistant_requests").fetchone()
        assert row["state"] == "pending"
        key = row["request_id"]
        assert not c.execute("""SELECT 1 FROM pg_stat_activity WHERE state='idle in transaction'
                             AND datname=current_database() AND pid<>pg_backend_pid()""").fetchone()
    ai.status(token, rid, key, 1, 1, cancel=True)
    assert not ai._waiting(rid, key)
    # Other rooms must never receive the citation bound to this run.
    del data["citations"]
    return {
        "mixed": await mixed(client, db, rooms, rid, data),
        "workers": len({pid for pid, _ in values}),
        "attempts": len(values),
        "outcomes": outcomes,
        "cancellation": True,
        "active_transactions_while_waiting": 0,
        "quote_page": quotes.json()["quotes"][0]["page"],
    }


def main():
    lab.guard_dotenv_loading()
    lab._network_guard()
    with tempfile.TemporaryDirectory(dir=lab.scratch_root(), prefix="ce-lesson-") as root:
        lab.isolate_sqlite_environment(Path(root))
        for name in list(os.environ):
            if name.startswith("CLASSECHO_"):
                os.environ.pop(name)
        with lab.OwnedPostgresRuntime(
            lab.report_path(".codex-temp/evidence/ce-lesson-pg"), prefix="ce-lesson-"
        ) as owned:
            owned.start()
            os.environ.update(
                DB_ENGINE="postgres",
                SECRET_KEY="synthetic-lesson",
                POSTGRES_BACKEND_READY="true",
                DATABASE_URL=f"postgresql://rehearsal_admin@127.0.0.1:{owned.port}/postgres",
                POSTGRES_POOL_ENABLED="false",
                CLASSECHO_ENABLED="1",
                CLASSECHO_ASSISTANT="1",
                CLASSECHO_COMPACT="1",
                CLASSECHO_ASSISTANT_LESSON_OFFERINGS="200,201,202,203,204",
                CLASSECHO_ASSISTANT_REASONING="1",
            )
            result = lab.exercise(owned, lambda client, db, rooms: trial(client, db, rooms, owned))
            owned.write_evidence_json("result.json", result)
            print(owned.target, result)
    assert owned.cleanup_result["status"] == "removed"


if __name__ == "__main__":
    main()
